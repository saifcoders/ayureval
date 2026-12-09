#!/usr/bin/env python3
"""
Cognexa Baseline Runner — Non-invasive regression test harness.

Calls existing /api/v1/ask and /api/v1/verify endpoints against the running
FastAPI backend (assumed at http://127.0.0.1:8000) and saves timestamped JSON
artifacts to artifacts/baseline/.

Does NOT modify any production code. Safe to run repeatedly.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import httpx


# ──────────────────────────────────────────────────────────────────────
# Configuration
# ──────────────────────────────────────────────────────────────────────
DEFAULT_BASE_URL = "http://127.0.0.1:8000/api/v1"
DEFAULT_TIMEOUT = 120.0  # seconds (covers first-request ChromaDB/ONNX init)
ARTIFACTS_DIR = Path(__file__).resolve().parents[1] / "artifacts" / "baseline"
GOLDEN_QUESTIONS_PATH = Path(__file__).resolve().parents[1] / "tests" / "golden_questions.json"


# ──────────────────────────────────────────────────────────────────────
# Data models
# ──────────────────────────────────────────────────────────────────────
@dataclass
class BaselineResult:
    question_id: str
    category: str
    question: str
    endpoint: str  # "ask" or "verify"
    status_code: int
    latency_ms: int
    success: bool
    response: Optional[dict] = None
    error: Optional[str] = None
    claim_count: Optional[int] = None
    categories_found: Optional[list[str]] = None
    classical_refs: Optional[list[str]] = None
    biomedical_pmids: Optional[list[str]] = None
    safety_flags: Optional[list[str]] = None


# ──────────────────────────────────────────────────────────────────────
# HTTP helpers
# ──────────────────────────────────────────────────────────────────────
async def call_endpoint(
    client: httpx.AsyncClient,
    base_url: str,
    endpoint: str,
    payload: dict,
    timeout: float,
) -> tuple[int, Optional[dict], Optional[str], int]:
    """POST to endpoint, return (status_code, json_response, error_msg, latency_ms)."""
    url = f"{base_url}/{endpoint}"
    start = time.perf_counter()
    try:
        resp = await client.post(url, json=payload, timeout=timeout)
        latency = int((time.perf_counter() - start) * 1000)
        if resp.is_success:
            return resp.status_code, resp.json(), None, latency
        else:
            return resp.status_code, None, f"HTTP {resp.status_code}: {resp.text[:500]}", latency
    except httpx.TimeoutException:
        latency = int((time.perf_counter() - start) * 1000)
        return 0, None, f"Timeout after {timeout}s", latency
    except httpx.ConnectError:
        latency = int((time.perf_counter() - start) * 1000)
        return 0, None, f"Connection refused — is backend running at {base_url}?", latency
    except Exception as e:
        latency = int((time.perf_counter() - start) * 1000)
        return 0, None, f"{type(e).__name__}: {e}", latency


def extract_summary(response: dict) -> tuple[Optional[int], list[str], list[str], list[str], list[str]]:
    """Extract key metrics from verification report for quick comparison."""
    claim_count = None
    categories = []
    classical_refs = []
    biomedical_pmids = []
    safety_flags = []

    claims = response.get("claims", [])
    claim_count = len(claims)
    for c in claims:
        cat = c.get("category")
        if cat:
            categories.append(cat)
        ref = c.get("classical_reference")
        if ref:
            classical_refs.append(ref)
        sci = c.get("scientific_evidence") or ""
        # Extract PMIDs from scientific evidence text
        import re
        for pmid in re.findall(r"PMID:\s*(\d+)", sci):
            biomedical_pmids.append(pmid)

    # Safety flags would come from safety_checker if embedded; for now check alerts
    # (The /verify endpoint doesn't include safety; /safety/check does)
    return claim_count, categories, classical_refs, biomedical_pmids, safety_flags


# ──────────────────────────────────────────────────────────────────────
# Main runner
# ──────────────────────────────────────────────────────────────────────
async def run_baseline(
    base_url: str,
    timeout: float,
    endpoints: list[str],
    question_ids: Optional[list[str]],
) -> list[BaselineResult]:
    """Run all golden questions against specified endpoints."""
    # Load golden questions
    if not GOLDEN_QUESTIONS_PATH.exists():
        print(f"❌ Golden questions not found at {GOLDEN_QUESTIONS_PATH}", file=sys.stderr)
        sys.exit(1)

    with open(GOLDEN_QUESTIONS_PATH, encoding="utf-8") as f:
        data = json.load(f)

    questions = data.get("questions", [])
    if question_ids:
        questions = [q for q in questions if q["id"] in question_ids]

    print(f"[INFO] Loaded {len(questions)} golden questions")
    print(f"[INFO] Target endpoints: {', '.join(endpoints)}")
    print(f"[INFO] Backend: {base_url}")
    print(f"[INFO] Timeout: {timeout}s\n")

    results: list[BaselineResult] = []

    async with httpx.AsyncClient(timeout=timeout) as client:
        for idx, q in enumerate(questions, 1):
            qid = q["id"]
            category = q["category"]
            question_text = q["question"]

            print(f"[{idx}/{len(questions)}] {qid} ({category})")

            for endpoint in endpoints:
                if endpoint == "ask":
                    payload = {"question": question_text}
                elif endpoint == "verify":
                    payload = {
                        "ai_generated_text": question_text,
                        "source_ai_name": "GoldenQuestionBaseline"
                    }
                else:
                    print(f"  ⚠️  Unknown endpoint '{endpoint}', skipping")
                    continue

                status_code, resp_json, error, latency = await call_endpoint(
                    client, base_url, endpoint, payload, timeout
                )

                claim_count = categories = classical_refs = biomedical_pmids = safety_flags = None
                if resp_json:
                    claim_count, categories, classical_refs, biomedical_pmids, safety_flags = extract_summary(resp_json)

                result = BaselineResult(
                    question_id=qid,
                    category=category,
                    question=question_text,
                    endpoint=endpoint,
                    status_code=status_code,
                    latency_ms=latency,
                    success=error is None,
                    response=resp_json,
                    error=error,
                    claim_count=claim_count,
                    categories_found=categories,
                    classical_refs=classical_refs,
                    biomedical_pmids=biomedical_pmids,
                    safety_flags=safety_flags,
                )
                results.append(result)

                status_icon = "OK" if result.success else "FAIL"
                print(f"  {status_icon} {endpoint.upper()} — {status_code} — {latency}ms — claims={claim_count}")

                # Small delay to avoid hammering the server
                await asyncio.sleep(0.15)

    return results


def save_artifacts(results: list[BaselineResult]) -> Path:
    """Save timestamped baseline results to artifacts/baseline/."""
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_path = ARTIFACTS_DIR / f"baseline_{ts}.json"

    # Convert to serializable format
    output = {
        "metadata": {
            "timestamp": datetime.now().isoformat(),
            "total_questions": len(set(r.question_id for r in results)),
            "total_requests": len(results),
            "successful": sum(1 for r in results if r.success),
            "failed": sum(1 for r in results if not r.success),
        },
        "results": [asdict(r) for r in results],
    }

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    print("\n[INFO] Saved baseline to " + str(out_path))
    return out_path


def print_summary(results: list[BaselineResult]) -> None:
    """Print a concise summary table."""
    print("\n" + "=" * 70)
    print("BASELINE SUMMARY")
    print("=" * 70)

    by_endpoint = {}
    for r in results:
        by_endpoint.setdefault(r.endpoint, {"ok": 0, "fail": 0, "latencies": []})
        if r.success:
            by_endpoint[r.endpoint]["ok"] += 1
            by_endpoint[r.endpoint]["latencies"].append(r.latency_ms)
        else:
            by_endpoint[r.endpoint]["fail"] += 1

    for ep, stats in by_endpoint.items():
        avg_lat = sum(stats["latencies"]) / len(stats["latencies"]) if stats["latencies"] else 0
        print(f"  {ep.upper():6s}  OK {stats['ok']:3d}  FAIL {stats['fail']:3d}  avg {avg_lat:.0f}ms")

    # Failures detail
    failures = [r for r in results if not r.success]
    if failures:
        print(f"\nFAILURES ({len(failures)}):")
        for f in failures:
            print(f"  • {f.question_id} [{f.endpoint}] — {f.error}")

    print("=" * 70)


# ──────────────────────────────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Cognexa baseline regression runner")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="Backend API base URL")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="Request timeout (seconds)")
    parser.add_argument("--endpoints", nargs="+", default=["ask", "verify"], choices=["ask", "verify"],
                        help="Endpoints to test")
    parser.add_argument("--questions", nargs="+", help="Specific question IDs to run (default: all)")
    parser.add_argument("--dry-run", action="store_true", help="Print plan only, don't execute")
    args = parser.parse_args()

    if args.dry_run:
        print(f"Would run against {args.base_url}")
        print(f"Endpoints: {args.endpoints}")
        print(f"Timeout: {args.timeout}s")
        print(f"Questions: {args.questions or 'ALL'}")
        print(f"Artifacts dir: {ARTIFACTS_DIR}")
        return

    print("[INFO] Starting Cognexa baseline run...\n")
    results = asyncio.run(run_baseline(args.base_url, args.timeout, args.endpoints, args.questions))
    save_artifacts(results)
    print_summary(results)

    # Exit with error code if any failures
    sys.exit(0 if all(r.success for r in results) else 1)


if __name__ == "__main__":
    main()