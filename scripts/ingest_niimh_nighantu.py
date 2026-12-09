#!/usr/bin/env python3
"""
Two-stage NIIMH E-Nighantu ingestion via Playwright (headless Chromium).

Stage 1 (--stage 1): Open Bhavaprakasha Nighantu in Devanagari, inspect the DOM
  (dropdowns, pagination controls, content blocks), save the FIRST extracted
  record to SQLite, and print a verification summary.

Stage 2 (--stage 2): Traverse every chapter and every page/step via the single
  '>' control, with polite delays, deduplication, and checkpoint/resume.
  Saves every shloka/entry to SQLite (separate DB; existing ChromaDB 14,308
  chunks are left intact).

Store: backend/data/niimh_nighantu.db  (SQLite, WAL)

Run:
  .\\venv\\Scripts\\python.exe scripts/ingest_niimh_nighantu.py --stage 1
  .\\venv\\Scripts\\python.exe scripts/ingest_niimh_nighantu.py --stage 2
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
BASE_URL = "https://niimh.nic.in/ebooks/e-Nighantu/bhavaprakashanighantu/?mod=read"
BOOK_NAME = "Bhavaprakasha Nighantu"
NAV_SELECT = "selAdhyaya"  # outer dropdown to iterate (selAdhyaya or selSthana)
NAV_SELECT2 = ""  # optional inner dropdown for nested books (e.g. selAdhyaya within selSthana)
BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
DB_PATH = BACKEND_DIR / "data" / "niimh_nighantu.db"
POLITE_DELAY_SEC = 0.3
PAGE_TIMEOUT_MS = 15000


# ---------------------------------------------------------------------------
# SQLite store
# ---------------------------------------------------------------------------
def get_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS niimh_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            book TEXT, script TEXT, chapter TEXT, adhikaran_sutra TEXT,
            heading TEXT, shloka_text TEXT, step_index INTEGER,
            source_url TEXT, content_hash TEXT UNIQUE, created_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS niimh_checkpoint (
            chapter TEXT PRIMARY KEY, last_step INTEGER, updated_at TEXT
        )
    """)
    conn.commit()
    return conn


def content_hash(text: str) -> str:
    return hashlib.md5(text.strip().encode("utf-8")).hexdigest()


