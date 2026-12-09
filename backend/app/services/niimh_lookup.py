"""
NIIMH E-Nighantu SQLite lookup for classical evidence retrieval.

Queries backend/data/niimh_nighantu.db (niimh_entries) using herb/disease
synonyms (Sanskrit / Devanagari / IAST / English) and returns structured
passages in the same format as ChromaDB classical passages so they can be
blended seamlessly into the verification pipeline.

Does NOT modify ChromaDB or existing schemas. Read-only SQLite access.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# DB path
# ---------------------------------------------------------------------------
_BACKEND_DIR = Path(__file__).resolve().parents[2]
DB_PATH = _BACKEND_DIR / "data" / "niimh_nighantu.db"

# ---------------------------------------------------------------------------
# Herb synonyms: canonical key -> list of match tokens (Devanagari / IAST / English)
# ---------------------------------------------------------------------------
_HERB_SYNONYMS: Dict[str, List[str]] = {
    "Haridra": ["haridra", "हरिद्रा", "curcuma", "turmeric", "rajani", "रजनी", "nisha", "निशा", "kancani", "काञ्चनी", "curcuma longa"],
    "Turmeric": ["haridra", "हरिद्रा", "curcuma", "turmeric", "rajani", "रजनी", "nisha", "निशा", "kancani", "काञ्चनी"],
    "Guduchi": ["guduchi", "गुडूची", "tinospora", "giloy", "amrita", "अमृता", "ambrita", "chinnaruha", "छिन्नरुहा", "madhuparni", "मधुपर्णी"],
    "Haritaki": ["haritaki", "हरीतकी", "terminalia", "chebula", "abhaya", "अभया", "pathya", "पथ्या"],
    "Bibhitaki": ["bibhitaki", "बिभीतकी", "terminalia bellerica"],
    "Amalaki": ["amalaki", "आमलकी", "amla", "emblica", "dhatri", "धात्री"],
    "Nimba": ["nimba", "निम्ब", "neem", "azadirachta", "paribhadraka", "परिभद्रक"],
    "Karpura": ["karpura", "कर्पूर", "camphor"],
    "Brahmi": ["brahmi", "ब्राह्मी", "bacopa"],
    "Shatavari": ["shatavari", "शतावरी", "asparagus"],
    "Guggulu": ["guggulu", "गुग्गुलु", "commiphora"],
    "Shunthi": ["shunthi", "शुण्ठी", "ginger", "zingiber", "vishwabheshaja", "विष्वभेषज"],
    "Triphala": ["triphala", "त्रिफला"],
    "Bhringaraja": ["bhringaraja", "भृंगराज", "eclipta"],
    "Kumari": ["kumari", "कुमारी", "aloe", "ghritakumari", "घृतकुमारी"],
    "Vasa": ["vasa", "वसा", "adhatoda"],
    "Punarnava": ["punarnava", "पुनर्नवा", "boerhavia"],
    "Shigru": ["shigru", "शिग्रु", "moringa", "sigru"],
    "Kadira": ["kadira", "कदिर", "acacia", "khadira", "खदिर"],
    "Vidanga": ["vidanga", "विडङ्ग", "embelia"],
    "Musta": ["musta", "मुस्ता", "cyperus", "mustaka", "मुस्तक"],
    "Parpata": ["parpata", "पर्पट"],
    "Chandana": ["chandana", "चन्दन", "sandalwood"],
    "Agaru": ["agaru", "अगरु", "aquilaria", "garu"],
    "Jambu": ["jambu", "जम्बु", "syzygium"],
    "Lodhra": ["lodhra", "लोध्र", "symplocos"],
    "Kutaja": ["kutaja", "कुटज", "holarrhena"],
    "Arjuna": ["arjuna", "अर्जुन", "terminalia arjuna"],
    "Ashoka": ["ashoka", "अशोक", "saraca"],
    "Saffron": ["kumkuma", "कुङ्कुम", "saffron", "kesara", "केसर"],
    "Taila": ["taila", "तैल", "sesame", "sesamum", "tila", "तिल", "tila taila", "तिलतैल", "oil", "taila varga", "तैलवर्ग", "sarsapa", "सर्षप"],
    "Ghrita": ["ghrita", "घृत", "ghee", "ghrita varga", "घृतवर्ग"],
    "Dadhi": ["dadhi", "दधि", "yogurt", "curd", "dadhi varga"],
    "Ksira": ["ksira", "क्षीर", "milk", "ksira varga"],
    "Madhuka": ["madhuka", "मधुक", "madhuka varga"],
    "Ikshu": ["iksu", "इक्षु", "sugarcane", "iksu varga"],
    "Dhanya": ["dhanya", "धान्य", "grain", "dhanya varga"],
    "Shaka": ["shaka", "शाक", "vegetable", "shaka varga"],
    "Mamsa": ["mamsa", "मांस", "meat", "mamsa varga"],
    "Krtaanna": ["krtaanna", "कृतान्न", "cooked food", "krtaanna varga"],
}

# Unrelated drug tokens to penalize (must not match when a specific herb is asked)
_UNRELATED_DRUG_TOKENS = {
    "devadaru", "देवदारु", "ashuddha lauha", "अशुद्ध लौह", "guda", "गुड",
    "plaksha", "प्लक्ष", "devadhuupa", "देवधूप", "devadupa",
}

# ---------------------------------------------------------------------------
# Disease / condition synonyms
# ---------------------------------------------------------------------------
_DISEASE_SYNONYMS: Dict[str, List[str]] = {
    "Jwara": ["jwara", "ज्वर", "fever", "pyrexia"],
    "Twak Roga": ["twak", "त्वक्", "skin", "dermat", "twak roga"],
    "Prameha": ["prameha", "प्रमेह", "diabetes", "prameha"],
    "Kushtha": ["kushtha", "कुष्ठ", "leprosy", "kushtha"],
    "Sandhivata": ["sandhivata", "सन्धिवात", "arthritis", "sandhi", "vata"],
    "Grahani": ["grahani", "ग्रहणी", "diarrhea", "grahani", "atisara"],
    "Shvasa": ["shvasa", "श्वास", "asthma", "shvasa", "dyspnoea"],
    "Kasa": ["kasa", "कास", "cough", "kasa"],
    "Vrana": ["vrana", "व्रण", "wound", "vrana", "healing"],
    "Shotha": ["shotha", "शोथ", "inflammation", "shotha", "edema"],
    "Arsha": ["arsha", "अर्श", "piles", "hemorrhoid", "arsha"],
    "Kamala": ["kamala", "कमल", "jaundice", "kamala"],
    "Amlapitta": ["amlapitta", "अम्लपित्त", "acidity", "amlapitta", "hyperacidity"],
    "Unmada": ["unmada", "उन्माद", "insanity", "unmada"],
    "Apasmara": ["apasmara", "अपस्मार", "epilepsy", "apasmara"],
    "Vatarakta": ["vatarakta", "वातरक्त", "gout", "vatarakta"],
    "Pratisyaya": ["pratisyaya", "प्रतिश्याय", "rhinitis", "pratisyaya"],
    "Hridroga": ["hridroga", "हृद्रोग", "heart disease", "hridroga"],
    "Netraroga": ["netra", "नेत्र", "eye", "netraroga", "vision"],
    # Doshas / properties / actions
    "Vata": ["vata", "वात", "vata dosha"],
    "Pitta": ["pitta", "पित्त", "pitta dosha"],
    "Kapha": ["kapha", "कफ", "kapha dosha"],
    "Bala": ["bala", "बल", "strength", "immunity"],
    "Rasayana": ["rasayana", "रसायन", "rejuvenative"],
    "Dipana": ["dipana", "दीपन", "digestive stimulant"],
    "Pacana": ["pacana", "पाचन", "digestive", "pachana"],
}

# ---------------------------------------------------------------------------
# Core Ayurvedic concept synonyms (dosha, dhatu, srotas, agni, ama, etc.)
# These are NOT herbs or diseases but core conceptual terms that appear
# throughout classical texts. Adding them here lets claims containing these
# terms retrieve relevant passages instead of returning 0.00 score.
# ---------------------------------------------------------------------------
_CONCEPT_SYNONYMS: Dict[str, List[str]] = {
    "Jwara": ["jwara", "ज्वर", "fever", "pyrexia", "jwara vyadhi"],
    "Vatavyadhi": ["vatavyadhi", "वातव्याधि", "vata disorder", "vata disease"],
    "Agni": ["agni", "अग्नि", "digestive fire", "jatharagni", "जठराग्नि"],
    "Ama": ["ama", "अम", "undigested toxin", "toxic residue", "ama dosha", "अम दोष"],
    "Asthi": ["asthi", "अस्थि", "bone", "bony tissue", "asthi dhatu", "अस्थि धातु"],
    "Sandhi": ["sandhi", "सन्धि", "joint", "sandhi dosha"],
    "Sneha": ["sneha", "स्नेह", "unctuous", "oleation", "oil", "sneha therapy"],
    "Sweda": ["sweda", "स्वेद", "sweating", "sudation", "swedana", "स्वेदन"],
    "Basti": ["basti", "बस्ति", "enema", "medicated enema", "basti therapy"],
    "Pathya": ["pathya", "पथ्य", "wholesome", "beneficial diet", "pathya ahara"],
    "Ahara": ["ahara", "आहार", "food", "diet", "dietary", "ahara dravya"],
    "Dinacharya": ["dinacharya", "दिनचर्या", "daily regimen", "daily routine"],
    "Ritucharya": ["ritucharya", "ऋतुचर्या", "seasonal regimen", "seasonal routine"],
    "Dosha": ["dosha", "दोष", "dosha imbalance", "dosha vitiation"],
    "Dhatu": ["dhatu", "धातु", "tissue", "body tissue", "dhatu kshaya"],
    "Mala": ["mala", "मल", "waste", "excretory product", "mala dosha"],
    "Srotas": ["srotas", "स्रोतस्", "channel", "srotas shuddhi", "srotodushti"],
    "Prakriti": ["prakriti", "प्रकृति", "constitution", "prakriti type"],
    "Vikriti": ["vikriti", "विकृति", "imbalance", "vikriti state"],
    "Virya": ["virya", "वीर्य", "potency", "virya heating", "virya cooling"],
    "Vipaka": ["vipaka", "विपाक", "post-digestive effect", "vipaka taste"],
    "Guna": ["guna", "गुण", "quality", "guna property"],
    "Rasa": ["rasa", "रस", "taste", "rasa panchaka"],
    "Kala": ["kala", "काल", "time", "season", "kala factor"],
    "Ojus": ["ojus", "ओजस्", "ojas", "immunity", "vital essence"],
    "Prana": ["prana", "प्राण", "life force", "prana vayu"],
}

# Front-matter / index signals (reuse ayurparam patterns)
_FRONT_MATTER_SIGNALS = [
    "on using this manual", "under the care of an ayurvedic doctor",
    "dr. vasant lad", "table of contents", "pharmacology and drug categories",
    "you will be surprised by the array", "if you are new to",
    "preface", "foreword", "editor & translator", "complete in vols",
]


def _is_front_matter_or_index(text: str) -> bool:
    """Return True if the passage is front-matter / TOC / index noise."""
    if not text or len(text.strip()) < 10:
        return True
    t = text.lower()
    if any(sig in t for sig in _FRONT_MATTER_SIGNALS):
        return True
    # Index-like: high ratio of numeric tokens
    tokens = re.findall(r"[a-z]{2,}|\d+", t)
    if len(tokens) >= 6:
        numeric = sum(1 for tok in tokens if tok.isdigit())
        if numeric / len(tokens) > 0.5:
            return True
    return False


def _extract_query_tokens(query: str) -> List[str]:
    """Extract herb/disease/concept synonym tokens that appear in the query.

    Returns ALL script forms (Devanagari / IAST / English) of any matched
    herb, disease, or core concept so cross-script matching works
    (English query -> Devanagari shloka). Also handles minor typos via
    edit-distance-1 matching against canonical keys and synonyms.
    """
    q_lower = query.lower()
    matched: List[str] = []

    def _add_group_synonyms(key: str, group: Dict[str, List[str]]) -> None:
        synonyms = group.get(key, [])
        for syn in synonyms:
            if syn.lower() not in matched:
                matched.append(syn.lower())

    # Check herbs, diseases, and concepts by exact synonym match
    for group in (_HERB_SYNONYMS, _DISEASE_SYNONYMS, _CONCEPT_SYNONYMS):
        for key, synonyms in group.items():
            if any(syn.lower() in q_lower for syn in synonyms):
                _add_group_synonyms(key, group)

    # Typo-tolerant fallback: for each short word token, check edit-distance-1
    # against canonical keys and synonyms so minor typos don't break retrieval.
    for word in re.findall(r"[a-z]{3,}", q_lower):
        if word in matched:
            continue
        for group in (_HERB_SYNONYMS, _DISEASE_SYNONYMS, _CONCEPT_SYNONYMS):
            for key, synonyms in group.items():
                candidates = [key.lower()] + [s.lower() for s in synonyms]
                if any(_edit_distance_1(word, cand) for cand in candidates):
                    _add_group_synonyms(key, group)
                    break

    # Also add individual word tokens (>3 chars) as final fallback
    for word in re.findall(r"[a-z]{4,}", q_lower):
        if word not in matched:
            matched.append(word)
    return matched


def _is_garbled_ocr(text: str) -> bool:
    """Return True if the text is heavily garbled OCR (high symbol-to-letter ratio).

    Detects gibberish like ';qt-qrgri*r' — chunks with many non-alphanumeric
    symbols relative to actual letters, or long runs of consonants without vowels.
    """
    if not text or len(text.strip()) < 15:
        return False
    # Count letters (Latin + Devanagari) vs symbols/digits
    letters = len(re.findall(r"[a-zA-Z\u0900-\u097f]", text))
    symbols = len(re.findall(r"[^a-zA-Z\s\u0900-\u097f]", text))
    total = letters + symbols
    if total == 0:
        return True
    # Garbled if >30% non-letter symbols
    if symbols / total > 0.30:
        return True
    # Long consonant runs without vowels (Latin gibberish)
    consonant_runs = re.findall(r"[bcdfghjklmnpqrstvwxyz]{5,}", text.lower())
    if consonant_runs:
        return True
    return False


def _edit_distance_1(a: str, b: str) -> bool:
    """Return True if strings a and b differ by at most one edit
    (insert, delete, or substitute). Handles minor typos gracefully."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    # Same length: at most one substitution
    if len(a) == len(b):
        return sum(1 for x, y in zip(a, b) if x != y) <= 1
    # Different length by 1: at most one insertion/deletion
    if len(a) < len(b):
        a, b = b, a
    i = j = 0
    diff = 0
    while i < len(a) and j < len(b):
        if a[i] != b[j]:
            diff += 1
            if diff > 1:
                return False
            i += 1  # skip char in longer string
        else:
            i += 1
            j += 1
    return True


