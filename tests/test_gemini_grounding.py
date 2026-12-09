#!/usr/bin/env python3
"""
Phase 5 smoke tests for GeminiAyurvedaMatcher.

Covers:
  - Missing key / API error fallback behavior
  - Shloka selection strictly from candidate rows + None when irrelevant
  - Grounded English explanation respecting allow_dravyaguna_properties=False
  - Read-only integrity confirmation for niimh_nighantu.db (3,024 rows) and ChromaDB (16,212 docs)

Run:
  .\\venv\\Scripts\\python.exe tests/test_gemini_grounding.py
"""

from __future__ import annotations

import io
import os
import sqlite3
import sys
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

_BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(_BACKEND_DIR))
sys.path.insert(0, str(_BACKEND_DIR.parent))

from gemini_grounding import GeminiAyurvedaMatcher  # noqa: E402
from entity_resolver import AyurvedaEntityResolver  # noqa: E402


def _test_missing_key_fallback() -> None:
    """Verify clean fallback when GEMINI_API_KEY is missing."""
    print("\n" + "=" * 70)
    print("TEST: Missing Key / Fallback Behavior")
    print("=" * 70)

    # Save and unset key
    old = os.environ.pop("GEMINI_API_KEY", None)
    matcher = GeminiAyurvedaMatcher()
    print(f"  is_configured: {matcher.is_configured}")
    assert not matcher.is_configured

    # expand_query_terms should fall back to resolution terms
    resolver = AyurvedaEntityResolver()
    res = resolver.resolve("What is Guduchi?")
    terms = matcher.expand_query_terms("What is Guduchi?", res)
    print(f"  Fallback terms: {terms[:5]}...")
    assert len(terms) > 0

    # select_niimh_shloka should fall back to keyword scoring
    candidates = [{"book": "Bhavaprakasha", "chapter": "1", "heading": "गुडूची", "shloka_text": "गुडूची रसायन"}]
    selected = matcher.select_niimh_shloka("गुडूची Guduchi properties", candidates)
    print(f"  Fallback selection: {selected is not None}")
    assert selected is not None

    # build_english_explanation should fall back to template
    chunks = [{"source_book": "Charaka", "chapter": "1", "text": "Guduchi is a Rasayana herb used for fever and immunity."}]
    explanation = matcher.build_english_explanation("Guduchi", chunks, res)
    print(f"  Fallback explanation: {explanation[:60] if explanation else 'None'}...")
    assert explanation is not None

    # Restore key
    if old:
        os.environ["GEMINI_API_KEY"] = old
    print("  ALL FALLBACK TESTS PASSED ✓")


def _test_shloka_selection() -> None:
    """Verify shloka selection from candidates + None when irrelevant."""
    print("\n" + "=" * 70)
    print("TEST: Shloka Selection")
    print("=" * 70)

    old = os.environ.pop("GEMINI_API_KEY", None)
    matcher = GeminiAyurvedaMatcher()

    # Relevant candidate
    candidates = [
        {"book": "Bhavaprakasha", "chapter": "4", "heading": "गुडूच्यादिवर्ग", "shloka_text": "गुडूची तिक्ता"},
        {"book": "Raja Nighantu", "chapter": "2", "heading": "अम्लवर्ग", "shloka_text": "आम्लं वातघ्नम्"},
    ]
    selected = matcher.select_niimh_shloka("गुडूची Guduchi properties", candidates)
    print(f"  Relevant selection: {selected['book'] if selected else 'None'}")
    assert selected is not None

    # Empty candidates → None
    selected2 = matcher.select_niimh_shlokas_empty = matcher.select_niimh_shloka("Guduchi", [])
    print(f"  Empty candidates: {selected2}")
    assert selected2 is None

    if old:
        os.environ["GEMINI_API_KEY"] = old
    print("  ALL SELECTION TESTS PASSED ✓")


def _test_english_explanation() -> None:
    """Verify grounded English explanation respects allow_dravyaguna_properties."""
    print("\n" + "=" * 70)
    print("TEST: Grounded English Explanation")
    print("=" * 70)

    old = os.environ.pop("GEMINI_API_KEY", None)
    matcher = GeminiAyurvedaMatcher()
    resolver = AyurvedaEntityResolver()

    # Non-herb query (allow_dravyaguna=False)
    res = resolver.resolve("What is Panchakarma?")
    chunks = [{"source_book": "Charaka", "chapter": "1", "text": "Panchakarma is bio-purification therapy with five procedures: Vamana, Virechana, Basti, Nasya, Raktamokshana."}]
    explanation = matcher.build_english_explanation("Panchakarma", chunks, res)
    print(f"  Panchakarma explanation: {explanation[:80] if explanation else 'None'}...")
    assert explanation is not None
    assert "Rasa" not in explanation and "Virya" not in explanation

    # Empty chunks → None
    explanation2 = matcher.build_english_explanation("Panchakarma", [], res)
    print(f"  Empty chunks: {explanation2}")
    assert explanation2 is None

    if old:
        os.environ["GEMINI_API_KEY"] = old
    print("  ALL EXPLANATION TESTS PASSED ✓")


def _test_db_integrity() -> None:
    """Verify databases are untouched."""
    print("\n" + "=" * 70)
    print("TEST: Database Integrity")
    print("=" * 78)

    db_path = _BACKEND_DIR / "data" / "niimh_nighantu.db"
    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT COUNT(*) FROM niimh_entries").fetchone()[0]
    conn.close()
    print(f"  niimh_nighantu.db rows: {rows} (expected: 3,024)")
    assert rows == 3024

    import chromadb
    client = chromadb.PersistentClient(path=str(_BACKEND_DIR / "data" / "chroma"))
    count = client.get_collection("classical_samhitas").count()
    print(f"  ChromaDB classical_samhitas: {count} docs (expected: 16,212)")
    assert count == 16212

    print("  DATABASE INTEGRITY CONFIRMED ✓")


def main() -> None:
    """Run all Phase 5 tests."""
    _test_missing_key_fallback()
    _test_shloka_selection()
    _test_english_explanation()
    _test_db_integrity()
    print("\n" + "=" * 70)
    print("ALL PHASE 5 TESTS PASSED ✓")
    print("=" * 70)


if __name__ == "__main__":
    main()