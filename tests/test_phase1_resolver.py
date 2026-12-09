#!/usr/bin/env python3
"""
Phase 1 smoke tests for AyurvedaEntityResolver.

Covers: Tulsi/Surasa, Trikatu vs. Trivrit, Chyawanprash, Panchakarma,
Prameha, Sandhivata vs. Amavata.

Run:
  .\\venv\\Scripts\\python.exe tests/test_phase1_resolver.py
"""

from __future__ import annotations

import sys
import io
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

_BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(_BACKEND_DIR))
sys.path.insert(0, str(_BACKEND_DIR.parent))

from entity_resolver import AyurvedaEntityResolver  # noqa: E402


def _run(label: str, query: str, resolver: AyurvedaEntityResolver) -> None:
    """Run a single resolver test and print results."""
    res = resolver.resolve(query)
    print(f"\n{'='*70}")
    print(f"TEST: {label}")
    print(f"  Query: {query}")
    print(f"  intent: {res.intent}")
    print(f"  allow_dravyaguna_properties: {res.allow_dravyaguna_properties}")
    print(f"  matched_herbs: {res.matched_herbs}")
    print(f"  matched_formulations: {res.matched_formulations}")
    print(f"  matched_concepts: {res.matched_concepts}")
    print(f"  niimh_search_terms (first 8): {res.niimh_search_terms[:8]}")
    print(f"  negative_traps (first 5): {res.negative_traps[:5]}")


def main() -> None:
    """Run all Phase 1 resolver tests."""
    resolver = AyurvedaEntityResolver()

    _run("Tulsi / Surasa (single herb)", "What are the properties of Tulsi (Surasa)?", resolver)
    _run("Trikatu vs. Trivrit (comparison)", "Compare Trikatu and Trivrit for digestion.", resolver)
    _run("Chyawanprash (formulation)", "What is Chyawanprash used for?", resolver)
    _run("Panchakarma (procedure)", "Explain Panchakarma and its five procedures.", resolver)
    _run("Prameha (vyadhi)", "What are the types of Prameha?", resolver)
    _run("Sandhivata vs. Amavata (comparison)", "How does Sandhivata differ from Amavata?", resolver)
    _run("Agni (physiology, no dravyaguna)", "What is the role of Agni in Ayurveda?", resolver)

    print(f"\n{'='*70}")
    print("ALL TESTS COMPLETED (read-only).")
    print("=" * 78)


if __name__ == "__main__":
    main()