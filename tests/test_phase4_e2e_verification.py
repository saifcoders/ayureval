#!/usr/bin/env python3
"""
Phase 4 end-to-end verification (read-only) for the upgraded /api/v1/ask pipeline.

Exercises: AyurvedaEntityResolver -> NIIMH lookup -> RetrievalHygienePipeline ->
ModelGroundingGuardrail -> Claim Verdict flow across 20 queries.

Does NOT modify niimh_nighantu.db or ChromaDB. Uses FastAPI TestClient (in-process).

Run:
  .\\venv\\Scripts\\python.exe tests/test_phase4_e2e_verification.py
"""

from __future__ import annotations

import io
import re
import sqlite3
import sys
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

_BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(_BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

# 8 re-test queries
RETEST_QUERIES = [
    ("Tulsi", "What are the properties of Tulsi (Surasa)?"),
    ("Trikatu", "What is Trikatu and its ingredients?"),
    ("Prakriti", "What is Prakriti in Ayurveda?"),
    ("Panchakarma", "Explain Panchakarma and its five procedures."),
    ("Prameha", "What are the types of Prameha?"),
    ("Sandhivata vs Amavata", "How does Sandhivata differ from Amavata?"),
    ("Jwara", "What is the classical treatment of Jwara (fever)?"),
    ("Chyawanprash", "What is Chyawanprash used for?"),
]

# 12 new unseen queries
NEW_QUERIES = [
    ("Haridra", "What are the Ayurvedic properties of Haridra (turmeric)?"),
    ("Arjuna", "What are the classical uses of Arjuna?"),
    ("Sapta Dhatu", "What are the Sapta Dhatu in Ayurveda?"),
    ("Yashtimadhu", "What are the properties of Yashtimadhu?"),
    ("Sitopaladi", "What is Sitopaladi used for?"),
    ("Dashamoola", "What is Dashamoola and its composition?"),
    ("Four types of Agni", "What are the four types of Agni?"),
    ("Rasayana vs Vajikarana", "How does Rasayana differ from Vajikarana?"),
    ("Amlapitta", "What is Amlapitta and its causes?"),
    ("Virechana Karma", "What is Virechana Karma in Panchakarma?"),
    ("Raktapitta", "What are the types of Raktapitta?"),
    ("Basti Chikitsa", "What is Basti Chikitsa in Ayurveda?"),
]

ALL_QUERIES = RETEST_QUERIES + NEW_QUERIES

# Forbidden strings
FORBIDDEN_JUNK = ["on using this manual", "thus ends the", "this is the summary"]
FORBIDDEN_CONCEPTS = ["five herbs", "oral thrush", "trivrit", "rajavrksa"]
DRAVYAGUNA_TERMS = ["rasa", "virya", "vipaka"]
NON_HERB_QUERIES = {"Panchakarma", "Prakriti", "Prameha", "Four types of Agni", "Virechana Karma", "Basti Chikitsa", "Sapta Dhatu", "Rasayana vs Vajikarana", "Amlapitta", "Raktapitta", "Sandhivata vs Amavata"}


def _check_no_junk(claim2_text: str, label: str) -> bool:
    """Check no junk strings in Claim #2."""
    t = claim2_text.lower()
    for junk in FORBIDDEN_JUNK:
        if junk in t:
            print(f"  FAIL [{label}]: junk '{junk}' found in Claim #2")
            return False
    return True


def _check_no_concept_hallucination(claim2_text: str, label: str) -> bool:
    """Check no concept hallucinations."""
    t = claim2_text.lower()
    for hall in FORBIDDEN_CONCEPTS:
        if hall in t:
            print(f"  FAIL [{label}]: hallucination '{hall}' found")
            return False
    return True


def _check_no_dravyaguna_leak(claim2_text: str, label: str) -> bool:
    """Check no Rasa/Virya/Vipaka on non-herb queries (word-boundary match)."""
    if label not in NON_HERB_QUERIES:
        return True
    for term in DRAVYAGUNA_TERMS:
        if re.search(r"\b" + term + r"\b", claim2_text, re.IGNORECASE):
            print(f"  FAIL [{label}]: dravyaguna term '{term}' leaked")
            return False
    return True


def main() -> None:
    """Run the Phase 4 E2E verification suite."""
    client = TestClient(app)

    print("=" * 78)
    print("PHASE 4 E2E VERIFICATION — /api/v1/ask Pipeline")
    print("=" * 78)
    print(f"  Total queries: {len(ALL_QUERIES)} (8 re-test + 12 new)")
    print("=" * 78)

    results = []
    all_pass = True

    for label, q in ALL_QUERIES:
        r = client.post("/api/v1/ask", json={"question": q})
        if r.status_code != 200:
            print(f"  FAIL [{label}]: HTTP {r.status_code}")
            all_pass = False
            results.append((label, "HTTP_ERR", "-", "-"))
            continue

        d = r.json()
        claims = d.get("claims", [])
        claim1 = next((c for c in claims if c.get("claim_id") == 1), {})
        claim2 = next((c for c in claims if c.get("claim_id") == 2), {})

        c1_status = claim1.get("category", "?")
        c2_status = claim2.get("category", "?")
        c2_text = claim2.get("claim_text", "")

        # Checks
        ok = True
        ok &= _check_no_junk(c2_text, label)
        ok &= _check_no_concept_hallucination(c2_text, label)
        ok &= _check_no_dravyaguna_leak(c2_text, label)

        if not ok:
            all_pass = False

        results.append((label, c1_status[:12], c2_status[:12], "PASS" if ok else "FAIL"))

    # Summary table
    print("\n" + "=" * 78)
    print("SUMMARY TABLE")
    print("=" * 78)
    print(f"  {'Query':<28} {'Claim#1':<14} {'Claim#2':<14} {'Checks'}")
    print("  " + "-" * 72)
    for label, c1, c2, checks in results:
        print(f"  {label:<28} {c1:<14} {c2:<14} {checks}")

    print("\n" + "=" * 78)
    print(f"  OVERALL: {'ALL PASSED ✓' if all_pass else 'SOME FAILED ✗'}")
    print("=" * 78)

    # DB integrity
    db_path = _BACKEND_DIR / "data" / "niimh_nighantu.db"
    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT COUNT(*) FROM niimh_entries").fetchone()[0]
    conn.close()
    print(f"  niimh_nighantu.db rows: {rows} (expected: 3,024) {'✓' if rows == 3024 else '✗'}")

    import chromadb
    cl = chromadb.PersistentClient(path=str(_BACKEND_DIR / "data" / "chroma"))
    cnt = cl.get_collection("classical_samhitas").count()
    print(f"  ChromaDB classical_samhitas: {cnt} docs (expected: 16,212) {'✓' if cnt == 16212 else '✗'}")

    client.close()
    print("\nDONE (read-only; no modifications).")


if __name__ == "__main__":
    main()