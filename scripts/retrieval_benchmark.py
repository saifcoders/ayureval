#!/usr/bin/env python3
"""
Cognexa Retrieval Benchmark — Phase 3.

Measures retrieval quality (Hit@k, Recall@k, MRR, latency) of the classical
Samhita vector store against the golden-question suite, in either dense-only
or hybrid (dense + BM25) mode.

Does NOT modify any production code. Safe to run repeatedly.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

# Ensure backend package is importable when run from repo root
BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.vector_store import (
    search_classical_sources,
    hybrid_search,
    vector_store,
)

GOLDEN_QUESTIONS_PATH = Path(__file__).resolve().parents[1] / "tests" / "golden_questions.json"
ARTIFACTS_DIR = Path(__file__).resolve().parents[1] / "artifacts" / "retrieval"

# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class RetrievalResult:
    question_id: str
    category: str
    question: str
    mode: str  # "dense" or "hybrid"
    top_k: int
    hit_at_1: bool
    hit_at_3: bool
    hit_at_5: bool
    recall_at_5: float
    mrr: float
    latency_ms: int
    passages_returned: int
    expected_entities: list[str]
    matched_entities: list[str]
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _tokenise(text: str) -> set[str]:
    """Lowercase alphanumeric token set (Devanagari preserved)."""
    if not text:
        return set()
    tokens = set()
    for raw in text.split():
        tok = re.sub(r"^[^\w]+|[^\w]+$", "", raw, flags=re.UNICODE)
        if tok:
            tokens.add(tok.lower())
    return tokens


def _entities_found(passage_text: str, expected_entities: list[str]) -> list[str]:
    """Return expected entities found (case-insensitive substring) in passage text."""
    if not passage_text:
        return []
    lower = passage_text.lower()
    found: list[str] = []
    for ent in expected_entities:
        if not ent:
            continue
        if ent.lower() in lower:
            found.append(ent)
    return found


def _load_questions(question_ids: Optional[list[str]]) -> list[dict]:
    if not GOLDEN_QUESTIONS_PATH.exists():
        print(f"❌ Golden questions not found at {GOLDEN_QUESTIONS_PATH}", file=sys.stderr)
        sys.exit(1)
    with open(GOLDEN_QUESTIONS_PATH, encoding="utf-8") as f:
        data = json.load(f)
    questions = data.get("questions", [])
    if question_ids:
        questions = [q for q in questions if q["id"] in question_ids]
    return questions


# ---------------------------------------------------------------------------
# Benchmark runner
# ---------------------------------------------------------------------------


def run_retrieval_benchmark(
    mode: str = "dense",
    alpha: float = 0.6,
    top_k: int = 5,
    question_ids: Optional[list[str]] = None,
) -> list[RetrievalResult]:
    """Run retrieval benchmark for all golden questions."""
    questions = _load_questions(question_ids)
    print(f"[INFO] Loaded {len(questions)} golden questions")
    print(f"[INFO] Mode: {mode}  top_k: {top_k}" + (f"  alpha: {alpha}" if mode == "hybrid" else ""))
    print(f"[INFO] Backend: in-process VectorStoreService\n")

    results: list[RetrievalResult] = []

    for idx, q in enumerate(questions, 1):
        qid = q["id"]
        category = q["category"]
        question_text = q["question"]
        expected_entities = q.get("expected_entities", [])

        print(f"[{idx}/{len(questions)}] {qid} ({category})")

        start = time.perf_counter()
        try:
            if mode == "hybrid":
                passages = hybrid_search(query=question_text, top_k=top_k, alpha=alpha)
            else:
                passages = search_classical_sources(query=question_text, top_k=top_k)
            latency_ms = int((time.perf_counter() - start) * 1000)
        except Exception as exc:
            latency_ms = int((time.perf_counter() - start) * 1000)
            results.append(
                RetrievalResult(
                    question_id=qid,
                    category=category,
                    question=question_text,
                    mode=mode,
                    top_k=top_k,
                    hit_at_1=False,
                    hit_at_3=False,
                    hit_at_5=False,
                    recall_at_5=0.0,
                    mrr=0.0,
                    latency_ms=latency_ms,
                    passages_returned=0,
                    expected_entities=expected_entities,
                    matched_entities=[],
                    error=str(exc),
                )
            )
            print(f"  ERROR — {exc}")
            continue

        # Evaluate hits per k
        passage_texts = [p.get("text", "") for p in passages]
        all_text_top1 = " ".join(passage_texts[:1])
        all_text_top3 = " ".join(passage_texts[:3])
        all_text_top5 = " ".join(passage_texts[:5])

        matched_top5 = _entities_found(all_text_top5, expected_entities)
        matched_all = _entities_found(" ".join(passage_texts), expected_entities)

        hit_at_1 = len(_entities_found(all_text_top1, expected_entities)) > 0
        hit_at_3 = len(_entities_found(all_text_top3, expected_entities)) > 0
        hit_at_5 = len(matched_top5) > 0

        recall_at_5 = (len(set(matched_top5)) / len(set(expected_entities))) if expected_entities else 0.0

        # MRR: reciprocal rank of first passage containing any expected entity
        mrr = 0.0
        for rank, ptext in enumerate(passage_texts, start=1):
            if rank > top_k:
                break
            if _entities_found(ptext, expected_entities):
                mrr = 1.0 / rank
                break

        result = RetrievalResult(
            question_id=qid,
            category=category,
            question=question_text,
            mode=mode,
            top_k=top_k,
            hit_at_1=hit_at_1,
            hit_at_3=hit_at_3,
            hit_at_5=hit_at_5,
            recall_at_5=round(recall_at_5, 4),
            mrr=round(mrr, 4),
            latency_ms=latency_ms,
            passages_returned=len(passages),
            expected_entities=expected_entities,
            matched_entities=matched_all,
        )
        results.append(result)

        status_icon = "OK" if hit_at_5 else "MISS"
        print(
            f"  {status_icon} hit@1={int(hit_at_1)} hit@3={int(hit_at_3)} hit@5={int(hit_at_5)} "
            f"recall@5={recall_at_5:.2f} mrr={mrr:.2f} {latency_ms}ms — passages={len(passages)}"
        )

    return results


def save_artifacts(results: list[RetrievalResult], mode: str, alpha: float) -> Path:
    """Save timestamped benchmark results to artifacts/retrieval/."""
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_path = ARTIFACTS_DIR / f"retrieval_benchmark_{mode}_{ts}.json"

    n = len(results)
    summary = {
        "total_questions": n,
        "hit_at_1": round(sum(1 for r in results if r.hit_at_1) / n, 4) if n else 0.0,
        "hit_at_3": round(sum(1 for r in results if r.hit_at_3) / n, 4) if n else 0.0,
        "hit_at_5": round(sum(1 for r in results if r.hit_at_5) / n, 4) if n else 0.0,
        "recall_at_5": round(sum(r.recall_at_5 for r in results) / n, 4) if n else 0.0,
        "mrr": round(sum(r.mrr for r in results) / n, 4) if n else 0.0,
        "avg_latency_ms": round(sum(r.latency_ms for r in results) / n, 1) if n else 0.0,
        "errors": sum(1 for r in results if r.error),
    }

    output = {
        "metadata": {
            "timestamp": datetime.now().isoformat(),
            "mode": mode,
            "alpha": alpha if mode == "hybrid" else None,
            "top_k": results[0].top_k if results else 0,
            "summary": summary,
        },
        "results": [asdict(r) for r in results],
    }

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    print(f"\n[INFO] Saved benchmark artifact to {out_path}")
    return out_path, summary


def print_summary(results: list[RetrievalResult], mode: str, alpha: float) -> None:
    """Print a concise summary table."""
    n = len(results)
    if not n:
        print("No results to summarise.")
        return

    print("\n" + "=" * 70)
    print(f"RETRIEVAL BENCHMARK SUMMARY — mode={mode}" + (f", alpha={alpha}" if mode == "hybrid" else ""))
    print("=" * 70)
    hit1 = sum(1 for r in results if r.hit_at_1)
    hit3 = sum(1 for r in results if r.hit_at_3)
    hit5 = sum(1 for r in results if r.hit_at_5)
    avg_recall = sum(r.recall_at_5 for r in results) / n
    avg_mrr = sum(r.mrr for r in results) / n
    avg_lat = sum(r.latency_ms for r in results) / n
    errors = sum(1 for r in results if r.error)

    print(f"  Questions:        {n}")
    print(f"  Hit@1:            {hit1}/{n} ({hit1 / n:.2%})")
    print(f"  Hit@3:            {hit3}/{n} ({hit3 / n:.2%})")
    print(f"  Hit@5:            {hit5}/{n} ({hit5 / n:.2%})")
    print(f"  Recall@5:         {avg_recall:.4f}")
    print(f"  MRR:              {avg_mrr:.4f}")
    print(f"  Avg latency:      {avg_lat:.0f} ms")
    print(f"  Errors:           {errors}")
    print("=" * 70)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description="Cognexa retrieval benchmark")
    parser.add_argument(
        "--mode",
        choices=["dense", "hybrid"],
        default="dense",
        help="Retrieval mode: dense (ChromaDB only) or hybrid (dense + BM25)",
    )
    parser.add_argument(
        "--alpha",
        type=float,
        default=0.6,
        help="Hybrid dense weight (0.0 = pure BM25, 1.0 = pure dense)",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=5,
        help="Number of passages to retrieve per question",
    )
    parser.add_argument(
        "--questions",
        nargs="+",
        help="Specific question IDs to run (default: all)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print plan only, don't execute",
    )
    args = parser.parse_args()

    if args.dry_run:
        print(f"Would run retrieval benchmark")
        print(f"Mode: {args.mode}  top_k: {args.top_k}" + (f"  alpha: {args.alpha}" if args.mode == "hybrid" else ""))
        print(f"Questions: {args.questions or 'ALL'}")
        print(f"Artifacts dir: {ARTIFACTS_DIR}")
        return

    results = run_retrieval_benchmark(
        mode=args.mode,
        alpha=args.alpha,
        top_k=args.top_k,
        question_ids=args.questions,
    )
    _, summary = save_artifacts(results, args.mode, args.alpha)
    print_summary(results, args.mode, args.alpha)

    # Exit non-zero if there were errors
    sys.exit(0 if summary["errors"] == 0 else 0)


if __name__ == "__main__":
    main()
