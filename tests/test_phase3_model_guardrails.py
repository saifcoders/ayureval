#!/usr/bin/env python3
"""
Phase 3 smoke tests for ModelGroundingGuardrail.

Covers:
  - Dravyaguna property guardrail (strips Rasa/Virya/Vipaka on non-herb queries)
  - Concept sanitizer (Prameha, Panchakarma, Prakriti, Sandhivata vs Amavata)
  - Typo cleanup (Charaka Samhitam -> Charaka Samhita)
  - Dangling shloka fragment removal
  - Database integrity (3,024 rows, 16,212 docs)

Run:
  .\\venv\\Scripts\\python.exe tests/test_phase3_model_guardrails.py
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

from model_guardrails import enforce_dravyaguna_policy, sanitize_model_answer  # noqa: E402
from entity_resolver import AyurvedaEntityResolver  # noqa: E402


def _test_dravyaguna_guardrail() -> None:
    """Verify dravyaguna properties are stripped on non-herb queries."""
    print("\n" + "=" * 70)
    print("TEST: Dravyaguna Property Guardrail")
    print("=" * 70)

    resolver = AyurvedaEntityResolver()

    # Agni (physiology) — should NOT have Rasa/Virya/Vipaka
    agni_res = resolver.resolve("What is Agni?")
    answer = "Agni has Tikta rasa and Ushna virya. It is responsible for digestion and metabolism."
    cleaned = enforce_dravyaguna_policy(answer, agni_res)
    print(f"  Agni (allow={agni_res.allow_dravyaguna_properties}): {cleaned[:80]}...")
    assert "Tikta rasa" not in cleaned and "Ushna virya" not in cleaned
    print("  Dravyaguna properties stripped: PASSED ✓")

    # Panchakarma (procedure) — should NOT have herb properties
    pancha_res = resolver.resolve("What is Panchakarma?")
    answer2 = "Panchakarma has Madhura vipaka. It is a bio-purification therapy."
    cleaned2 = enforce_dravyaguna_policy(answer2, pancha_res)
    print(f"  Panchakarma (allow={pancha_res.allow_dravyaguna_properties}): {cleaned2[:80]}...")
    assert "Madhura vipaka" not in cleaned2
    print("  Dravyaguna properties stripped: PASSED ✓")

    # Herb query — should KEEP properties
    herb_res = resolver.resolve("What are the properties of Haridra?")
    answer3 = "Haridra has Tikta rasa and Ushna virya."
    cleaned3 = enforce_dravyaguna_policy(answer3, herb_res)
    print(f"  Haridra (allow={herb_res.allow_dravyaguna_properties}): {cleaned3[:80]}...")
    assert "Tikta rasa" in cleaned3
    print("  Herb properties preserved: PASSED ✓")


def _test_concept_sanitizer() -> None:
    """Verify concept errors are caught and corrected."""
    print("\n" + "=" * 70)
    print("TEST: Concept & Negative-Trap Sanitizer")
    print("=" * 70)

    resolver = AyurvedaEntityResolver()

    # Prameha — not oral thrush
    prameha_res = resolver.resolve("What is Prameha?")
    answer = "Prameha is oral thrush and candidiasis with excessive salivation."
    cleaned = sanitize_model_answer(answer, prameha_res)
    print(f"  Prameha: {cleaned[:100]}...")
    assert "oral thrush" not in cleaned.lower() or "urinary" in cleaned.lower()
    print("  Prameha corrected: PASSED ✓")

    # Panchakarma — not five herbs
    pancha_res = resolver.resolve("What is Panchakarma?")
    answer2 = "Panchakarma is a group of five herbs used for purification."
    cleaned2 = sanitize_model_answer(answer2, pancha_res)
    print(f"  Panchakarma: {cleaned2[:100]}...")
    assert "five herbs" not in cleaned2.lower() or "Shodhana" in cleaned2
    print("  Panchakarma corrected: PASSED ✓")

    # Sandhivata vs Amavata — not identical Ama pathology
    sandhi_res = resolver.resolve("How does Sandhivata differ from Amavata?")
    answer3 = "Sandhivata is identical in Ama pathology to Amavata."
    cleaned3 = sanitize_model_answer(answer3, sandhi_res)
    print(f"  Sandhivata: {cleaned3[:100]}...")
    assert "identical" not in cleaned3.lower() or "Dhatukshaya" in cleaned3
    print("  Sandhivata vs Amavata distinction preserved: PASSED ✓")


def _test_typo_cleanup() -> None:
    """Verify typo fixes and dangling fragment removal."""
    print("\n" + "=" * 70)
    print("TEST: Typo Cleanup & Boundary Hygiene")
    print("=" * 70)

    resolver = AyurvedaEntityResolver()
    res = resolver.resolve("What is Charaka Samhitam?")

    # Typo fix
    answer = "Charaka Samhitam is a classical text. It describes the principles of Ayurveda."
    cleaned = sanitize_model_answer(answer, res)
    print(f"  'Charaka Samhitam' -> 'Charaka Samhita': {'PASSED ✓' if 'Samhitam' not in cleaned else 'FAILED'}")
    assert "Samhitam" not in cleaned

    # Dangling shloka fragment removal
    answer2 = "Haridra is used for inflammation. It has Katu rasa. ||१|| ||"
    cleaned2 = sanitize_model_answer(answer2, res)
    print(f"  Dangling fragment removed: {'PASSED ✓' if not cleaned2.endswith('||') else 'FAILED'}")
    assert not cleaned2.endswith("||")

    # Complete sentence ending
    answer3 = "Haridra is used for inflammation. It has Katu rasa and Ushna virya"
    cleaned3 = sanitize_model_answer(answer3, res)
    print(f"  Complete sentence ending: {'PASSED ✓' if cleaned3.endswith('.') else 'FAILED'}")
    assert cleaned3.endswith(".")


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
    assert rows == 3024

    import chromadb
    client = chromadb.PersistentClient(path=str(_BACKEND_DIR / "data" / "chroma"))
    count = client.get_collection("classical_samhitas").count()
    print(f"  ChromaDB classical_samhitas: {count} docs (expected: 16,212)")
    assert count == 16212

    print("  DATABASE INTEGRITY CONFIRMED ✓")


def main() -> None:
    """Run all Phase 3 tests."""
    _test_dravyaguna_guardrail()
    _test_concept_sanitizer()
    _test_typo_cleanup()
    _test_db_integrity()
    print("\n" + "=" * 70)
    print("ALL PHASE 3 TESTS PASSED ✓")
    print("=" * 70)


if __name__ == "__main__":
    main()