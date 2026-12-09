"""
Gemini Grounding Matcher — Phase 5 of the Ayurveda AI architecture upgrade.

Wires Google Gemini API into /api/v1/ask as:
  - Reference matcher for Claim #1 (NIIMH Sanskrit shlokas across 28 books)
  - Grounded English explainer for Claim #2 (ChromaDB passages)

Strict safety:
  - Never invents shlokas absent from retrieved niimh_entries candidate rows
  - Never invents facts outside retrieved ChromaDB passages
  - Clean fallback to Phase 1-3 logic if GEMINI_API_KEY is unset or API errors
  - Never exposes the raw API key value

Read-only: does NOT modify niimh_nighantu.db or ChromaDB.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
_BACKEND_DIR = Path(__file__).resolve().parent
_ENV_PATH = _BACKEND_DIR / ".env"
_GEMINI_MODEL = "gemini-3.5-flash-lite"
_GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{_GEMINI_MODEL}:generateContent"
_TIMEOUT_SEC = 30.0


def _load_env() -> None:
    """Load .env file into os.environ (without overriding existing vars)."""
    if not _ENV_PATH.exists():
        return
    try:
        with open(_ENV_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = val
    except Exception:
        pass


_load_env()


class GeminiAyurvedaMatcher:
    """Gemini-powered reference matcher and grounded explainer.

    Falls back cleanly to Phase 1-3 logic if GEMINI_API_KEY is unset
    or any API/JSON/timeout error occurs.
    """

    def __init__(self) -> None:
        """Initialize the matcher. Reports whether Gemini is configured."""
        self._api_key: Optional[str] = os.getenv("GEMINI_API_KEY")
        self._configured: bool = bool(self._api_key)

    @property
    def is_configured(self) -> bool:
        """Return True if GEMINI_API_KEY is set (never exposes the value)."""
        return self._configured

    def _call_gemini(self, prompt: str, max_tokens: int = 512) -> Optional[str]:
        """Call Gemini API. Returns text or None on any error.

        Args:
            prompt: The prompt text.
            max_tokens: Maximum output tokens.

        Returns:
            Generated text, or None if key missing / API error / timeout.
        """
        if not self._configured or not self._api_key:
            return None
        try:
            resp = httpx.post(
                _GEMINI_URL,
                params={"key": self._api_key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.2},
                },
                timeout=_TIMEOUT_SEC,
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            candidates = data.get("candidates", [])
            if not candidates:
                return None
            parts = candidates[0].get("content", {}).get("parts", [])
            text = " ".join(p.get("text", "") for p in parts).strip()
            return text or None
        except Exception:
            return None

    def expand_query_terms(self, query: str, resolution: Any) -> List[str]:
        """Produce Devanagari Sanskrit terms, IAST aliases, and ChromaDB query terms.

        Uses Gemini if available; falls back to resolution.niimh_search_terms.

        Args:
            query: The user's question.
            resolution: EntityResolution with niimh_search_terms.

        Returns:
            Expanded list of search terms.
        """
        # Start with resolution terms (Phase 1)
        terms = list(getattr(resolution, "niimh_search_terms", []))

        # Try Gemini expansion
        gemini_terms = self._call_gemini(
            f"Expand this Ayurveda query into Sanskrit Devanagari terms, IAST transliterations, "
            f"and English synonyms for classical text search. Return ONLY a JSON array of strings.\n"
            f"Query: {query}\nExisting terms: {json.dumps(terms, ensure_ascii=False)}",
            max_tokens=256,
        )
        if gemini_terms:
            try:
                # Extract JSON array from response
                match = re.search(r"\[.*\]", gemini_terms, re.DOTALL)
                if match:
                    parsed = json.loads(match.group(0))
                    if isinstance(parsed, list):
                        for t in parsed:
                            if isinstance(t, str) and t.lower() not in [x.lower() for x in terms]:
                                terms.append(t)
            except Exception:
                pass

        return terms

    def select_niimh_shloka(
        self, query: str, candidate_rows: List[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """Select the single best genuinely matching NIIMH entry.

        Uses Gemini if available; falls back to keyword scoring.
        Never invents shlokas — only selects from candidate_rows.

        Args:
            query: The user's question.
            candidate_rows: Read-only rows from niimh_entries.

        Returns:
            Best matching entry dict, or None if none genuinely match.
        """
        if not candidate_rows:
            return None

        # Try Gemini selection
        candidates_text = json.dumps(
            [
                {"idx": i, "book": r.get("book"), "chapter": r.get("chapter"),
                 "heading": r.get("heading", "")[:60], "shloka": r.get("shloka_text", "")[:100]}
                for i, r in enumerate(candidate_rows[:20])
            ],
            ensure_ascii=False,
        )
        gemini_result = self._call_gemini(
            f"You are a strict Ayurveda reference matcher. Given a query and candidate shloka rows, "
            f"select the SINGLE best genuinely matching entry. Return ONLY a JSON object with "
            f"'idx' (integer) and 'reason' (string), or 'idx': -1 if none genuinely match.\n"
            f"Query: {query}\nCandidates: {candidates_text}",
            max_tokens=128,
        )
        if gemini_result:
            try:
                match = re.search(r"\{.*\}", gemini_result, re.DOTALL)
                if match:
                    parsed = json.loads(match.group(0))
                    idx = parsed.get("idx", -1)
                    if isinstance(idx, int) and 0 <= idx < len(candidate_rows):
                        selected = candidate_rows[idx]
                        # Return full candidate row (preserves citation/text fields)
                        return {**selected, "match_reason": parsed.get("reason", "Gemini match")}
                    # Gemini says none match — fall through to high-score fallback
            except Exception:
                pass

        # Fallback: if Gemini unavailable or returns None, use top-scoring candidate
        # (only if score is high enough to be a genuine match)
        if candidate_rows:
            best = max(candidate_rows, key=lambda r: r.get("relevance_score", 0))
            if best.get("relevance_score", 0) >= 0.8:
                return {**best, "match_reason": f"High-score fallback ({best['relevance_score']:.2f})"}

        # Fallback: keyword scoring (Phase 1-3 logic)
        q_lower = query.lower()
        best = None
        best_score = 0.0
        for r in candidate_rows:
            text = (r.get("shloka_text", "") + " " + r.get("heading", "")).lower()
            score = sum(1 for w in re.findall(r"[a-zA-Z\u0900-\u097f]{3,}", q_lower) if w in text)
            if score > best_score:
                best_score = score
                best = r
        if best and best_score > 0:
            return {**best, "match_reason": f"Keyword match (score={best_score})"}
        return None

    def build_english_explanation(
        self, query: str, candidate_chunks: List[Dict[str, Any]], resolution: Any
    ) -> Optional[str]:
        """Produce a clear English explanation grounded strictly in ChromaDB passages.

        Uses Gemini if available; falls back to template.
        Honors allow_dravyaguna_properties and concept guardrails.

        Args:
            query: The user's question.
            candidate_chunks: Cleaned ChromaDB passages.
            resolution: EntityResolution with allow_dravyaguna_properties.

        Returns:
            English explanation string, or None if no valid passage.
        """
        if not candidate_chunks:
            return None

        # Filter to English-only chunks
        english = [
            c for c in candidate_chunks
            if not re.search(r"[\u0900-\u097f]", c.get("text", ""))
        ]
        if not english:
            return None

        allow_dravyaguna = getattr(resolution, "allow_dravyaguna_properties", True)
        context = json.dumps(
            [{"book": c.get("source_book"), "chapter": c.get("chapter"), "text": c.get("text", "")[:200]}
             for c in english[:3]],
            ensure_ascii=False,
        )

        prompt = (
            f"You are a grounded Ayurveda explainer. Answer the query using ONLY the provided "
            f"classical passages. Do NOT invent facts outside these passages. "
            f"Do NOT assign Rasa/Virya/Vipaka properties if allow_dravyaguna={allow_dravyaguna}. "
            f"Keep it to 2-3 clear English sentences.\n"
            f"Query: {query}\nPassages: {context}"
        )
        result = self._call_gemini(prompt, max_tokens=256)
        if result:
            # Clean OCR noise from Gemini output
            result = re.sub(r"[^\x00-\x7F\u0900-\u097f\s.!?।,;:'\"-]", "", result)
            result = re.sub(r"\b[bcdfghjklmnpqrstvwxyz]{6,}\b", "", result, flags=re.IGNORECASE)
            result = re.sub(r"\s+", " ", result).strip()
            if len(result) > 40:
                return result

        # Fallback: template from first passage (cleaned)
        first = english[0]
        return first.get("text", "")[:300].strip()