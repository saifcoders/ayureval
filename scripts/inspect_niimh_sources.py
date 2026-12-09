#!/usr/bin/env python3
"""
Read-only exploration of NIIMH / CCRAS E-Samhita and E-Nighantu portals.

Does NOT modify any live app code or data. Performs:
  1. Reachability audit of every target URL (http + https fallback, polite timeouts).
  2. Deep read & pagination structure inspection for Bhavaprakasha Nighantu and
     E-Charaka Samhita (navigation links, dropdowns, query params, JS pagination).
  3. Follows one internal chapter/varga link (+ next-page link) and extracts a
     short shloka/herb text snippet to confirm clean crawlability (text vs image,
     Devanagari vs IAST/phonetic).

Run with the backend venv:
  .\\venv\\Scripts\\python.exe scripts/inspect_niimh_sources.py
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlparse, parse_qs

# Force UTF-8 stdout so Devanagari/BOM chars never crash on Windows cp1252.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import httpx
from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# Target URLs
# ---------------------------------------------------------------------------
SAMHITA_URLS: Dict[str, str] = {
    "E-Charaka Samhita (Read)": "http://niimh.nic.in/ebooks/ecaraka/?mod=read",
    "E-Charaka Samhita (Search)": "http://niimh.nic.in/ebooks/ecaraka/?mod=search",
    "E-Sushruta Samhita (Read)": "http://niimh.nic.in/ebooks/esushruta/index.php",
    "Madhava Nidana (Read)": "http://niimh.nic.in/ebooks/madhavanidana/index.php",
}

NIGHANTU_PORTAL = "http://niimh.nic.in/ebooks/e-Nighantu/index.php"

NIGHANTU_URLS: Dict[str, str] = {
    "Abhidhana Manjari": "http://niimh.nic.in/ebooks/e-Nighantu/abhidhanamanjari/?mod=read",
    "Abhidhana Ratnamala": "http://niimh.nic.in/ebooks/e-Nighantu/abhidhanaratnamala/?mod=read",
    "Amarakosha": "http://niimh.nic.in/ebooks/e-Nighantu/amarakosha/?mod=read",
    "Ashtanga Nighantu": "http://niimh.nic.in/ebooks/e-Nighantu/ashtanganighantu/?mod=read",
    "Kaiyadeva Nighantu": "http://niimh.nic.in/ebooks/e-Nighantu/kaiyadevanighantu/?mod=read",
    "Chamatkara Nighantu": "http://niimh.nic.in/ebooks/e-Nighantu/camatkaranighantu/?mod=read",
    "Dravyaguna Samgraha": "http://niimh.nic.in/ebooks/e-Nighantu/dravyagunasangraha/?mod=read",
    "Dhanvantari Nighantu": "http://niimh.nic.in/ebooks/e-Nighantu/dhanvantarinighantu/?mod=read",
    "Nighantu Shesha": "http://niimh.nic.in/ebooks/e-Nighantu/nighantushesha/?mod=read",
    "Paryaya Ratnamala": "http://niimh.nic.in/ebooks/e-Nighantu/paryayaratnamala/?mod=read",
    "Bhavaprakasha Nighantu": "http://niimh.nic.in/ebooks/e-Nighantu/bhavaprakashanighantu/?mod=read",
    "Madanapala Nighantu": "http://niimh.nic.in/ebooks/e-Nighantu/madanapalanighantu/?mod=read",
    "Madanadi Nighantu": "http://niimh.nic.in/ebooks/e-Nighantu/madanadinighantu/?mod=read",
    "Madhava Dravyaguna": "http://niimh.nic.in/ebooks/e-Nighantu/madhavadravyaguna/?mod=read",
    "Raja Nighantu": "http://niimh.nic.in/ebooks/e-Nighantu/rajanighantu/?mod=read",
    "Rajavallabha Nighantu": "http://niimh.nic.in/ebooks/e-Nighantu/rajavallabhanighantu/?mod=read",
    "Laghu Nighantu": "http://niimh.nic.in/ebooks/e-Nighantu/laghunighantu/?mod=read",
    "Shabda Chandrika": "http://niimh.nic.in/ebooks/e-Nighantu/shabdacandrika/?mod=read",
    "Shiva Kosha": "http://niimh.nic.in/ebooks/e-Nighantu/shivakosha/?mod=read",
    "Sarasvati Nighantu": "http://niimh.nic.in/ebooks/e-Nighantu/sarasvatinighantu/?mod=read",
    "Siddha Mantra": "http://niimh.nic.in/ebooks/e-Nighantu/siddhamantra/?mod=read",
    "Siddhasara Nighantu": "http://niimh.nic.in/ebooks/e-Nighantu/siddhasaranighantu/?mod=read",
    "Shodhala Nighantu": "http://niimh.nic.in/ebooks/e-Nighantu/shodhalanighantu/?mod=read",
    "Soushruta Nighantu": "http://niimh.nic.in/ebooks/e-Nighantu/soushrutanighatu/?mod=read",
    "Hridaya Dipika Nighantu": "http://niimh.nic.in/ebooks/e-Nighantu/hrdudayadipakanighantu/?mod=read",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 (AyurEval Research Bot/1.0)"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Charset": "utf-8",
}

DEVANAGARI_RE = re.compile(r"[\u0900-\u097f]")


@dataclass
class ReachResult:
    name: str
    url: str
    final_url: str = ""
    status: str = ""          # "OK", "REDIRECT", "ERROR"
    code: Optional[int] = None
    content_type: str = ""
    length: int = 0
    note: str = ""
    html: str = ""            # retained for deep inspection
    soup: Any = None


def _fetch(client: httpx.Client, url: str) -> ReachResult:
    """Try http then https fallback with polite timeout. Read-only GET."""
    last_exc = ""
    for scheme_url in (url, url.replace("http://", "https://", 1)):
        try:
            resp = client.get(scheme_url, headers=HEADERS, follow_redirects=True)
            ct = resp.headers.get("content-type", "")
            res = ReachResult(
                name="",
                url=url,
                final_url=str(resp.url),
                code=resp.status_code,
                content_type=ct,
                length=len(resp.content),
                html=resp.text if "html" in ct.lower() else "",
            )
            if resp.status_code == 200 and "html" in ct.lower():
                res.status = "OK"
                return res
            if resp.status_code in (301, 302, 303, 307, 308) or str(resp.url) != scheme_url:
                res.status = "REDIRECT"
                res.note = f"final={resp.url}"
                # keep html if any
                if "html" in ct.lower():
                    res.html = resp.text
                    res.status = "OK"
                    return res
                return res
            res.status = "ERROR"
            res.note = f"HTTP {resp.status_code} ({ct})"
            last_exc = res.note
        except Exception as exc:
            last_exc = f"{type(exc).__name__}: {exc}"
            continue
    return ReachResult(name="", url=url, status="ERROR", note=last_exc)


def audit_reachability() -> List[ReachResult]:
    print("=" * 78)
    print("1. REACHABILITY AUDIT")
    print("=" * 78)
    results: List[ReachResult] = []
    with httpx.Client(timeout=httpx.Timeout(8.0, connect=5.0)) as client:
        all_targets = [("Nighantu Portal", NIGHANTU_PORTAL)]
        all_targets += list(SAMHITA_URLS.items())
        all_targets += list(NIGHANTU_URLS.items())
        for name, url in all_targets:
            r = _fetch(client, url)
            r.name = name
            results.append(r)
            icon = {"OK": "[OK]  ", "REDIRECT": "[REDIR]", "ERROR": "[FAIL]"}.get(r.status, "[?]")
            print(f"  {icon} {name:<34} {r.status:<8} code={r.code} {r.note}")
            if r.status == "OK":
                print(f"           -> {r.final_url}  ({r.length} bytes, {r.content_type.split(';')[0]})")
    return results


def _nav_summary(soup: BeautifulSoup, base_url: str) -> Dict[str, Any]:
    """Summarize navigation structure: links, dropdowns, query params, JS."""
    info: Dict[str, Any] = {"links": [], "selects": [], "query_params": [], "js": False}

    # <a> links
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        text = a.get_text(strip=True)
        if href and not href.startswith(("#", "javascript:")):
            info["links"].append((text[:40], urljoin(base_url, href)))
        if href.lower().startswith("javascript:"):
            info["js"] = True

    # <select> dropdowns
    for sel in soup.find_all("select"):
        opts = [(o.get("value", ""), o.get_text(strip=True)[:30]) for o in sel.find_all("option")][:8]
        info["selects"].append({"name": sel.get("name", ""), "options": opts})

    # query params in the base URL
    q = parse_qs(urlparse(base_url).query)
    info["query_params"] = {k: v for k, v in q.items()}

    # JS pagination hints
    if re.search(r"onclick|location\.href|\.js['\"]", soup.get_text() + str(soup)[:5000], re.I):
        info["js"] = True

    return info


def deep_inspect(name: str, url: str, reach: List[ReachResult]) -> None:
    print("\n" + "=" * 78)
    print(f"2. DEEP READ & PAGINATION: {name}")
    print("=" * 78)
    # find the reach result html
    html = ""
    final_url = url
    for r in reach:
        if r.name == name and r.html:
            html = r.html
            final_url = r.final_url or url
            break
    if not html:
        print("  [skip] no HTML retrieved (unreachable).")
        return

    soup = BeautifulSoup(html, "html.parser")
    nav = _nav_summary(soup, final_url)

    print(f"  Final URL: {final_url}")
    print(f"  Query params: {nav['query_params'] or '(none)'}")
    print(f"  JS-driven navigation detected: {nav['js']}")
    print(f"  <select> dropdowns: {len(nav['selects'])}")
    for s in nav["selects"][:3]:
        print(f"    - name='{s['name']}' options={s['options'][:5]}")
    print(f"  <a> links found: {len(nav['links'])} (showing first 8)")
    for text, href in nav["links"][:8]:
        print(f"    - '{text}' -> {href}")

    # Follow one internal chapter/varga link (same-domain only; skip external + nav links).
    _NAV_TEXT = re.compile(r"^(read|home|search|about|abbreviations?|phonetic|contents?|user manual|e-nighantu.*|firefox|internet explorer)", re.I)
    target_link = None
    for text, href in nav["links"]:
        host = urlparse(href).netloc.lower()
        if "niimh.nic.in" not in host and "iihm" not in host:
            continue  # skip external links (microsoft, firefox, etc.)
        if _NAV_TEXT.match(text):
            continue  # skip nav/footer links
        if re.search(r"\d|varga|sthan|adhyay|chapter|parichhed", text, re.I) or re.search(r"\d", href):
            target_link = (text, href)
            break

    # If navigation is dropdown/JS-based (no usable <a> chapter link), construct
    # a chapter URL from the select params and try that to load real content.
    if not target_link and nav["selects"]:
        base = final_url.split("?")[0]
        params = []
        for s in nav["selects"]:
            if s["name"] == "scriptName" and s["options"]:
                params.append(f"scriptName={s['options'][0][0]}")
            elif s["name"] == "selSthana" and s["options"]:
                params.append(f"selSthana={s['options'][0][0]}")
            elif s["name"] == "selAdhyaya" and s["options"]:
                params.append(f"selAdhyaya={s['options'][0][0]}")
        if params:
            constructed = base + "?mod=read&" + "&".join(params)
            target_link = ("(constructed from dropdowns)", constructed)
            print(f"  [note] No same-domain <a> chapter link; constructed dropdown URL: {constructed}")

    if not target_link:
        print("  [warn] no internal chapter link to follow.")
        return

    text, href = target_link
    print(f"\n  Following internal link: '{text}' -> {href}")
    with httpx.Client(timeout=httpx.Timeout(8.0, connect=5.0)) as client:
        try:
            resp = client.get(href, headers=HEADERS, follow_redirects=True)
            print(f"    HTTP {resp.status_code}  final={resp.url}  ({len(resp.content)} bytes)")
            if resp.status_code != 200 or "html" not in resp.headers.get("content-type", "").lower():
                print("    [warn] non-HTML or error response; cannot extract text.")
                return
            csoup = BeautifulSoup(resp.text, "html.parser")

            # Detect images vs text
            imgs = csoup.find_all("img")
            text_len = len(csoup.get_text(strip=True))
            print(f"    <img> tags on page: {len(imgs)}  |  extractable text chars: {text_len}")

            # Script / transliteration detection
            body_text = csoup.get_text(" ", strip=True)
            has_dev = bool(DEVANAGARI_RE.search(body_text))
            has_iast = bool(re.search(r"[āīūṛṃḥśṣṭḍṇ]", body_text))
            print(f"    Devanagari present: {has_dev}  |  IAST/phonetic diacritics present: {has_iast}")

            # Extract a short snippet (first substantive paragraph)
            snippet = ""
            for p in csoup.find_all(["p", "div", "td", "li"]):
                t = p.get_text(" ", strip=True)
                if len(t) > 40 and (DEVANAGARI_RE.search(t) or re.search(r"[āīūṛṃḥśṣṭḍṇ]", t)):
                    snippet = t[:240]
                    break
            if not snippet:
                snippet = body_text[:240]
            print(f"    Snippet: {snippet}")

            # Next-page link?
            next_link = None
            for a in csoup.find_all("a", href=True):
                t = a.get_text(strip=True).lower()
                if any(k in t for k in ["next", "next page", "→", ">>", "aage", "agla"]):
                    next_link = urljoin(str(resp.url), a["href"])
                    break
            if next_link:
                print(f"    Next-page link found: {next_link}")
                try:
                    r2 = client.get(next_link, headers=HEADERS, follow_redirects=True)
                    print(f"      -> HTTP {r2.status_code} ({len(r2.content)} bytes)")
                except Exception as exc:
                    print(f"      -> next-page fetch failed: {exc}")
            else:
                print("    Next-page link: (none detected)")
        except Exception as exc:
            print(f"    [error] failed to follow link: {type(exc).__name__}: {exc}")


def main() -> None:
    reach = audit_reachability()

    # Summary
    print("\n" + "=" * 78)
    print("REACHABILITY SUMMARY")
    print("=" * 78)
    ok = [r for r in reach if r.status == "OK"]
    redir = [r for r in reach if r.status == "REDIRECT"]
    fail = [r for r in reach if r.status == "ERROR"]
    print(f"  OK: {len(ok)}  |  REDIRECT: {len(redir)}  |  ERROR: {len(fail)}  (total {len(reach)})")
    if fail:
        print("  Non-working URLs:")
        for r in fail:
            print(f"    - {r.name}: {r.url}  ({r.note})")

    # Deep inspection
    deep_inspect("Bhavaprakasha Nighantu", NIGHANTU_URLS["Bhavaprakasha Nighantu"], reach)
    deep_inspect("E-Charaka Samhita (Read)", SAMHITA_URLS["E-Charaka Samhita (Read)"], reach)

    print("\n" + "=" * 78)
    print("DONE (read-only; no app files modified).")
    print("=" * 78)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[interrupted]")
        sys.exit(130)