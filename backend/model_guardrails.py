"""
Model Grounding Guardrail — Phase 3 of the Ayurveda AI architecture upgrade.

Provides:
  - enforce_dravyaguna_policy(answer_text, resolution): Strip/rephrase herb property
    sentences (Rasa/Virya/Vipaka) when allow_dravyaguna_properties is False.
  - sanitize_model_answer(answer_text, resolution): Guard against concept errors,
    fix typos, trim dangling fragments, ensure complete sentence endings.

Read-only: does NOT modify niimh_nighantu.db or ChromaDB.
"""

from __future__ import annotations

import re
from typing import Any, List, Optional

# ---------------------------------------------------------------------------
# Dravyaguna Property Guardrail
# ---------------------------------------------------------------------------

# Patterns that indicate herb property assignment (Rasa/Virya/Vipaka)
_DRAVYAGUNA_PATTERNS = [
    r"\bRasa\b.*?(?:Tikta|Madhura|Katu|Kashaya|Amla|Lavana)",
    r"\bVirya\b.*?(?:Ushna|Sheeta)",
    r"\bVipaka\b.*?(?:Madhura|Katu|Amla)",
    r"\b(?:Tikta|Madhura|Katu|Kashaya)\s+(?:rasa|taste)",
    r"\b(?:Ushna|Sheeta)\s+(?:virya|potency)",
    r"\b(?:Madhura|Katu)\s+(?:vipaka)",
    r"\bDravyaguna\b.*?(?:properties|potency|quality)",
]

_DRAVYAGUNA_RE = re.compile("|".join(_DRAVYAGUNA_PATTERNS), re.IGNORECASE)


def enforce_dravyaguna_policy(answer_text: str, resolution: Any) -> str:
    """Strip or rephrase herb property sentences when allow_dravyaguna_properties is False.

    Args:
        answer_text: The AyuParam generated answer.
        resolution: EntityResolution with allow_dravyaguna_properties flag.

    Returns:
        Cleaned answer text with dravyaguna properties removed/rephrased.
    """
    if not answer_text:
        return answer_text

    allow = getattr(resolution, "allow_dravyaguna_properties", True)
    if allow:
        return answer_text

    # Split into sentences
    sentences = re.split(r"(?<=[.!?।])\s+", answer_text.strip())

    cleaned = []
    for s in sentences:
        if _DRAVYAGUNA_RE.search(s):
            # Skip sentences that assign herb properties to non-herb concepts
            continue
        cleaned.append(s)

    result = " ".join(cleaned).strip()

    # If all sentences were stripped, return a clean fallback
    if not result:
        concepts = getattr(resolution, "matched_concepts", [])
        if concepts:
            return f"This is a conceptual Ayurvedic topic ({', '.join(concepts)}), not a single herb formulation."
        return "This is a conceptual Ayurvedic topic, not a single herb formulation."

    return result


# ---------------------------------------------------------------------------
# Concept & Negative-Trap Sanitizer
# ---------------------------------------------------------------------------

# Known concept errors and their corrections
_CONCEPT_CORRECTIONS = [
    # Prameha: not oral thrush/candidiasis/salivation
    (r"Prameha.*?(?:oral thrush|candidiasis|excessive salivation|mouth)",
     "Prameha is a urinary/metabolic disorder (prabhuta-avila mutrata) with 20 types"),
    # Panchakarma: not five herbs
    (r"Panchakarma.*?(?:five herbs|group of five|herbal group)",
     "Panchakarma is bio-purification (Shodhana) therapy with five procedures"),
    # Prakriti: not acquired from food
    (r"Prakriti.*?(?:acquired|from eating|food item|acquired from)",
     "Prakriti is innate constitution determined at birth"),
    # Sandhivata vs Amavata: not identical Ama pathology
    (r"Sandhivata.*?(?:identical|same as|similar to).*?(?:Amavata|Ama)",
     "Sandhivata is primarily Vata/Dhatukshaya in joints without systemic Ama as primary trigger"),
]

_CONCEPT_CORRECTIONS_COMPILED = [
    (re.compile(p, re.IGNORECASE), r) for p, r in _CONCEPT_CORRECTIONS
]

# Typo fixes
_TYPO_FIXES = [
    (r"\bCharaka Samhitam\b", "Charaka Samhita"),
    (r"\bSusruta\b", "Sushruta"),
    (r"\bSu6ruta\b", "Sushruta"),
]

_TYPO_FIXES_COMPILED = [(re.compile(p, re.IGNORECASE), r) for p, r in _TYPO_FIXES]


def sanitize_model_answer(answer_text: str, resolution: Any) -> str:
    """Guard against concept errors, fix typos, trim dangling fragments.

    Args:
        answer_text: The AyuParam generated answer.
        resolution: EntityResolution with matched_concepts and negative_traps.

    Returns:
        Sanitized answer text.
    """
    if not answer_text:
        return answer_text

    text = answer_text

    # 1. Apply concept corrections
    for pattern, replacement in _CONCEPT_CORRECTIONS_COMPILED:
        text = pattern.sub(replacement, text)

    # 2. Fix typos
    for pattern, replacement in _TYPO_FIXES_COMPILED:
        text = pattern.sub(replacement, text)

    # 3. Remove incomplete/dangling shloka fragments at the end
    #    e.g., "...||१|| ||" or "...॥" left open
    text = re.sub(r"(\|\||॥)\s*$", "", text).strip()
    text = re.sub(r"\|\|\s*\d+\s*\|\|\s*$", "", text).strip()

    # 4. Ensure answer ends on a complete sentence
    if text and not re.search(r"[.!?।]$", text):
        last_complete = re.search(r"(.*[.!?।])\s*[^.!?।]*$", text)
        if last_complete:
            text = last_complete.group(1).strip()
        else:
            text = re.sub(r"\s+\S*$", "", text).strip()

    # 5. Collapse whitespace
    text = re.sub(r"\s+", " ", text).strip()

    return text