def save_entry(conn: sqlite3.Connection, entry: Dict[str, Any]) -> bool:
    """Insert entry; returns True if new, False if duplicate."""
    ch = content_hash(entry.get("shloka_text", ""))
    try:
        conn.execute(
            "INSERT INTO niimh_entries (book,script,chapter,adhikaran_sutra,heading,"
            "shloka_text,step_index,source_url,content_hash,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                entry.get("book"), entry.get("script"), entry.get("chapter"),
                entry.get("adhikaran_sutra"), entry.get("heading"),
                entry.get("shloka_text"), entry.get("step_index"),
                entry.get("source_url"), ch,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False


def save_checkpoint(conn: sqlite3.Connection, chapter: str, step: int) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO niimh_checkpoint (chapter,last_step,updated_at) VALUES (?,?,?)",
        (chapter, step, datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()


def get_checkpoint(conn: sqlite3.Connection, chapter: str) -> int:
    row = conn.execute(
        "SELECT last_step FROM niimh_checkpoint WHERE chapter=?", (chapter,)
    ).fetchone()
    return row["last_step"] if row else -1


# ---------------------------------------------------------------------------
# DOM inspection helpers
# ---------------------------------------------------------------------------
def dump_dom_structure(page, label: str = "") -> Dict[str, Any]:
    """Inspect and print the DOM structure: selects, controls, content areas."""
    info: Dict[str, Any] = {"selects": [], "controls": [], "content_len": 0}

    # <select> dropdowns
    selects = page.query_selector_all("select")
    for sel in selects:
        name = sel.get_attribute("name") or sel.get_attribute("id") or "?"
        opts = page.eval_on_selector_all(
            f"select[name='{name}'] option",
            "els => els.map(o => [o.value, o.textContent.trim().slice(0,40)])",
        )
        info["selects"].append({"name": name, "options": opts[:12]})
        print(f"    <select name='{name}'> ({len(opts)} options): {opts[:6]}")

    # Clickable controls (links, buttons, inputs, onclick elements)
    controls = page.eval_on_selector_all(
        "a, button, input[type=button], input[type=submit], [onclick]",
        """els => els.map(e => ({
            tag: e.tagName, text: (e.textContent||e.value||'').trim().slice(0,30),
            href: e.href||'', onclick: (e.getAttribute('onclick')||'').slice(0,80),
            id: e.id||'', cls: e.className||''
        })).filter(c => c.text || c.onclick || c.href)""",
    )
    pag_kw = re.compile(r"next|prev|first|last|>>|<<|>|<|aage|agla|step", re.I)
    info["controls"] = [c for c in controls if pag_kw.search(c["text"] + c["onclick"] + c["href"])]
    print(f"    Total clickable elements: {len(controls)} | pagination-like: {len(info['controls'])}")
    # Print ALL controls (first 15) so we can see the pagination mechanism
    for c in controls[:15]:
        print(f"      [{c['tag']}] text='{c['text']}' onclick='{c['onclick']}' id='{c['id']}' href='{c['href'][:40]}'")

    # Main content length
    body_text = page.inner_text("body")
    info["content_len"] = len(body_text)
    print(f"    Body text length: {info['content_len']} chars")
    # Check for iframes (content may load inside)
    iframes = page.query_selector_all("iframe")
    if iframes:
        print(f"    <iframe> count: {len(iframes)}")
        for i, f in enumerate(iframes[:3]):
            src = f.get_attribute("src") or ""
            print(f"      iframe[{i}] src='{src[:80]}'")
    return info


def select_script_and_chapter(page, script: str = "DEVANAGARI", chapter: str = "1", adhi: str = "1") -> None:
    """Select the script, nav section, and first adhikaran via the dropdowns."""
    # Select script
    try:
        page.select_option("select[name='scriptName']", label=script, timeout=5000)
        time.sleep(0.5)
    except Exception as exc:
        print(f"    [warn] script select failed: {exc}")
    # Select sthana (if present)
    try:
        page.select_option("select[name='selSthana']", "1", timeout=3000)
        time.sleep(0.3)
    except Exception:
        pass
    # Select the nav dropdown (selAdhyaya or selSthana depending on book)
    try:
        page.select_option(f"select[name='{NAV_SELECT}']", chapter, timeout=5000)
        time.sleep(0.8)
    except Exception as exc:
        print(f"    [warn] {NAV_SELECT} select failed: {exc}")
    # Select adhikaran/sutra (loads actual shloka content)
    try:
        page.select_option("select[name='selAdhi']", adhi, timeout=5000)
        time.sleep(0.3)
    except Exception:
        pass
    # Submit the form (POST) to load server-rendered shloka content
    try:
        with page.expect_navigation(timeout=8000):
            page.evaluate("document.pageForm.submit()")
        page.wait_for_load_state("networkidle", timeout=8000)
        time.sleep(0.8)
    except Exception:
        try:
            page.evaluate("document.pageForm.submit()")
            page.wait_for_load_state("networkidle", timeout=8000)
            time.sleep(0.8)
        except Exception as exc:
            print(f"    [warn] form submit failed: {exc}")


def extract_content(page) -> Dict[str, Any]:
    """Extract the main shloka/verse text and headings from the current page.

    The actual shloka is the LAST Devanagari block with verse markers (|| or ॥),
    appearing after the TOC/navigation shell.
    """
    text = page.inner_text("body")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    # Verse lines: contain || or ॥ markers + Devanagari
    verse_lines = [ln for ln in lines if re.search(r"[\u0900-\u097f]", ln) and ("||" in ln or "॥" in ln)]
    if verse_lines:
        # Take the last contiguous block of verse lines (the actual shloka)
        shloka = " ".join(verse_lines[-6:])
        # Heading: the Devanagari line just before the verse block
        heading = verse_lines[0][:80] if len(verse_lines) == 1 else ""
        # Try to find heading from non-verse Devanagari lines near the end
        deva_lines = [ln for ln in lines if re.search(r"[\u0900-\u097f]", ln)]
        if deva_lines and not heading:
            # The heading is typically the last non-verse Devanagari line before verses
            for ln in reversed(deva_lines):
                if ln not in verse_lines and len(ln) > 5:
                    heading = ln[:80]
                    break
    else:
        # Fallback: last substantive Devanagari lines
        deva_lines = [ln for ln in lines if re.search(r"[\u0900-\u097f]", ln)]
        substantive = [ln for ln in deva_lines if len(ln) > 30]
        shloka = " ".join(substantive[-6:]) if substantive else ""
        heading = substantive[-1][:80] if substantive else ""
    return {"shloka_text": shloka, "heading": heading, "all_text": text}


def click_next(page) -> bool:
    """Click the single '>' (next step) control via changeAdhi JS. Returns True if advanced."""
    # Check if the '>' button is disabled (end of chapter)
    try:
        disabled = page.evaluate("""() => {
            const btns = document.querySelectorAll("input[onclick*='changeAdhi']");
            for (const b of btns) {
                if (b.value === '>') { return b.disabled || false; }
            }
            return true;
        }""")
        if disabled:
            return False
    except Exception:
        pass

    try:
        page.evaluate("""() => {
            const btns = document.querySelectorAll("input[onclick*='changeAdhi']");
            for (const b of btns) {
                if (b.value === '>') { b.click(); return; }
            }
        }""")
    except Exception:
        return False
    # Wait for the POST navigation to complete
    try:
        page.wait_for_load_state("networkidle", timeout=5000)
    except Exception:
        pass
    time.sleep(POLITE_DELAY_SEC)
    return True


# ---------------------------------------------------------------------------
# Stage 1
# ---------------------------------------------------------------------------
def run_stage1() -> None:
    print("=" * 78)
    print("STAGE 1: First-Page Inspection & Single-Record Save Test")
    print("=" * 78)
    conn = get_db()
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
        )
        context = browser.new_context()
        page = context.new_page()
        print(f"\n  Opening: {BASE_URL}")
        page.goto(BASE_URL, wait_until="networkidle", timeout=PAGE_TIMEOUT_MS)
        time.sleep(1.0)
        print(f"  Page title: {page.title()}")

        print("\n  --- DOM STRUCTURE (landing) ---")
        dump_dom_structure(page, "landing")

        print("\n  --- Selecting DEVANAGARI + Chapter 1 ---")
        # Inspect form action before selecting
        form_info = page.evaluate("""() => {
            const f = document.pageForm;
            return f ? {action: f.action, method: f.method, id: f.id} : null;
        }""")
        print(f"  Form info: {form_info}")
        select_script_and_chapter(page, "DEVANAGARI", "1")
        time.sleep(1.0)

        print("\n  --- DOM STRUCTURE (after chapter select) ---")
        dump_dom_structure(page, "chapter1")

        print("\n  --- Extracting first record ---")
        content = extract_content(page)
        entry = {
            "book": "Bhavaprakasha Nighantu",
            "script": "DEVANAGARI",
            "chapter": "1",
            "adhikaran_sutra": "",
            "heading": content["heading"],
            "shloka_text": content["shloka_text"],
            "step_index": 0,
            "source_url": page.url,
        }
        saved = save_entry(conn, entry)
        print(f"  Saved first record: {'NEW' if saved else 'DUPLICATE'}")
        print(f"  Heading: {entry['heading'][:80]}")
        print(f"  Shloka (first 200 chars): {entry['shloka_text'][:200]}")

        # Try clicking next to verify pagination works
        print("\n  --- Testing '>' (next step) control ---")
        # Method 1: click the input[value='>'] button
        clicked = click_next(page)
        print(f"  Next clicked (button): {clicked}")
        if clicked:
            time.sleep(1.0)
            content2 = extract_content(page)
            print(f"  After-next URL: {page.url}")
            print(f"  After-next heading: {content2['heading'][:80]}")
            print(f"  After-next shloka (first 120): {content2['shloka_text'][:120]}")
            entry2 = dict(entry)
            entry2["step_index"] = 1
            entry2["heading"] = content2["heading"]
            entry2["shloka_text"] = content2["shloka_text"]
            entry2["source_url"] = page.url
            saved2 = save_entry(conn, entry2)
            print(f"  Saved second record: {'NEW' if saved2 else 'DUPLICATE'}")

        browser.close()

    # Summary
    total = conn.execute("SELECT COUNT(*) c FROM niimh_entries").fetchone()["c"]
    print("\n" + "=" * 78)
    print("STAGE 1 SUMMARY")
    print("=" * 78)
    print(f"  Total records in store: {total}")
    print(f"  Store: {DB_PATH}")
    for row in conn.execute("SELECT * FROM niimh_entries LIMIT 5"):
        print(f"  [{row['id']}] ch={row['chapter']} step={row['step_index']} "
              f"head='{row['heading'][:40]}' shloka='{row['shloka_text'][:60]}'")
    conn.close()


# ---------------------------------------------------------------------------
# Stage 2
# ---------------------------------------------------------------------------
def run_stage2(max_chapters: int = 99, max_steps_per_chapter: int = 200,
               start_chapter: str = "1", end_chapter: str = "99",
               book_url: str = "", book_name: str = "", nav_select: str = "",
               nav_select2: str = "") -> None:
    global BASE_URL, BOOK_NAME, NAV_SELECT, NAV_SELECT2
    if book_url:
        BASE_URL = book_url
    if book_name:
        BOOK_NAME = book_name
    if nav_select:
        NAV_SELECT = nav_select
    if nav_select2:
        NAV_SELECT2 = nav_select2
    print("=" * 78)
    print("STAGE 2: Full Chapter & Page Traversal Into Database")
    print(f"  Book: {BOOK_NAME} | URL: {BASE_URL}")
    print(f"  Nav select: {NAV_SELECT}" + (f" + {NAV_SELECT2}" if NAV_SELECT2 else "") + f" | Chapter range: {start_chapter} .. {end_chapter} | max_steps={max_steps_per_chapter}")
    print("=" * 78)
    conn = get_db()
    chapters_visited = 0
    total_saved = 0
    total_dup = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
        )
        context = browser.new_context()
        page = context.new_page()
        page.goto(BASE_URL, wait_until="networkidle", timeout=PAGE_TIMEOUT_MS)
        time.sleep(1.0)
        select_script_and_chapter(page, "DEVANAGARI", "1")
        time.sleep(1.0)

        # Get list of nav options (selAdhyaya or selSthana depending on book)
        chapter_opts = page.eval_on_selector_all(
            f"select[name='{NAV_SELECT}'] option",
            "els => els.map(o => o.value).filter(v => v)",
        )
        print(f"  {NAV_SELECT} options available: {len(chapter_opts)} -> {chapter_opts[:15]}")
        # Filter by start/end range (handle non-numeric values gracefully)
        def _to_int(v):
            try:
                return int(v)
            except (ValueError, TypeError):
                return -1
        sc, ec = _to_int(start_chapter), _to_int(end_chapter)
        if sc < 0:
            sc = 1
        if ec < 0:
            ec = 99
        chapters_to_visit = [c for c in chapter_opts if _to_int(c) < 0 or (sc <= _to_int(c) <= ec)][:max_chapters]
        if not chapters_to_visit:
            chapters_to_visit = chapter_opts[:max_chapters]  # fallback: take all
        print(f"  Chapters to visit ({len(chapters_to_visit)}): {chapters_to_visit}")

        for ch in chapters_to_visit:
            chapters_visited += 1
            print(f"\n  --- Chapter {ch} ---")
            # Select outer NAV_SELECT (retry up to 3 times)
            loaded = False
            for attempt in range(3):
                try:
                    page.select_option(f"select[name='{NAV_SELECT}']", ch, timeout=5000)
                    time.sleep(0.3)
                    try:
                        page.evaluate("document.pageForm.submit()")
                    except Exception:
                        pass
                    page.wait_for_load_state("networkidle", timeout=8000)
                    time.sleep(0.8)
                    loaded = True
                    break
                except Exception as exc:
                    print(f"    [retry {attempt+1}] select failed: {exc}")
                    time.sleep(1.5)
            if not loaded:
                print(f"    [skip] could not load {ch}")
                continue

            if NAV_SELECT2:
                # Nested: iterate inner select options (e.g. selAdhyaya within selSthana)
                inner_opts = page.eval_on_selector_all(
                    f"select[name='{NAV_SELECT2}'] option",
                    "els => els.map(o => o.value).filter(v => v)",
                )
                print(f"    Inner {NAV_SELECT2} options: {len(inner_opts)} -> {inner_opts[:8]}")
                for inner in inner_opts:
                    ch_id = f"{ch}:{inner}"
                    try:
                        page.select_option(f"select[name='{NAV_SELECT2}']", inner, timeout=5000)
                        time.sleep(0.3)
                        try:
                            page.evaluate("document.pageForm.submit()")
                        except Exception:
                            pass
                        page.wait_for_load_state("networkidle", timeout=8000)
                        time.sleep(0.8)
                    except Exception as exc:
                        print(f"    [warn] inner {inner} failed: {exc}")
                        continue
                    resume_step = get_checkpoint(conn, ch_id)
                    step = 0
                    prev_text = ""
                    while step < max_steps_per_chapter:
                        content = extract_content(page)
                        text = content["shloka_text"]
                        if text and text != prev_text:
                            entry = {
                                "book": BOOK_NAME, "script": "DEVANAGARI", "chapter": ch_id,
                                "adhikaran_sutra": "", "heading": content["heading"],
                                "shloka_text": text, "step_index": step, "source_url": page.url,
                            }
                            if save_entry(conn, entry):
                                total_saved += 1
                            else:
                                total_dup += 1
                            prev_text = text
                        if not click_next(page):
                            break
                        step += 1
                    save_checkpoint(conn, ch_id, step)
                    print(f"    {ch_id}: {step} steps, saved={total_saved}, dups={total_dup}")
            else:
                # Single-level traversal (original behavior)
                resume_step = get_checkpoint(conn, ch)
                step = 0
                prev_text = ""
                while step < max_steps_per_chapter:
                    content = extract_content(page)
                    text = content["shloka_text"]
                    if text and text != prev_text:
                        entry = {
                            "book": BOOK_NAME, "script": "DEVANAGARI", "chapter": ch,
                            "adhikaran_sutra": "", "heading": content["heading"],
                            "shloka_text": text, "step_index": step, "source_url": page.url,
                        }
                        if save_entry(conn, entry):
                            total_saved += 1
                        else:
                            total_dup += 1
                        prev_text = text
                    if not click_next(page):
                        print(f"    No more '>' (end of chapter {ch} at step {step}).")
                        break
                    step += 1
                save_checkpoint(conn, ch, step)
                print(f"    Chapter {ch}: {step} steps, saved so far={total_saved}, dups={total_dup}")

        browser.close()

    # Final report
    total = conn.execute("SELECT COUNT(*) c FROM niimh_entries").fetchone()["c"]
    print("\n" + "=" * 78)
    print("STAGE 2 REPORT")
    print("=" * 78)
    print(f"  Chapters visited: {chapters_visited}")
    print(f"  Total entries saved (new): {total_saved}")
    print(f"  Duplicates skipped: {total_dup}")
    print(f"  Total rows in store: {total}")
    print(f"  Store: {DB_PATH}")
    print("\n  Sample entries from different chapters:")
    for row in conn.execute(
        "SELECT chapter, step_index, heading, substr(shloka_text,1,80) st "
        "FROM niimh_entries GROUP BY chapter ORDER BY chapter LIMIT 8"
    ):
        print(f"  ch={row['chapter']} step={row['step_index']} "
              f"head='{row['heading'][:40]}' shloka='{row['st']}'")
    conn.close()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description="NIIMH E-Nighantu ingestion (Playwright).")
    ap.add_argument("--stage", type=int, choices=[1, 2], required=True)
    ap.add_argument("--max-chapters", type=int, default=99)
    ap.add_argument("--max-steps", type=int, default=200)
    ap.add_argument("--start-chapter", type=str, default="1")
    ap.add_argument("--end-chapter", type=str, default="99")
    ap.add_argument("--book-url", type=str, default="")
    ap.add_argument("--book-name", type=str, default="")
    ap.add_argument("--nav-select", type=str, default="")
    ap.add_argument("--nav-select2", type=str, default="")
    args = ap.parse_args()
    if args.stage == 1:
        run_stage1()
    else:
        run_stage2(max_chapters=args.max_chapters, max_steps_per_chapter=args.max_steps,
                   start_chapter=args.start_chapter, end_chapter=args.end_chapter,
                   book_url=args.book_url, book_name=args.book_name, nav_select=args.nav_select,
                   nav_select2=args.nav_select2)


if __name__ == "__main__":
    main()