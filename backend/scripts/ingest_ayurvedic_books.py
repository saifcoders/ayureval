"""Safe PDF Corpus Ingestion Script for AyurEval.

Scans all PDFs in Pramiti/data/ayurvedic_books/, safely handles corrupted or
unreadable files without crashing, extracts embedded text page-by-page with
book title and page number metadata, logs which PDFs/pages lack a text layer
(and therefore require OCR), and indexes extracted chunks into ChromaDB.

Usage:
    cd ayureval/backend
    .\\venv\\Scripts\\python.exe scripts/ingest_ayurvedic_books.py
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import fitz  # PyMuPDF

# Ensure `app.*` imports resolve when running from backend/ or scripts/
BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parents[1]  # Pramiti/
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.vector_store import VectorStoreService  # noqa: E402

DEFAULT_BOOKS_DIR = PROJECT_ROOT / "data" / "ayurvedic_books"
DEFAULT_REPORT_PATH = BACKEND_DIR / "data" / "pdf_ingestion_report.json"

# Minimum non-whitespace characters on a page to consider it as having a usable text layer
MIN_TEXT_CHARS_PER_PAGE = 40
CHUNK_SIZE = 900
CHUNK_OVERLAP = 120
UPSERT_BATCH_SIZE = 200


def clean_book_title(filename: str) -> str:
    """Derive a clean, readable book title from a PDF filename."""
    stem = Path(filename).stem
    title = re.sub(r"[_]+", " ", stem)
    title = re.sub(r"\s+", " ", title).strip()
    return title


def normalize_text(raw: str) -> str:
    """Normalize extracted PDF text while preserving Sanskrit/Devanagari and punctuation."""
    if not raw:
        return ""
    text = raw.replace("\x00", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def chunk_page_text(
    text: str,
    chunk_size: int = CHUNK_SIZE,
    overlap: int = CHUNK_OVERLAP,
) -> List[str]:
    """Split a page's text into overlapping chunks without breaking words."""
    if len(text) <= chunk_size:
        return [text]

    chunks: List[str] = []
    start = 0
    length = len(text)

    while start < length:
        end = min(start + chunk_size, length)
        if end < length:
            # Try to break at a sentence or whitespace boundary
            boundary = max(
                text.rfind("\n", start + chunk_size // 2, end),
                text.rfind(". ", start + chunk_size // 2, end),
                text.rfind("।", start + chunk_size // 2, end),
                text.rfind(" ", start + chunk_size // 2, end),
            )
            if boundary > start:
                end = boundary + 1

        piece = text[start:end].strip()
        if len(piece) >= MIN_TEXT_CHARS_PER_PAGE:
            chunks.append(piece)

        if end >= length:
            break
        start = max(end - overlap, start + 1)

    return chunks


def extract_pdf_pages(
    pdf_path: Path,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Safely extract text page-by-page from a single PDF.

    Returns:
        (extracted_chunks, book_report)
    """
    book_title = clean_book_title(pdf_path.name)
    report: Dict[str, Any] = {
        "file_name": pdf_path.name,
        "book_title": book_title,
        "file_size_mb": round(pdf_path.stat().st_size / (1024 * 1024), 2),
        "status": "ok",
        "error": None,
        "total_pages": 0,
        "pages_with_text": 0,
        "pages_needing_ocr_count": 0,
        "pages_needing_ocr": [],
        "chunks_extracted": 0,
    }
    chunks_out: List[Dict[str, Any]] = []

    try:
        doc = fitz.open(str(pdf_path))
    except Exception as exc:
        report["status"] = "corrupted_or_unreadable"
        report["error"] = str(exc)
        print(f"[ERROR] Cannot open '{pdf_path.name}': {exc}")
        return chunks_out, report

    try:
        if doc.needs_pass:
            report["status"] = "encrypted_password_required"
            report["error"] = "PDF requires a password"
            print(f"[WARN] Skipping encrypted PDF '{pdf_path.name}'")
            return chunks_out, report

        total_pages = len(doc)
        report["total_pages"] = total_pages
        no_text_pages: List[int] = []
        page_errors = 0

        for page_idx in range(total_pages):
            page_num = page_idx + 1
            try:
                page = doc.load_page(page_idx)
                raw_text = page.get_text("text") or ""
            except Exception as page_exc:
                page_errors += 1
                no_text_pages.append(page_num)
                continue

            cleaned = normalize_text(raw_text)
            non_ws_len = len(re.sub(r"\s+", "", cleaned))

            if non_ws_len < MIN_TEXT_CHARS_PER_PAGE:
                no_text_pages.append(page_num)
                continue

            report["pages_with_text"] += 1
            page_chunks = chunk_page_text(cleaned)
            for c_idx, chunk_text in enumerate(page_chunks, start=1):
                chunks_out.append(
                    {
                        "text": chunk_text,
                        "book_title": book_title,
                        "file_name": pdf_path.name,
                        "page_number": page_num,
                        "chunk_index": c_idx,
                    }
                )

        report["pages_needing_ocr_count"] = len(no_text_pages)
        # Keep full list if moderate, or summarize ranges if huge, plus sample
        report["pages_needing_ocr"] = no_text_pages
        report["chunks_extracted"] = len(chunks_out)

        if report["pages_with_text"] == 0 and total_pages > 0:
            report["status"] = "needs_ocr_no_text_layer"
        elif no_text_pages:
            report["status"] = "partial_text_some_pages_need_ocr"
        if page_errors:
            report["error"] = f"{page_errors} page(s) failed to decode"
    finally:
        doc.close()

    return chunks_out, report


def upsert_chunks_to_chroma(
    vs: VectorStoreService,
    chunks: List[Dict[str, Any]],
    batch_size: int = UPSERT_BATCH_SIZE,
) -> int:
    """Upsert extracted PDF chunks into ChromaDB with rich metadata."""
    if not chunks:
        return 0

    total_upserted = 0
    for i in range(0, len(chunks), batch_size):
        batch = chunks[i : i + batch_size]
        ids: List[str] = []
        documents: List[str] = []
        metadatas: List[Dict[str, Any]] = []

        for item in batch:
            book_title = item["book_title"]
            page_num = item["page_number"]
            chunk_idx = item["chunk_index"]
            text = item["text"]

            slug = re.sub(r"[^a-zA-Z0-9]+", "_", book_title).strip("_")[:48]
            digest = hashlib.md5(
                f"{item['file_name']}:{page_num}:{chunk_idx}:{text[:120]}".encode("utf-8")
            ).hexdigest()[:8]
            doc_id = f"pdf_{slug}_p{page_num}_c{chunk_idx}_{digest}"

            citation = f"{book_title}, Page {page_num}"
            searchable = f"{book_title} | Page {page_num}\n{text}"

            ids.append(doc_id)
            documents.append(searchable)
            metadatas.append(
                {
                    "source_book": book_title,
                    "book_title": book_title,
                    "chapter": f"Page {page_num}",
                    "verse_number": f"p.{page_num}",
                    "page_number": int(page_num),
                    "chunk_index": int(chunk_idx),
                    "file_name": item["file_name"],
                    "citation": citation,
                    "commentary": "",
                    "category": "Classical PDF Corpus",
                    "original_text": text,
                }
            )

        vs.collection.upsert(ids=ids, documents=documents, metadatas=metadatas)
        total_upserted += len(ids)

    return total_upserted


def main() -> None:
    parser = argparse.ArgumentParser(description="Safely ingest Ayurvedic PDF books into ChromaDB.")
    parser.add_argument(
        "--books-dir",
        type=Path,
        default=DEFAULT_BOOKS_DIR,
        help="Directory containing Ayurvedic PDF books",
    )
    parser.add_argument(
        "--chroma-dir",
        type=str,
        default=None,
        help="Override ChromaDB persistence directory (defaults to backend settings)",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=DEFAULT_REPORT_PATH,
        help="Path to write JSON ingestion & OCR report",
    )
    args = parser.parse_args()

    books_dir: Path = args.books_dir
    if not books_dir.exists():
        print(f"[ERROR] Books directory does not exist: {books_dir}")
        sys.exit(1)

    pdf_files = sorted(books_dir.rglob("*.pdf"))
    print("=" * 72)
    print(f"AyurEval Safe PDF Ingestion | Found {len(pdf_files)} PDF(s) in {books_dir}")
    print("=" * 72)

    vs = VectorStoreService(persist_dir=args.chroma_dir)
    initial_count = vs.collection.count()
    print(f"ChromaDB dir: {vs.persist_dir} | Collection: {vs.COLLECTION_NAME} (existing docs: {initial_count})")
    print()

    t_start = time.time()
    book_reports: List[Dict[str, Any]] = []
    total_chunks_indexed = 0
    ocr_needed_books: List[str] = []
    corrupted_books: List[str] = []

    for idx, pdf_path in enumerate(pdf_files, start=1):
        print(f"[{idx}/{len(pdf_files)}] Processing: {pdf_path.name} ...", flush=True)
        chunks, report = extract_pdf_pages(pdf_path)

        indexed = 0
        if chunks:
            try:
                indexed = upsert_chunks_to_chroma(vs, chunks)
                total_chunks_indexed += indexed
            except Exception as upsert_exc:
                report["status"] = "chroma_upsert_error"
                report["error"] = str(upsert_exc)
                print(f"  [ERROR] ChromaDB upsert failed for {pdf_path.name}: {upsert_exc}")

        report["chunks_indexed"] = indexed
        book_reports.append(report)

        if report["status"] == "corrupted_or_unreadable":
            corrupted_books.append(pdf_path.name)
        elif report["pages_needing_ocr_count"] > 0:
            ocr_needed_books.append(pdf_path.name)

        print(
            f"  -> status={report['status']} | pages={report['total_pages']} | "
            f"text_pages={report['pages_with_text']} | ocr_needed_pages={report['pages_needing_ocr_count']} | "
            f"chunks_indexed={indexed}",
            flush=True,
        )

    final_count = vs.collection.count()
    elapsed = round(time.time() - t_start, 2)

    summary = {
        "books_dir": str(books_dir),
        "chroma_persist_dir": str(vs.persist_dir),
        "collection_name": vs.COLLECTION_NAME,
        "pdfs_scanned": len(pdf_files),
        "corrupted_or_unreadable_books": corrupted_books,
        "books_with_pages_needing_ocr": ocr_needed_books,
        "total_chunks_indexed_this_run": total_chunks_indexed,
        "collection_count_before": initial_count,
        "collection_count_after": final_count,
        "elapsed_seconds": elapsed,
        "books": book_reports,
    }

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    print()
    print("=" * 72)
    print(f"Ingestion complete in {elapsed}s")
    print(f"ChromaDB collection '{vs.COLLECTION_NAME}' count: {initial_count} -> {final_count}")
    print(f"Corrupted/unreadable PDFs ({len(corrupted_books)}): {corrupted_books}")
    print(f"PDFs needing OCR on >=1 page ({len(ocr_needed_books)}): {ocr_needed_books}")
    print(f"Detailed report written to: {args.report}")
    print("=" * 72)


if __name__ == "__main__":
    main()
