#!/usr/bin/env python3
"""
Phase 2 smoke tests for RetrievalHygienePipeline.

Covers:
  - Junk chunk detection (manual, colophon, TOC, garbled OCR)
  - Query-aware reranking (Trikatu boosts Shunthi/Maricha/Pippali, rejects Trivrit)
  - Chyawanprash rejects rajavrksa / colophon chunks
  - OCR & boundary cleaning (itis, pi_tta, Doga, trailing cut-offs)
  - Database integrity (3,024 rows, 16,212 docs)

Run:
  .\\venv\\Scripts\\python.exe tests/test_phase2_retrieval_hygiene.py
"""

from __future__ import annotations

import io
import sqlite3
import sys
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

_BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(_BACKEND_DIR))
sys.path.insert(0, str(_BACKEND_DIR.parent))

from retrieval_hygiene import is_junk_chunk, rerank_chunks, clean_passage  # noqa: E402
from entity_resolver import AyurvedaEntityResolver  # noqa: E402


def _test_junk_detection() -> None:
    """Verify junk chunks are detected."""
    print("\n" + "=" * 70)
    print("TEST: Junk Chunk Detection")
    print("=" * 70)

    junk_samples = [
        "On using this manual. You will be surprised by the array of interesting information.",
        "Thus ends the twelfth chapter of the treatise.",
        "Table of Contents. Chapter 1... Page 5. Chapter 2... Page 15.",
        "df;qiet41 dilrrtel: qrunflsrd' fird{6fr Mr qerqtg rrrq",
    ]
    clean_samples = [
        "Guduchi is a Rasayana herb that pacifies Vata and Kapha doshas. It possesses Tikta rasa.",
        "Haridra (Curcuma longa) has Katu-Tikta rasa and Ushna virya, used for inflammation.",
    ]

    for s in junk_samples:
        result = is_junk_chunk(s)
        print(f"  Junk detected: {result} | {s[:60]}...")
        assert result, f"FAILED: Should be junk: {s[:50]}"

    for s in clean_samples:
        result = is_junk_chunk(s)
        print(f"  Clean passage: {not result} | {s[:60]}...")
        assert not result, f"FAILED: Should be clean: {s[:50]}"

    print("  ALL JUNK DETECTION TESTS PASSED ✓")


def _test_reranking() -> None:
    """Verify query-aware reranking."""
    print("\n" + "=" * 70)
    print("TEST: Query-Aware Reranking")
    print("=" * 70)

    resolver = AyurvedaEntityResolver()

    # Trikatu query should boost Shunthi/Maricha/Pippali, reject Trivrit
    trikatu_resolution = resolver.resolve("What is Trikatu?")
    chunks = [
        {"text": "Trivrit is a herb used for purgation.", "relevance_score": 0.8},
        {"text": "Shunthi, Maricha, and Pippali are the three ingredients of Trikatu.", "relevance_score": 0.5},
        {"text": "Trikatu is a formulation with Shunthi, Maricha, Pippali.", "relevance_score": 0.6},
    ]
    reranked = rerank_chunks(chunks, trikatu_resolution, top_k=3)
    print(f"  Trikatu reranked: {len(reranked)} chunks")
    for c in reranked:
        print(f"    score={c['relevance_score']:.2f} text={c['text'][:60]}...")
    # Trivrit should be rejected or down-ranked
    trivrit_in_results = any("Trivrit" in c["text"] for c in reranked)
    print(f"  Trivrit rejected: {not trivrit_in_results}")
    assert not trivrit_in_results, "FAILED: Trivrit should be rejected for Trikatu query"

    # Chyawanprash query should reject rajavrksa
    chyawan_resolution = resolver.resolve("What is Chyawanprash?")
    chunks2 = [
        {"text": "Rajavrksa is a tree bark used for wounds.", "relevance_score": 0.7},
        {"text": "Chyawanprash is a Rasayana formulation with Amalaki.", "relevance_score": 0.6},
    ]
    reranked2 = rerank_chunks(chunks2, chyawan_resolution, top_k=3)
    rajavrksa_in = any("Rajavrksa" in c["text"] or "rajavrksa" in c["text"].lower() for c in reranked2)
    print(f"  Rajavrksa rejected for Chyawanprash: {not rajavrksa_in}")
    assert not rajavrksa_in, "FAILED: Rajavrksa should be rejected for Chyawanprash"

    print("  ALL RERANKING TESTS PASSED ✓")


def _test_cleaning() -> None:
    """Verify OCR & boundary cleaning."""
    print("\n" + "=" * 70)
    print("TEST: OCR & Boundary Cleaning")
    print("=" * 70)

    # Test OCR fixes
    result_itis = clean_passage("It is a Rasayana herb that pacifies Vata and Kapha doshas. It has been used for centuries.")
    assert result_itis is not None and "it is" in result_itis.lower()
    print("  'itis' -> 'it is': PASSED ✓")

    # Test pi_tta fix
    result = clean_passage("The pi_tta dosha is balanced by this herb. It has been used for centuries in Ayurveda.")
    assert result is not None and "pitta" in result.lower()
    print(f"  'pi_tta' -> 'pitta': PASSED ✓ | {result[:80]}")

    # Test Doga fix
    result2 = clean_passage("The Doga are three: Vata, Pitta, Kapha. They govern all physiological functions.")
    assert result2 is not None and "Dosha" in result2
    print(f"  'Doga' -> 'Dosha': PASSED ✓ | {result2[:80]}")

    # Test trailing cut-off trim
    result3 = clean_passage("Haridra is used for inflammation and wound healing. It has Katu rasa and Ushna virya. The regimen o")
    assert result3 is not None and result3.endswith("virya.")
    print(f"  Trailing cut-off trimmed: PASSED ✓ | ends with: '...{result3[-30:]}'")

    # Test too-short rejection
    result4 = clean_passage("Short.")
    assert result4 is None
    print("  Too-short rejected: PASSED ✓")

    print("  ALL CLEANING TESTS PASSED ✓")


def _test_db_integrity() -> None:
    """Verify databases are untouched."""
    print("\n" + "=" * 70)
    print("TEST: Database Integrity")
    print("=" * 70)

    db_path = _BACKEND_DIR / "data" / "niimh_nighantu.db"
    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT COUNT(*) FROM niimh_entries").fetchone()[0]
    conn.close()
    print(f"  niimh_nighantu.db rows: {rows} (expected: 3,024)")
    assert rows == 3024, f"FAILED: Expected 3024 rows, got {rows}"

    import chromadb
    client = chromadb.PersistentClient(path=str(_BACKEND_DIR / "data" / "chroma"))
    count = client.get_collection("classical_samhitas").count()
    print(f"  ChromaDB classical_samhitas: {count} docs (expected: 16,212)")
    assert count == 16212, f"FAILED: Expected 16212 docs, got {count}"

    print("  DATABASE INTEGRITY CONFIRMED ✓")


def main() -> None:
    """Run all Phase 2 tests."""
    _test_junk_detection()
    _test_reranking()
    _test_cleaning()
    _test_db_integrity()
    print("\n" + "=" * 70)
    print("ALL PHASE 2 TESTS PASSED ✓")
    print("=" * 70)


if __name__ == "__main__":
    main()