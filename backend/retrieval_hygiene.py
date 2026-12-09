"""
Retrieval Hygiene Pipeline — Phase 2 of the Ayurveda AI architecture upgrade.

Provides:
  - is_junk_chunk(text): Detect TOC/index/manual/colophon/garbled-OCR passages
  - rerank_chunks(chunks, resolution, top_k): Boost/penalize/reject chunks
  - clean_passage(text): OCR normalization + sentence boundary trimming

Read-only: does NOT modify niimh_nighantu.db or ChromaDB.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# Junk / Non-Content Passage Detector
# ---------------------------------------------------------------------------

# Table-of-contents / index / manual / colophon signals
_JUNK_SIGNALS = [
    r"on using this manual",
    r"if you are new to",
    r"table of contents",
    r"pharmacology and drug categories",
    r"you will be surprised by the array",
    r"thus ends the",
    r"this is the summary",
    r"final section",
    r"in the treatise of",
    r"redacted by",
    r"complete in vols",
    r"editor (?:&|and) translator",
    r"preface",
    r"foreword",
]

# Compiled regex for junk signals
_JUNK_RE = re.compile("|".join(_JUNK_SIGNALS), re.IGNORECASE)

# Colophon / chapter-ending patterns
_COLOPHON_RE = re.compile(
    r"(?:thus ends?|iti\s+.*(?:end|finish|complete)|end of (?:the )?(?:chapter|section|book))",
    re.IGNORECASE,
)


def is_junk_chunk(text: str) -> bool:
    """Detect and reject non-content passages (TOC, index, manual, colophon, garbled OCR).

    Args:
        text: The passage text to evaluate.

    Returns:
        True if the chunk is junk/non-content and should be rejected.
    """
    if not text or len(text.strip()) < 10:
        return True

    t_lower = text.lower()

    # Check for junk signals (manual, TOC, preface, etc.)
    if _JUNK_RE.search(t_lower):
        return True

    # Check for colophon / chapter-ending patterns
    if _COLOPHON_RE.search(text):
        return True

    # Check for high garbled-OCR density
    # Count symbol/digit characters vs alphanumeric
    symbols = len(re.findall(r"[^a-zA-Z0-9\s\u0900-\u097f]", text))
    alnum = len(re.findall(r"[a-zA-Z0-9\u0900-\u097f]", text))
    total = symbols + alnum
    if total > 0 and symbols / total > 0.35:
        return True

    # Check for mojibake patterns (mixed ASCII-Devanagari garble)
    # e.g., "df;qiet41", "dilrrtel:"
    mojibake = re.findall(r"[a-zA-Z]{2,}[\d;:{}\[\]|\\]{1,}[a-zA-Z]{2,}", text)
    if len(mojibake) >= 2:
        return True

    # Check for low English-word ratio (gibberish text with few real words)
    words = re.findall(r"[a-zA-Z]{3,}", text)
    if len(words) >= 5:
        # Common English words that should appear in real text
        common = {"the", "and", "for", "are", "with", "that", "this", "from", "have", "been", "used", "herb", "dosha", "rasa", "virya", "pitta", "kapha", "vata", "ayurveda", "classical", "text", "chapter", "book"}
        real = sum(1 for w in words if w.lower() in common)
        if real / len(words) < 0.15:
            return True

    # Check for consonant-heavy gibberish (5+ consonants in a row, case-insensitive)
    gibberish = re.findall(r"\b[bcdfghjklmnpqrstvwxyz]{6,}\b", t_lower)
    if len(gibberish) >= 2:
        return True

    return False


# ---------------------------------------------------------------------------
# Query-Aware Reranker
# ---------------------------------------------------------------------------

def rerank_chunks(
    chunks: List[Dict[str, Any]],
    resolution: Any,
    top_k: int = 3,
) -> List[Dict[str, Any]]:
    """Rerank retrieved chunks using query-aware boost/penalize/reject.

    Args:
        chunks: List of passage dicts with 'text', 'relevance_score', etc.
        resolution: EntityResolution with chroma_boost_terms and negative_traps.
        top_k: Maximum number of chunks to return.

    Returns:
        Reranked and filtered list of chunks.
    """
    if not chunks:
        return []

    boost_terms = [t.lower() for t in getattr(resolution, "chroma_boost_terms", [])]
    negative_traps = [t.lower() for t in getattr(resolution, "negative_traps", [])]

    # Extract key terms from negative traps (first significant word)
    trap_keywords = []
    for trap in negative_traps:
        words = [w for w in re.findall(r"[a-zA-Z\u0900-\u097f]{3,}", trap)]
        if words:
            trap_keywords.append(words[0].lower())  # First word is usually the herb name

    scored: List[tuple[float, Dict[str, Any]]] = []

    for chunk in chunks:
        text = chunk.get("text", "")
        if not text or is_junk_chunk(text):
            continue

        t_lower = text.lower()
        base_score = float(chunk.get("relevance_score", 0.0))

        # Penalize / reject negative traps (check both full phrase and key terms)
        trap_hits = sum(1 for trap in negative_traps if trap in t_lower)
        trap_hits += sum(1 for kw in trap_keywords if kw in t_lower)
        if trap_hits > 0:
            base_score -= 1.0 * trap_hits  # Strong penalty to reject negative traps

        # Boost for chroma_boost_terms
        boost_hits = sum(1 for term in boost_terms if term in t_lower)
        base_score += 0.3 * boost_hits

        # Reject if score too low
        if base_score < 0.15:
            continue

        scored.append((base_score, chunk))

    # Sort by score descending
    scored.sort(key=lambda x: x[0], reverse=True)

    # Update relevance_score and return top_k
    result = []
    for score, chunk in scored[:top_k]:
        chunk["relevance_score"] = min(score, 1.0)
        result.append(chunk)

    return result


# ---------------------------------------------------------------------------
# OCR & Sentence Boundary Cleaner
# ---------------------------------------------------------------------------

# Common OCR typo fixes
_OCR_FIXES = [
    (r"\bitis\b", "it is"),
    (r"\bfoocl\b", "food"),
    (r"\bhiderance\b", "hindrance"),
    (r"\bDoga\b", "Dosha"),
    (r"\bofthe\b", "of the"),
    (r"\bisan\b", "is an"),
    (r"\bpi_tta\b", "pitta"),
    (r"\bpi_tta\b", "pitta"),
    (r"\bitis\b", "it is"),
    (r"\bfoocl\b", "food"),
    (r"\bhiderance\b", "hindrance"),
    (r"\bDoga\b", "Dosha"),
    (r"\bofthe\b", "of the"),
    (r"\bisan\b", "is an"),
]

# Compile OCR fixes
_OCR_FIXES_COMPILED = [(re.compile(p, re.IGNORECASE), r) for p, r in _OCR_FIXES]


def clean_passage(text: str) -> Optional[str]:
    """Clean OCR artifacts and trim broken sentence boundaries.

    Args:
        text: The passage text to clean.

    Returns:
        Cleaned passage string, or None if too short/low quality.
    """
    if not text:
        return None

    # Apply OCR fixes
    for pattern, replacement in _OCR_FIXES_COMPILED:
        text = pattern.sub(replacement, text)

    # Fix stray underscores inside words (e.g., "pi_tta" -> "pitta")
    text = re.sub(r"(?<=[a-zA-Z])_(?=[a-zA-Z])", "", text)

    # Remove stray inline garbled symbol clusters
    # e.g., "df;qiet41" -> "" (but preserve valid punctuation)
    text = re.sub(r"[;:{}\[\]|\\]{2,}", "", text)

    # Remove non-ASCII symbols (keep Devanagari and basic punctuation)
    text = re.sub(r"[^\x00-\x7F\u0900-\u097f\s.!?।,;:'\"-]", "", text)

    # Collapse whitespace
    text = re.sub(r"\s+", " ", text).strip()

    # Trim broken leading fragment (starts mid-word or lowercase partial clause)
    # If starts with lowercase letter, find first capital letter or sentence start
    if text and text[0].islower():
        # Find first sentence boundary or capital letter
        match = re.search(r"(?:^|\.\s+)([A-Z])", text)
        if match:
            text = text[match.start():].strip()
        else:
            # No capital found — check if it starts mid-word
            # If first word is a partial (no vowel), trim it
            first_word = text.split()[0] if text.split() else ""
            if first_word and not re.search(r"[aeiouAEIOU]", first_word):
                text = " ".join(text.split()[1:]).strip()

    # Trim broken trailing cut-off (ends mid-word)
    # Find last complete sentence boundary
    if text and not re.search(r"[.!?।]$", text):
        last_complete = re.search(r"(.*[.!?।])\s*[^.!?।]*$", text)
        if last_complete:
            text = last_complete.group(1).strip()
        else:
            # No complete sentence — trim last partial word
            text = re.sub(r"\s+\S*$", "", text).strip()

    # Return None if too short or still low quality
    if len(text) < 80:
        return None

    # Final quality check
    if is_junk_chunk(text):
        return None

    return text