def _matched_herb_keys(query: str) -> List[str]:
    """Return the canonical herb/disease/concept keys whose synonyms appear in the query."""
    q_lower = query.lower()
    keys: List[str] = []
    for group in (_HERB_SYNONYMS, _DISEASE_SYNONYMS, _CONCEPT_SYNONYMS):
        for key, synonyms in group.items():
            if any(syn.lower() in q_lower for syn in synonyms):
                if key not in keys:
                    keys.append(key)
    return keys


def search_niimh_shlokas(query: str, top_k: int = 3) -> List[Dict[str, Any]]:
    """Search NIIMH niimh_entries for shlokas matching the query.

    Returns passages in the same format as ChromaDB classical passages:
        {text, source_book, chapter, citation, commentary, category, relevance_score}
    """
    if not DB_PATH.exists():
        return []

    tokens = _extract_query_tokens(query)
    if not tokens:
        return []
    matched_herb_keys = _matched_herb_keys(query)

    try:
        conn = sqlite3.connect(str(DB_PATH))
        conn.row_factory = sqlite3.Row
    except Exception:
        return []

    scored: List[tuple[float, Dict[str, Any]]] = []
    try:
        rows = conn.execute(
            "SELECT book, chapter, heading, shloka_text, step_index, source_url "
            "FROM niimh_entries"
        ).fetchall()
    except Exception:
        conn.close()
        return []
    conn.close()

    for row in rows:
        shloka = row["shloka_text"] or ""
        heading = row["heading"] or ""
        if _is_front_matter_or_index(shloka) or _is_garbled_ocr(shloka):
            continue
        haystack = (shloka + " " + heading).lower()

        # Separate herb-specific hits from generic disease/property hits
        herb_tokens = set()
        for hk in matched_herb_keys:
            herb_tokens.update(s.lower() for s in _HERB_SYNONYMS.get(hk, []))
        disease_tokens = set()
        for dk in matched_herb_keys:
            disease_tokens.update(s.lower() for s in _DISEASE_SYNONYMS.get(dk, []))
        concept_tokens = set()
        for ck in matched_herb_keys:
            concept_tokens.update(s.lower() for s in _CONCEPT_SYNONYMS.get(ck, []))

        herb_hits = sum(1 for tok in herb_tokens if tok in haystack)
        disease_hits = sum(1 for tok in disease_tokens if tok in haystack)
        concept_hits = sum(1 for tok in concept_tokens if tok in haystack)

        # Require at least some match
        if herb_hits == 0 and disease_hits == 0 and concept_hits == 0:
            # Also check generic query tokens as fallback
            generic_hits = sum(1 for tok in tokens if tok in haystack)
            if generic_hits == 0:
                continue
            disease_hits = generic_hits

        # Fix 3: Separate herb hits in shloka text vs heading only.
        # Herb in the actual verse text is the strongest signal; herb only in
        # the chapter heading (e.g. श्रीपर्णी Ch 135) is weak and must not
        # outrank a verse that actually names the herb (गुडूची, छिन्नरुहा, अमृता).
        shloka_lower = shloka.lower()
        heading_lower = heading.lower()
        shloka_herb_hits = sum(1 for tok in herb_tokens if tok in shloka_lower)
        heading_herb_hits = sum(1 for tok in herb_tokens if tok in heading_lower)

        # Score: herb matches weighted 3x, concept matches 2x, disease matches 1x
        score = (herb_hits * 3.0 + concept_hits * 2.0 + disease_hits * 1.0) / max(
            len(tokens), 1
        )
        # Strong boost: herb synonyms in the actual shloka/verse text
        if shloka_herb_hits > 0:
            score += 1.5
        # Weak boost: herb only in the chapter heading (not in the verse)
        elif heading_herb_hits > 0:
            score += 0.2
        # Penalty: only matching generic symptoms (no herb or concept match)
        if herb_hits == 0 and concept_hits == 0 and disease_hits > 0:
            score -= 0.2
        # Penalty: unrelated drug tokens present (e.g. अशुद्ध लौह, हृल्लास)
        unrelated_hits = sum(1 for tok in _UNRELATED_DRUG_TOKENS if tok in haystack)
        if unrelated_hits > 0:
            score -= 0.5

        score = max(score, 0.0)
        book_name = row["book"] or "Bhavaprakasha Nighantu"
        citation = f"{book_name} — Ch {row['chapter']} ({heading[:40]})"
        passage = {
            "text": shloka,
            "source_book": book_name,
            "chapter": str(row["chapter"]),
            "verse_number": f"step {row['step_index']}",
            "citation": citation,
            "commentary": f"{book_name}, {row['chapter']} — {heading[:60]}",
            "category": "NIIMH Nighantu",
            "relevance_score": min(score, 1.0),
        }
        scored.append((score, passage))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [p for _s, p in scored[:top_k]]


def search_niimh_shlokas_batch(queries: List[str], top_k: int = 3) -> List[List[Dict[str, Any]]]:
    """Batch version: search NIIMH for each query, return list of passage lists."""
    return [search_niimh_shlokas(q, top_k=top_k) for q in queries]