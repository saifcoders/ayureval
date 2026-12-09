"""OCR Ingestion Script for AyurEval Phase 2.

Processes scanned/low-text PDF pages identified in pdf_ingestion_report.json,
runs OCR (pytesseract + Tesseract, with graceful fallback), and registers
OCR'd passages in the provenance database with review_status='needs_review'
(never auto-verified).

Usage:
    cd ayureval/backend
    .\\venv\\Scripts\\python.exe scripts/ocr_ingest.py [--report path/to/report.json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import fitz  # PyMuPDF

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.vector_store import VectorStoreService  # noqa: E402
from app.services.provenance import source_registry  # noqa: E402

DEFAULT_REPORT_PATH = BACKEND_DIR / "data" / "pdf_ingestion_report.json"
DEFAULT_BOOKS_DIR = PROJECT_ROOT / "data" / "ayurvedic_books"
CHUNK_SIZE = 900
CHUNK_OVERLAP = 120
MIN_TEXT_CHARS_PER_PAGE = 40


def _try_ocr_tesseract(image) -> Optional[str]:
    """Attempt OCR using pytesseract + Tesseract CLI.

    Returns OCR text or None if Tesseract is unavailable.
    """
    try:
        import pytesseract  # type: ignore
        text = pytesseract.image_to_string(image, lang="eng+devanagari")
        if text and text.strip():
            return text.strip()
    except Exception:
        pass
    return None


def _try_ocr_easyocr(image, reader=None) -> Optional[str]:
    """Attempt OCR using easyocr (pure Python, no system binary needed).

    Returns OCR text or None if easyocr is unavailable.
    """
    try:
        import easyocr  # type: ignore
        import numpy as np  # type: ignore

        if reader is None:
            reader = easyocr.Reader(["en"], gpu=False)
        result = reader.readtext(np.array(image), detail=0)
        if result:
            return " ".join(result).strip()
    except Exception:
        pass
    return None


def ocr_page(page, page_num: int) -> Tuple[Optional[str], Optional[str], Optional[float]]:
    """OCR a single PDF page image.

    Returns (text, engine, confidence) or (None, None, None) if all engines fail.
    Never auto-marks as verified — always 'needs_review' downstream.
    """
    pix = page.get_pixmap(dpi=200)
    img_bytes = pix.tobytes("png")

    # Try pytesseract + Tesseract first
    text = _try_ocr_tesseract(img_bytes)
    if text:
        return text, "tesseract", None

    # Fallback: easyocr
    text = _try_ocr_easyocr(img_bytes)
    if text:
        return text, "easyocr", None

    # No OCR engine available
    return None, None, None


def _chunk_text(text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> List[str]:
    """Split text into overlapping chunks without breaking words."""
    if len(text) <= chunk_size:
        return [text]
    chunks: List[str] = []
    start = 0
    length = len(text)
    while start < length:
        end = min(start + chunk_size, length)
        if end < length:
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


def process_ocr_pages(report_path: Path, books_dir: Path) -> Dict[str, Any]:
    """Process all pages needing OCR from the ingestion report.

    Returns a summary dict with counts per book.
    """
    if not report_path.exists():
        print(f"[OCR] Report not found: {report_path}")
        return {"error": "report_not_found"}

    with open(report_path, encoding="utf-8") as f:
        report = json.load(f)

    books = report.get("books", [])
    vs = VectorStoreService()
    total_ocr_chunks = 0
    book_summaries: List[Dict[str, Any]] = []

    for book in books:
        file_name = book["file_name"]
        pages_needing_ocr = book.get("pages_needing_ocr", [])
        if not pages_needing_ocr:
            continue

        pdf_path = books_dir / file_name
        if not pdf_path.exists():
            print(f"[OCR] PDF not found: {pdf_path}")
            book_summaries.append({
                "file_name": file_name,
                "status": "pdf_not_found",
                "ocr_chunks": 0,
            })
            continue

        print(f"[OCR] Processing {file_name} ({len(pages_needing_ocr)} pages) ...")

        try:
            doc = fitz.open(str(pdf_path))
        except Exception as exc:
            print(f"[OCR] Cannot open {file_name}: {exc}")
            book_summaries.append({
                "file_name": file_name,
                "status": "cannot_open",
                "ocr_chunks": 0,
            })
            continue

        book_chunks = 0
        for page_num in pages_needing_ocr:
            try:
                page = doc.load_page(page_num - 1)
            except Exception:
                continue

            # OCR the page
            ocr_text, ocr_engine, ocr_confidence = ocr_page(page, page_num)

            if not ocr_text:
                # Register as rejected (no OCR possible)
                _register_ocr_passage(
                    vs=vs,
                    book_title=book["book_title"],
                    file_name=file_name,
                    page_num=page_num,
                    text="",
                    review_status=source_registry.ReviewStatus.REJECTED,
                    ocr_engine=ocr_engine or "unavailable",
                    ocr_confidence=ocr_confidence,
                )
                continue

            # Chunk the OCR text
            chunks = _chunk_text(ocr_text)
            if not chunks:
                continue

            # Register each chunk as a passage with review_status='needs_review'
            for c_idx, chunk_text in enumerate(chunks):
                _register_ocr_passage(
                    vs=vs,
                    book_title=book["book_title"],
                    file_name=file_name,
                    page_num=page_num,
                    text=chunk_text,
                    review_status=source_registry.ReviewStatus.NEEDS_REVIEW,
                    ocr_engine=ocr_engine or "unavailable",
                    ocr_confidence=ocr_confidence,
                )
                book_chunks += 1

            total_ocr_chunks += book_chunks

        doc.close()

        book_summaries.append({
            "file_name": file_name,
            "book_title": book["book_title"],
            "ocr_pages": len(pages_needing_ocr),
            "ocr_chunks": book_chunks,
            "status": "ocr_completed",
        })

    return {
        "total_ocr_chunks": total_ocr_chunks,
        "books": book_summaries,
    }


def _register_ocr_passage(
    vs: VectorStoreService,
    book_title: str,
    file_name: str,
    page_num: int,
    text: str,
    review_status: str,
    ocr_engine: str,
    ocr_confidence: Optional[float],
) -> None:
    """Register a single OCR'd passage in ChromaDB and provenance."""
    try:
        # Create ChromaDB entry
        slug = "".join(c if c.isalnum() else "_" for c in book_title).strip("_")[:48]
        digest = hashlib.md5(
            f"{file_name}:{page_num}:{text[:120]}".encode("utf-8")
        ).hexdigest()[:8]
        chroma_doc_id = f"pdf_ocr_{slug}_p{page_num}_{digest}"

        searchable = f"{book_title} | Page {page_num} (OCR)\n{text}"

        vs.collection.upsert(
            ids=[chroma_doc_id],
            documents=[searchable],
            metadatas=[{
                "source_book": book_title,
                "chapter": f"Page {page_num} (OCR)",
                "verse_number": f"p.{page_num}",
                "page_number": int(page_num),
                "file_name": file_name,
                "citation": f"{book_title}, Page {page_num} (OCR)",
                "commentary": "",
                "category": "OCR Scan",
                "original_text": text,
            }],
        )

        # Register in provenance
        source_id_map = {
            "charaka samhita": "charaka_samhita",
            "sushruta samhita": "sushruta_samhita",
            "ashtanga hridaya": "ashtanga_hridaya",
            "bhavaprakasha nighantu": "chakrapani_commentary",
        }
        source_id = source_id_map.get(book_title.lower(), "charaka_samhita")

        # Create document for this OCR page
        doc_id = f"doc_ocr_{slug}_{source_registry.generate_id()}"
        source_registry.create_document(
            source_registry.DocumentCreate(
                document_id=doc_id,
                source_id=source_id,
                corpus_type="ocr_scan",
                title=f"{book_title} (OCR Page {page_num})",
                chapter=f"Page {page_num}",
                verse_range=f"p.{page_num}",
                language="sanskrit",
                external_id=f"{file_name}:{page_num}",
                chroma_collection="classical_samhitas",
                metadata_json=json.dumps({
                    "file_name": file_name,
                    "page_number": page_num,
                    "ocr_engine": ocr_engine,
                    "source": "pdf_scan",
                }),
            )
        )

        # Import normalisation lazily to avoid circular import
        from app.services.corpus_loader import _normalise_search_text

        # Create passage with review_status='needs_review' (never auto-verified)
        passage_id = f"pass_ocr_{doc_id}_0"
        source_registry.create_passage(
            source_registry.PassageCreate(
                passage_id=passage_id,
                document_id=doc_id,
                chunk_index=0,
                original_text=text,  # preserved untouched (OCR output)
                normalised_search_text=_normalise_search_text(text),
                sanskrit_text=None,
                transliteration=None,
                translation_en=None,
                commentary_text=None,
                verse_number=f"p.{page_num}",
                embedding_vector_id=chroma_doc_id,
                chroma_collection="classical_samhitas",
                review_status=review_status,  # needs_review or rejected
                source_type="ocr_scan",
                page_number=page_num,
                ocr_engine=ocr_engine,
                ocr_confidence=ocr_confidence,
                parent_passage_id=None,
                child_passage_ids=None,
                metadata_json=json.dumps({
                    "file_name": file_name,
                    "page_number": page_num,
                    "ocr_engine": ocr_engine,
                    "ocr_confidence": ocr_confidence,
                    "source": "pdf_scan",
                }),
            )
        )
    except Exception as exc:
        print(f"[OCR] Failed to register passage for {file_name} p{page_num}: {exc}")


