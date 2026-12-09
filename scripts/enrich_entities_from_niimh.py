#!/usr/bin/env python3
"""
Read-only enrichment of data/ayurveda_entities.json from niimh_nighantu.db.

Opens the SQLite database in READ-ONLY mode (mode=ro URI) and extracts
herb titles / synonyms from niimh_entries. Merges any new aliases into
data/ayurveda_entities.json without duplicating existing entries.

Does NOT INSERT / UPDATE / DELETE / ALTER the database file.

Run:
  .\\venv\\Scripts\\python.exe scripts/enrich_entities_from_niimh.py
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_DB_PATH = _BACKEND_DIR / "data" / "niimh_nighantu.db"
_ENTITIES_PATH = _BACKEND_DIR.parent / "data" / "ayurveda_entities.json"


def open_readonly(db_path: Path) -> sqlite3.Connection:
    """Open SQLite database in strict read-only mode.

    Args:
        db_path: Path to the SQLite database file.

    Returns:
        Read-only sqlite3.Connection.
    """
    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def extract_niimh_herb_titles(conn: sqlite3.Connection) -> List[Dict[str, str]]:
    """Extract distinct herb titles / headings from niimh_entries (read-only).

    Args:
        conn: Read-only SQLite connection.

    Returns:
        List of dicts with 'book', 'chapter', 'heading'.
    """
    rows = conn.execute(
        "SELECT DISTINCT book, chapter, heading FROM niimh_entries LIMIT 500"
    ).fetchall()
    return [{"book": r["book"], "chapter": r["chapter"], "heading": r["heading"]} for r in rows]


def merge_aliases(entities: Dict[str, Any], niimh_titles: List[Dict[str, str]]) -> int:
    """Merge new aliases from NIIMH titles into entities JSON (in-memory).

    Args:
        entities: The loaded ayurveda_entities.json dict.
        niimh_titles: Extracted NIIMH titles.

    Returns:
        Number of new aliases added.
    """
    added = 0
    herbs = entities.get("herbs", {})
    for title in niimh_titles:
        heading = title.get("heading", "")
        # Extract Devanagari tokens from heading
        deva_tokens = [t for t in heading.split() if any("\u0900" <= c <= "\u097f" for c in t)]
        for herb_name, info in herbs.items():
            existing = set()
            for _lang, vals in info.get("aliases", {}).items():
                if isinstance(vals, list):
                    existing.update(v.lower() for v in vals)
            for tok in deva_tokens:
                if tok.lower() not in existing and len(tok) > 2:
                    info.setdefault("aliases", {}).setdefault("sanskrit", []).append(tok)
                    existing.add(tok.lower())
                    added += 1
    return added


def main() -> None:
    """Run the read-only enrichment."""
    print("=" * 70)
    print("NIIMH Read-Only Entity Enrichment")
    print("=" * 70)

    if not _DB_PATH.exists():
        print(f"ERROR: Database not found at {_DB_PATH}")
        sys.exit(1)

    # Open read-only
    conn = open_readonly(_DB_PATH)
    print(f"Opened (read-only): {_DB_PATH}")

    # Inspect schema
    tables = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()
    print(f"Tables: {[t['name'] for t in tables]}")

    # Extract titles
    titles = extract_niimh_herb_titles(conn)
    print(f"Extracted {len(titles)} distinct title rows (read-only).")
    conn.close()

    # Load entities JSON
    with open(_ENTITIES_PATH, "r", encoding="utf-8") as f:
        entities = json.load(f)

    # Merge
    added = merge_aliases(entities, titles)
    print(f"New aliases merged: {added}")

    # Write back (only JSON file, NOT the database)
    with open(_ENTITIES_PATH, "w", encoding="utf-8") as f:
        json.dump(entities, f, ensure_ascii=False, indent=2)
    print(f"Updated: {_ENTITIES_PATH}")
    print("Database file was NOT modified (read-only mode).")


if __name__ == "__main__":
    main()