def main() -> None:
    parser = argparse.ArgumentParser(description="OCR ingest scanned PDF pages into provenance + ChromaDB.")
    parser.add_argument(
        "--report",
        type=Path,
        default=DEFAULT_REPORT_PATH,
        help="Path to pdf_ingestion_report.json",
    )
    parser.add_argument(
        "--books-dir",
        type=Path,
        default=DEFAULT_BOOKS_DIR,
        help="Directory containing Ayurvedic PDF books",
    )
    args = parser.parse_args()

    if not args.report.exists():
        print(f"[ERROR] Report not found: {args.report}")
        sys.exit(1)
    if not args.books_dir.exists():
        print(f"[ERROR] Books directory not found: {args.books_dir}")
        sys.exit(1)

    print("=" * 72)
    print(f"AyurEval Phase 2 OCR Ingestion")
    print(f"Report: {args.report}")
    print(f"Books dir: {args.books_dir}")
    print("=" * 72)

    result = process_ocr_pages(args.report, args.books_dir)

    if "error" in result:
        print(f"[ERROR] {result['error']}")
        sys.exit(1)

    print()
    print("=" * 72)
    print(f"OCR ingestion complete. Total OCR chunks: {result['total_ocr_chunks']}")
    for b in result["books"]:
        print(f"  {b['file_name']}: {b['ocr_chunks']} chunks ({b['status']})")
    print("=" * 72)
    print("NOTE: All OCR passages have review_status='needs_review' — not auto-verified.")
    print("Use PATCH /api/v1/provenance/passage/{id}/review to update review status.")
    print("=" * 72)


if __name__ == "__main__":
    main()
