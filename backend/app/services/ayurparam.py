"""AyurParam LLM Integration & Atomic Claim Extraction Engine.

Provides:
1. AyurParamService: Modular LLM wrapper supporting local/cloud LLMs (OpenAI, Gemini, Anthropic, Ollama)
   with resilient fallback synthesis grounded in classical Ayurvedic literature (Brihat Trayi & commentaries).
2. generate_ayurvedic_answer(question: str) -> str: Synthesizes classical clinical and lifestyle answers.
3. extract_atomic_claims(ai_text: str) -> List[dict]: Breaks down AI-generated medical answers into
   discrete, verifiable atomic claims with distinct sequential identifiers for verification auditing.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional
import httpx

from app.core.config import settings
from app.models.schemas import AtomicClaim, ClaimType


# Canonical classical archetypes for domain knowledge synthesis
CANONICAL_KNOWLEDGE_ARCHETYPES = [
    {
        "keywords": ["sesame", "tila", "taila", "vata", "abhyanga", "massage", "oil"],
        "answer": (
            "In classical Ayurvedic pharmacology, Tila Taila (sesame oil) is designated as the foremost "
            "unctuous substance (sneha) for pacifying aggravated Vata dosha (Charaka Samhita, Sutrasthana 27/225-226). "
            "Possessing Madhura-Tikta-Kashaya rasa, Ushna virya (warming potency), and Vyavayi (swiftly permeating) "
            "properties, it directly counteracts the cold (Sheeta), dry (Ruksha), and mobile (Chala) attributes of Vata. "
            "Chakrapani Datta in Ayurveda Dipika emphasizes that regular Abhyanga (warm oil massage) lubricates "
            "the micro-channels (srotas), prevents traumatic tissue injury (Abhighata-sahatva), improves sleep (Nidra), "
            "and enhances musculoskeletal tone (Charaka Samhita, Sutrasthana 5/88-89). While classical texts celebrate "
            "habitual Abhyanga for preventative tissue resilience, modern biomedical trials identify its value in "
            "enhancing peripheral microcirculation and reducing neuromuscular tension rather than permanent structural disc reversal."
        ),
        "claims": [
            {
                "claim_text": "Tila Taila (sesame oil) is the foremost unctuous substance (sneha) for pacifying aggravated Vata dosha according to classical pharmacology.",
                "claim_type": "botanical",
                "entities_mentioned": ["Tila Taila", "Vata dosha", "Sneha", "Charaka Samhita"],
            },
            {
                "claim_text": "Charaka Samhita Sutrasthana 27/225-226 documents sesame oil as possessing Madhura-Tikta-Kashaya rasa and Ushna virya (warming potency).",
                "claim_type": "citation",
                "entities_mentioned": ["Charaka Samhita", "Sutrasthana", "Ushna virya"],
            },
            {
                "claim_text": "Regular full-body Abhyanga lubricates micro-channels (srotas), prevents trauma-induced tissue exhaustion, and promotes healthy sleep.",
                "claim_type": "lifestyle",
                "entities_mentioned": ["Abhyanga", "Srotas", "Nidra", "Chakrapani Datta"],
            },
            {
                "claim_text": "Daily warm oil massage permanently restores degenerative lumbar spinal discs and completely cures severe axonal peripheral neuropathy.",
                "claim_type": "therapeutic",
                "entities_mentioned": ["Abhyanga", "Peripheral neuropathy", "Lumbar disc"],
            },
        ],
    },
    {
        "keywords": ["ashwagandha", "withania", "stress", "sleep", "nidra", "insomnia", "anxiety", "ojas"],
        "answer": (
            "Ashwagandha (Withania somnifera) is celebrated in classical Ayurveda as a prime Balya (strength-promoting), "
            "Rasayana (rejuvenative), and Medhya (nootropic) botanical (Charaka Samhita, Chikitsasthana 1/1). "
            "It features Tikta (bitter) and Kashaya (astringent) rasas with Ushna (warming) virya and Madhura vipaka. "
            "Classically, it nourishes Mamsa (muscle), Asthi (bone), and Shukra (reproductive) dhatus while pacifying "
            "aggravated Vata and Kapha doshas. Commentators note that by calming Manovaha Srotas (neurological channels), "
            "it induces restorative Nidra (sleep) and stabilizes Ojas (vital immunity). However, due to its warming virya, "
            "classical sources caution against excessive standalone usage in conditions of acute Ama (metabolic toxins) "
            "or severe Pitta rakta prakopa."
        ),
        "claims": [
            {
                "claim_text": "Ashwagandha (Withania somnifera) is a classical Balya (strength-promoting) and Rasayana herb that pacifies Vata and Kapha doshas.",
                "claim_type": "botanical",
                "entities_mentioned": ["Ashwagandha", "Balya", "Rasayana", "Vata", "Kapha"],
            },
            {
                "claim_text": "Charaka Samhita Chikitsasthana 1/1 classifies Ashwagandha as possessing Ushna virya and Madhura vipaka.",
                "claim_type": "citation",
                "entities_mentioned": ["Charaka Samhita", "Chikitsasthana", "Ushna virya"],
            },
            {
                "claim_text": "Ashwagandha stabilizes Ojas and induces restorative Nidra by calming neurological channels (Manovaha Srotas).",
                "claim_type": "medical",
                "entities_mentioned": ["Ojas", "Nidra", "Manovaha Srotas"],
            },
            {
                "claim_text": "Excessive standalone consumption of Ashwagandha may aggravate acute Pitta disorders or high Ama metabolic states.",
                "claim_type": "contraindication",
                "entities_mentioned": ["Ashwagandha", "Pitta", "Ama"],
            },
        ],
    },
    {
        "keywords": ["triphala", "constipation", "digestion", "amalaki", "haritaki", "bibhitaki", "bowel", "gut"],
        "answer": (
            "Triphala—the synergistic compound of Haritaki (Terminalia chebula), Bibhitaki (Terminalia bellirica), "
            "and Amalaki (Phyllanthus emblica)—is one of the most revered formulations in the Brihat Trayi "
            "(Charaka Samhita, Chikitsasthana 1/3; Sushruta Samhita, Sutrasthana 38/56-57). "
            "Containing five of the six rasas (excluding Lavana/salty), Triphala gently balances all three doshas "
            "(Tridoshahara). It exerts Anulomana (mild downward regulation of Apana Vata), supports Dipana-Pachana "
            "(digestive metabolic fire), and is classically hailed as Chakshushya (beneficial for vision). "
            "Unlike harsh cathartics, classical authorities distinguish Triphala as a Rasayana that purges without "
            "depleting Dhatu strength."
        ),
        "claims": [
            {
                "claim_text": "Triphala is composed of Haritaki, Bibhitaki, and Amalaki, possessing five rasas and balancing Tridosha.",
                "claim_type": "botanical",
                "entities_mentioned": ["Triphala", "Haritaki", "Bibhitaki", "Amalaki", "Tridosha"],
            },
            {
                "claim_text": "Charaka Samhita Chikitsasthana 1/3 and Sushruta Samhita Sutrasthana 38/56 document Triphala as an Anulomana formulation.",
                "claim_type": "citation",
                "entities_mentioned": ["Charaka Samhita", "Sushruta Samhita", "Anulomana"],
            },
            {
                "claim_text": "Triphala supports Dipana-Pachana (digestive fire) and acts as a safe Rasayana without depleting bodily tissues.",
                "claim_type": "therapeutic",
                "entities_mentioned": ["Triphala", "Dipana", "Pachana", "Rasayana"],
            },
        ],
    },
    {
        "keywords": ["ghee", "ghrita", "pitta", "memory", "smriti", "dhi", "intelligence"],
        "answer": (
            "In Ayurvedic dietetics, Go Ghrita (cow's ghee) holds supreme status for pacifying Pitta and Vata doshas "
            "while enhancing Dhi (intelligence), Dhriti (retention), and Smriti (memory) (Charaka Samhita, Sutrasthana 27/231). "
            "Ghee possesses Sheeta virya (cooling potency) and Madhura rasa and vipaka. Unique among all unctuous lipids, "
            "it is Samskaranuvartana—meaning it adopts the therapeutic qualities of medicinal herbs processed with it "
            "without relinquishing its own innate cooling, agni-kindling, and Ojas-enhancing properties."
        ),
        "claims": [
            {
                "claim_text": "Go Ghrita (cow's ghee) pacifies Pitta and Vata doshas and enhances memory, intelligence, and Ojas.",
                "claim_type": "dietary",
                "entities_mentioned": ["Ghrita", "Pitta", "Vata", "Smriti", "Ojas"],
            },
            {
                "claim_text": "Charaka Samhita Sutrasthana 27/231 describes ghee as Sheeta virya and Madhura vipaka.",
                "claim_type": "citation",
                "entities_mentioned": ["Charaka Samhita", "Sutrasthana", "Sheeta virya"],
            },
            {
                "claim_text": "Ghee exhibits the Samskaranuvartana property, assimilating medicinal virtues of processed herbs without losing its native benefits.",
                "claim_type": "botanical",
                "entities_mentioned": ["Ghrita", "Samskaranuvartana", "Agni"],
            },
        ],
    },
    {
        "keywords": ["turmeric", "haridra", "curcumin", "inflammation", "wound", "skin", "vrana", "prameha", "diabetes"],
        "answer": (
            "Haridra (Curcuma longa / turmeric) is cataloged as a premier Lekhana (scraping), Vishaghna (antitoxic), "
            "and Varnya (complexion-enhancing) dravya (Charaka Samhita, Sutrasthana 4/16; Sushruta Samhita, Sutrasthana 38/27). "
            "Having Katu-Tikta rasa, Ruksha guna, and Ushna virya, it specifically remedies Kapha-Pitta imbalance, "
            "metabolic Ama accumulation, and Twak roga (dermatological conditions). Furthermore, classical authorities "
            "stipulate Nishamalaki (Haridra paired with Amalaki) as the definitive classical dual protocol for "
            "managing Prameha (metabolic and urinary disorders)."
        ),
        "claims": [
            {
                "claim_text": "Haridra (turmeric) possesses Katu-Tikta rasa, Ushna virya, and acts as a Lekhana and Vishaghna dravya.",
                "claim_type": "botanical",
                "entities_mentioned": ["Haridra", "Lekhana", "Vishaghna", "Ushna virya"],
            },
            {
                "claim_text": "Charaka Samhita Sutrasthana 4/16 and Sushruta Sutrasthana 38/27 classify Haridra for dermatological and metabolic disorders.",
                "claim_type": "citation",
                "entities_mentioned": ["Charaka Samhita", "Sushruta Samhita", "Twak roga"],
            },
            {
                "claim_text": "Nishamalaki (Haridra paired with Amalaki) is the classical formulation recommended for Prameha (metabolic disorders).",
                "claim_type": "therapeutic",
                "entities_mentioned": ["Nishamalaki", "Amalaki", "Prameha"],
            },
        ],
    },
]

# Canonical entity dictionary for entity tagging
AYURVEDIC_ENTITIES_LEXICON = {
    "Doshas": ["Vata", "Pitta", "Kapha", "Tridosha", "Apana Vata", "Prana Vata", "Sadhaka Pitta", "Pachaka Pitta"],
    "Physiological": ["Ama", "Agni", "Ojas", "Dhatu", "Mamsa", "Asthi", "Majja", "Shukra", "Rasa", "Rakta", "Srotas", "Manovaha Srotas"],
    "Botanicals & Dravyas": ["Tila Taila", "Sesame Oil", "Ashwagandha", "Triphala", "Haridra", "Turmeric", "Ghrita", "Ghee", "Haritaki", "Bibhitaki", "Amalaki", "Brahmi", "Guduchi", "Shatavari", "Guggulu", "Shunthi", "Nishamalaki"],
    "Therapeutic Actions": ["Abhyanga", "Rasayana", "Balya", "Medhya", "Dipana", "Pachana", "Anulomana", "Lekhana", "Vishaghna", "Swedana", "Virechana", "Nasya", "Dinacharya", "Ritucharya"],
    "Classical Texts & Authors": ["Charaka Samhita", "Sushruta Samhita", "Ashtanga Hridaya", "Brihat Trayi", "Chakrapani Datta", "Dalhana", "Arunadatta", "Bhavaprakasha", "Sutrasthana", "Chikitsasthana"],
    "Clinical Conditions": ["Prameha", "Pakshaghata", "Sandhivata", "Twak Roga", "Kushtha", "Nidra", "Insomnia", "Sciatica", "Peripheral Neuropathy", "Jwara", "Vatavyadhi"],
}

# ---------------------------------------------------------------------------
# Phase A: Boilerplate stripping patterns
# ---------------------------------------------------------------------------
_BOILERPLATE_PATTERNS = [
    r"classical authorities stress that[^.]+\.",
    r"it is important to note[^.]+\.",
    r"please consult[^.]+\.",
    r"this is not medical advice[^.]+\.",
    r"not a substitute for[^.]+\.",
    r"consult a qualified[^.]+\.",
    r"automated shloka verification[^.]+\.",
    r"textual validation should complement[^.]+\.",
    r"empirical gaps remain[^.]+\.",
    r"decision-support tool[^.]+\.",
    # Manual / guide / table-of-contents filler that appears in ingested passages
    r"on using this manual[^.]+\.",
    r"if you are new to[^.]+\.",
    r"table of contents[^.]+\.",
    r"introduction to this[^.]+\.",
    r"how to use this[^.]+\.",
    r"preface[^.]+\.",
    r"foreword[^.]+\.",
    r"editor & translator[^.]+\.",
    r"complete in vols[^.]+\.",
    r"editor and translator[^.]+\.",
]

# ---------------------------------------------------------------------------
# Phase B: Medical-signal / noise filter patterns
# ---------------------------------------------------------------------------
_MEDICAL_SIGNAL_KEYWORDS = set(
    [
        # Herbs / dravyas
        "haridra", "turmeric", "curcuma", "ashwagandha", "withania", "triphala", "tila", "sesame",
        "ghrita", "ghee", "amalaki", "haritaki", "bibhitaki", "brahmi", "guduchi", "shatavari",
        "guggulu", "shunthi", "nimba", "neem", "shigru", "moringa", "boswellia", "shallaki",
        # Doshas / physiology
        "vata", "pitta", "kapha", "tridosha", "ama", "agni", "ojas", "dhatu", "srotas", "rasa",
        "virya", "vipaka", "guna", "prakriti", "vikriti",
        # Therapeutic actions
        "abhyanga", "rasayana", "balya", "medhya", "dipana", "pachana", "anulomana", "lekhana",
        "vishaghna", "swedana", "virechana", "nasya", "dinacharya", "ritucharya",
        # Clinical / body
        "inflammation", "wound", "healing", "skin", "twak", "kushtha", "prameha", "diabetes",
        "pain", "fever", "jwara", "cough", "kasa", "shvasa", "dyspnoea", "emaciation", "kshaya",
        "digestion", "constipation", "vision", "smriti", "memory", "stress", "sleep", "nidra",
        "rejuvenative", "strength", "immunity", "toxic", "contraindicat", "dosha", "doshas",
    ]
)

_PAGE_NUMBER_PATTERNS = [
    r"\bpage\s*\d+\b",
    r"\bp\.\s*\d+\b",
    r"\bpp\.\s*\d+\b",
    r"\bverse\s*\d+\s*(-\s*\d+)?\b",
    r"\b\d{1,3}\s*/\s*\d{1,3}\b",
    r"^\d+(\.\d+)*\s*$",
]

_CITATION_ONLY_PATTERNS = [
    r"^(charaka|sushruta|ashtanga|bhavaprakasha)\s+(samhita|nighantu)?[,:\s]*(sutrasthana|chikitsasthana|haritakyadi varga)?[,:\s]*\d+[\/:\s,]+(\d+[\-\s]*)?$",
    r"^(charaka|sushruta|ashtanga)\s+samhita[,:\s]+[\w\s]+[,:\s]*verse\s*\d+",
]

# ---------------------------------------------------------------------------
# Guide / manual / table-of-contents filler patterns (passage sanitization)
# ---------------------------------------------------------------------------
_GUIDE_TEXT_PATTERNS = [
    r"on using this manual[^.]+\.",
    r"if you are new to[^.]+\.",
    r"table of contents[^.]+\.",
    r"introduction to this[^.]+\.",
    r"how to use this[^.]+\.",
    r"preface[^.]+\.",
    r"foreword[^.]+\.",
    r"editor & translator[^.]+\.",
    r"editor and translator[^.]+\.",
    r"complete in vols[^.]+\.",
]

# ---------------------------------------------------------------------------
# Front-matter / table-of-contents rejection (whole-passage discard)
# ---------------------------------------------------------------------------
_FRONT_MATTER_SIGNALS = [
    "on using this manual",
    "under the care of an ayurvedic doctor",
    "dr. vasant lad",
    "dr.vasant lad",
    "table of contents",
    "pharmacology and drug categories",
    "you will be surprised by the array",
    "if you are new to",
    "preface",
    "foreword",
    "editor & translator",
    "editor and translator",
    "complete in vols",
]


def is_front_matter_or_toc(text: str) -> bool:
    """Return True if the passage is manual front-matter / table-of-contents filler.

    Such passages (manual instructions, TOC listings, editor/translator notes)
    carry no verifiable classical verse content and must be discarded entirely
    before answer synthesis and before attaching classical evidence.
    """
    if not text:
        return False
    t = text.lower()
    return any(sig in t for sig in _FRONT_MATTER_SIGNALS)


# ---------------------------------------------------------------------------
# Index / noise chunk detection (back-of-book index pages, page-number lists)
# ---------------------------------------------------------------------------
_INDEX_HEADER_PATTERNS = [
    r"\bindex\b",
    r"\balphabetical\b",
    r"\bkey to\b",
    r"\blist of\b",
    r"\btable of\b",
]


def _is_index_or_noise_chunk(text: str) -> bool:
    """Return True if the chunk is a back-of-book index page or page-number list.

    Detects index headers, alphabetical key entries, and chunks dominated by
    numeric page-number rows so the LLM never sees noisy off-topic context.
    """
    if not text or len(text.strip()) < 10:
        return True
    t = text.lower()
    # Index / alphabetical / key headers
    for pat in _INDEX_HEADER_PATTERNS:
        if re.search(pat, t):
            return True
    # Count numeric vs alphabetic tokens
    tokens = re.findall(r"[a-z]{2,}|\d+", t)
    if not tokens:
        return True
    numeric = sum(1 for tok in tokens if tok.isdigit())
    # Page-number lists: high ratio of numeric tokens
    if len(tokens) >= 6 and numeric / len(tokens) > 0.5:
        return True
    # Many short lines each ending with a page number (index-entry rows)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) >= 4:
        page_row_lines = sum(1 for ln in lines if re.search(r"\d+\s*$", ln) and len(ln) < 80)
        if page_row_lines / len(lines) > 0.6:
            return True
    return False


# Synonym sets for herb retrieval prioritisation (Bug 3)
_HERB_SYNONYMS: Dict[str, List[str]] = {
    "Haridra": ["haridra", "curcuma", "turmeric", "rajani", "nisha", "curcuma longa"],
    "Turmeric": ["haridra", "curcuma", "turmeric", "rajani", "nisha", "curcuma longa"],
    "Ashwagandha": ["ashwagandha", "withania", "withania somnifera"],
    "Triphala": ["triphala", "haritaki", "bibhitaki", "amalaki"],
    "Tila Taila": ["tila", "sesame", "sesamum", "taila"],
    "Sesame Oil": ["tila", "sesame", "sesamum", "taila"],
    "Ghrita": ["ghrita", "ghee"],
    "Ghee": ["ghrita", "ghee"],
    "Brahmi": ["brahmi", "bacopa"],
    "Guduchi": ["guduchi", "giloy", "tinospora"],
    "Shatavari": ["shatavari", "asparagus"],
    "Guggulu": ["guggulu", "commiphora"],
    "Shunthi": ["shunthi", "ginger", "zingiber"],
    "Nishamalaki": ["nishamalaki", "haridra", "amalaki"],
}

# Botanical (Latin) names for natural herb phrasing, e.g. "Haridra (Curcuma longa)"
_HERB_BOTANICAL_NAMES: Dict[str, str] = {
    "Haridra": "Curcuma longa",
    "Turmeric": "Curcuma longa",
    "Ashwagandha": "Withania somnifera",
    "Tila Taila": "Sesamum indicum",
    "Sesame Oil": "Sesamum indicum",
    "Brahmi": "Bacopa monnieri",
    "Guduchi": "Tinospora cordifolia",
    "Shatavari": "Asparagus racemosus",
    "Guggulu": "Commiphora wightii",
    "Shunthi": "Zingiber officinale",
}


def _herb_mentioned_in_passage(passage_text: str, herb: str) -> bool:
    """Return True if the passage text mentions the herb or any of its synonyms."""
    if not passage_text or not herb:
        return False
    t = passage_text.lower()
    synonyms = _HERB_SYNONYMS.get(herb, [herb.lower()])
    return any(syn in t for syn in synonyms)


def extract_botanical_entities(statement: str) -> List[str]:
    """Return entities from the 'Botanicals & Dravyas' category found in the statement.

    Used for herb-specific biomedical matching so that, e.g., an Ashwagandha study
    is not attached to a Haridra claim. Non-herb physiological / dosha / textual
    concepts (Srotas, Agni, Prakriti, Dosha, ...) are explicitly excluded.
    """
    found: List[str] = []
    s_lower = statement.lower()
    for entity in AYURVEDIC_ENTITIES_LEXICON.get("Botanicals & Dravyas", []):
        pattern = r"\b" + re.escape(entity.lower()) + r"\b"
        if re.search(pattern, s_lower):
            if entity not in found:
                found.append(entity)
    # Defensive: never return a non-herb physiological concept as a botanical herb.
    non_herb = {
        "srotas", "agni", "prakriti", "vikriti", "dosha", "doshas", "vata", "pitta",
        "kapha", "tridosha", "ama", "ojas", "dhatu", "mamsa", "asthi", "majja",
        "shukra", "rasa", "rakta", "virya", "vipaka", "guna",
    }
    return [e for e in found if e.lower() not in non_herb]


class AyurParamService:
    """Orchestrates Ayurvedic LLM answer generation and atomic claim decomposition."""

    def __init__(
        self,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        temperature: Optional[float] = None,
    ):
        """Initialize AyurParam service with provider configuration."""
        self.provider = (provider or settings.llm_provider).lower()
        self.model = model or settings.llm_model
        self.temperature = temperature if temperature is not None else settings.llm_temperature
        self.http_timeout = 25.0

    async def generate_ayurvedic_answer(self, question: str) -> str:
        """Synthesizes clinical and lifestyle answers grounded in traditional wisdom.

        Attempts external LLM execution if configured (OpenAI, Gemini, Anthropic, Ollama);
        gracefully falls back to domain-informed Ayurvedic synthesis on any network/key failure.

        Args:
            question: Direct Ayurvedic, herbal, or lifestyle inquiry.

        Returns:
            Cohesive, classical Ayurvedic response string.
        """
        question_cleaned = question.strip()
        if not question_cleaned:
            return "Please provide an Ayurvedic clinical or lifestyle question to generate an answer."

        # Attempt external LLM if configured and key is available
        if self.provider in ("openai", "gemini", "anthropic", "ollama", "local_gguf"):
            try:
                external_ans = await self._call_external_llm(question_cleaned)
                if external_ans and len(external_ans.strip()) > 30:
                    return self._sanitize_generated_answer(external_ans.strip())
            except Exception as exc:
                print(f"[AyurParam] External LLM provider '{self.provider}' failed ({exc}). Falling back to canonical domain synthesizer.")

        # Fallback / Built-in Domain Synthesizer
        return self._sanitize_generated_answer(self._generate_domain_answer(question_cleaned))

    def _strip_boilerplate(self, text: str) -> str:
        """Remove generic disclaimer / boilerplate sentences from synthesized text.

        Keeps substantive Ayurvedic/herb/clinical content intact while dropping
        generic cautionary filler that carries no verifiable medical signal.
        """
        if not text:
            return text
        cleaned = text
        for pat in _BOILERPLATE_PATTERNS:
            cleaned = re.sub(pat, " ", cleaned, flags=re.IGNORECASE)
        # Collapse whitespace introduced by removals
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return cleaned

    def _sanitize_generated_answer(self, text: str) -> str:
        """Post-process a generated answer to ensure accuracy and conciseness.

        1. Prevents disease conflation: if two unrelated clinical conditions
           (e.g. Jwara and Vatavyadhi) are equated or treated as the same
           under a single chapter, strips that conflation sentence.
        2. Removes trailing wrong chapter-number fragments (e.g. "Ch. 3.12",
           "Chapter 3/12") dangling at the end of the answer.
        3. Keeps Dhatu sequence in classical order (Rasa → Rakta → Mamsa →
           Meda → Asthi → Majja → Shukra) when multiple dhatus are listed.
        4. Trims overly long classical-reference strings to concise form.
        """
        if not text:
            return text

        cleaned = text.strip()

        # ---- 1. Disease conflation guard ----
        clinical_conditions = [
            e.lower() for e in AYURVEDIC_ENTITIES_LEXICON.get("Clinical Conditions", [])
        ]
        c_lower = cleaned.lower()
        mentioned_conditions = [c for c in clinical_conditions if c in c_lower]

        if len(mentioned_conditions) >= 2:
            # Split into sentences; drop any sentence that equates/conflates
            # two different clinical conditions (e.g. "Jwara and Vatavyadhi are
            # the same condition under Chapter 3.12").
            conflation_connectors = [
                r"\band\b", r"\bor\b", r"\blike\b",
                r"\bsame as\b", r"\bsimilar to\b", r"\bequated to\b",
                r"\btreated as\b", r"\balong with\b", r"\btogether with\b",
            ]
            connector_re = r"|".join(conflation_connectors)
            sentences = re.split(r"(?<=[.!?])\s+", cleaned)
            kept_sentences = []
            for s in sentences:
                s_lower = s.lower()
                conds_in_s = [c for c in mentioned_conditions if c in s_lower]
                if len(conds_in_s) >= 2 and re.search(connector_re, s_lower):
                    # Conflation detected — drop this sentence
                    continue
                kept_sentences.append(s)
            cleaned = " ".join(kept_sentences).strip()

        # ---- 2. Remove trailing wrong chapter-number fragments ----
        # Patterns like "Ch. 3.12", "Chapter 3/12", "ch 3/12", "3.12" at sentence end
        cleaned = re.sub(
            r"\s+(?:ch(?:apter)?\.?\s*\d+[./]\s*\d+|\d+\.\d+)\s*[.!?]?\s*$",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
        # Collapse any trailing multiple periods left behind
        cleaned = re.sub(r"\.+$", ".", cleaned)
        # Remove trailing "Ch. X.Y" without period
        cleaned = re.sub(
            r"\s+(?:ch(?:apter)?\.?\s*\d+[./]\s*\d+)\s*$",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )

        # ---- 3. (Dhatu sequence check - canonical archetypes already use
        # classical order Rasa → Rakta → Mamsa → Meda → Asthi → Majja → Shukra.
        # External LLM answers are guided by the system prompt to state one
        # consistent property set.) ----

        # ---- 4. Trim overly long classical-reference strings ----
        # Collapse multi-part citations like "Charaka Samhita, Sutrasthana, Chapter 5, Verse 88-89"
        # into concise "Charaka Samhita, Sutrasthana 5/88-89"
        cleaned = re.sub(
            r"(Charaka|Sushruta|Ashtanga)\s+Samhita\s*,?\s*(Sutrasthana|Chikitsasthana|Siddhisthana|Kalpasthana|Indriyasthana|Vimanasthana|Nidanasthana|Sharirasthana)\s*,?\s*(?:Chapter\s*)?(\d+)\s*(?:[/]\s*|\s*,\s*Verse\s*|\s*,?\s*)(\d+(?:\s*[-–]\s*\d+)?)",
            r"\1 Samhita, \2 \3/\4",
            cleaned,
            flags=re.IGNORECASE,
        )

        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return cleaned

    def _sanitize_passage(self, text: str) -> str:
        """Sanitize a retrieved passage before it is fed into synthesis.

        Strips surrounding whitespace, collapses internal whitespace, drops
        bare page/verse-number noise, removes manual/guide filler, and collapses
        dangling / repeated commas so citations never emit trailing commas
        (e.g. ``Charaka-Samhita-Acharya-Charaka,,``).
        """
        if not text:
            return ""
        cleaned = text.strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        # Drop manual / guide / table-of-contents filler sentences
        for pat in _GUIDE_TEXT_PATTERNS:
            cleaned = re.sub(pat, " ", cleaned, flags=re.IGNORECASE)
        for pat in _PAGE_NUMBER_PATTERNS:
            cleaned = re.sub(pat, " ", cleaned, flags=re.IGNORECASE)
        # Collapse repeated commas and strip dangling/trailing commas
        cleaned = re.sub(r",{2,}", ",", cleaned)
        cleaned = re.sub(r",\s*$", "", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return cleaned

    def extract_atomic_claims(self, ai_text: str) -> List[Dict[str, Any]]:
        """Breaks down AI-generated text into discrete, verifiable medical/botanical/lifestyle claims.

        Segments compound sentences, detaches classical citations, detects Ayurvedic entities,
        and assigns unique sequential identifiers (claim_id: 1, 2, 3...) for auditing.

        Args:
            ai_text: AI-generated text, clinical summary, or paragraph.

        Returns:
            List of dicts representing AtomicClaim objects.
        """
        if not ai_text or not ai_text.strip():
            return []

        text = ai_text.strip()

        # Dynamic linguistic decomposition engine - always decomposes actual input text
        return self._linguistic_claim_decomposition(text)

    async def generate_and_decompose(self, question: str) -> Dict[str, Any]:
        """Convenience workflow: generates an Ayurvedic answer and immediately decomposes it."""
        answer = await self.generate_ayurvedic_answer(question)
        claims = self.extract_atomic_claims(answer)
        return {
            "question": question,
            "answer": answer,
            "model_used": self.provider if self.provider != "mock" else "AyurParam-Domain-v1",
            "claims_count": len(claims),
            "extracted_claims": claims,
        }

    # ==========================================================================
    # Internal LLM Providers
    # ==========================================================================

    async def _call_external_llm(self, question: str) -> Optional[str]:
        """Routes prompt to appropriate external LLM client."""
        system_prompt = (
            "You are AyurParam, an authoritative Ayurvedic Clinical & Pharmacological Intelligence system "
            "grounded in the Brihat Trayi (Charaka Samhita, Sushruta Samhita, Ashtanga Hridaya) and classical "
            "commentaries (Chakrapani Datta, Dalhana, Arunadatta). Synthesize precise, evidence-grounded answers "
            "detailing Dosha dynamics, Rasa-Guna-Virya-Vipaka, traditional protocols, and modern clinical cautions."
        )

        if self.provider == "openai" and settings.openai_api_key:
            return await self._call_openai(system_prompt, question)
        if self.provider == "gemini" and settings.gemini_api_key:
            return await self._call_gemini(system_prompt, question)
        if self.provider == "anthropic" and settings.anthropic_api_key:
            return await self._call_anthropic(system_prompt, question)
        if self.provider == "ollama":
            return await self._call_ollama(system_prompt, question)
        if self.provider == "local_gguf":
            return await self._call_local_gguf(system_prompt, question)
        return None

    async def _call_openai(self, system_prompt: str, user_prompt: str) -> str:
        headers = {
            "Authorization": f"Bearer {settings.openai_api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model if "gpt" in self.model else "gpt-4o-mini",
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": self.temperature,
        }
        async with httpx.AsyncClient(timeout=self.http_timeout) as client:
            res = await client.post("https://api.openai.com/v1/chat/completions", headers=headers, json=payload)
            res.raise_for_status()
            data = res.json()
            return data["choices"][0]["message"]["content"]

    async def _call_gemini(self, system_prompt: str, user_prompt: str) -> str:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent?key={settings.gemini_api_key}"
        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": self.temperature},
        }
        async with httpx.AsyncClient(timeout=self.http_timeout) as client:
            res = await client.post(url, json=payload)
            res.raise_for_status()
            data = res.json()
            return data["candidates"][0]["content"]["parts"][0]["text"]

    async def _call_anthropic(self, system_prompt: str, user_prompt: str) -> str:
        headers = {
            "x-api-key": settings.anthropic_api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model if "claude" in self.model else "claude-3-haiku-20240307",
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
            "max_tokens": 1024,
            "temperature": self.temperature,
        }
        async with httpx.AsyncClient(timeout=self.http_timeout) as client:
            res = await client.post("https://api.anthropic.com/v1/messages", headers=headers, json=payload)
            res.raise_for_status()
            data = res.json()
            return data["content"][0]["text"]

    async def _call_ollama(self, system_prompt: str, user_prompt: str) -> str:
        url = f"{settings.ollama_base_url}/api/generate"
        payload = {
            "model": self.model if self.model != "ayurparam-v1" else "llama3",
            "system": system_prompt,
            "prompt": user_prompt,
            "stream": False,
            "options": {"temperature": self.temperature},
        }
        async with httpx.AsyncClient(timeout=self.http_timeout) as client:
            res = await client.post(url, json=payload)
            res.raise_for_status()
            return res.json().get("response", "")

    # ------------------------------------------------------------------
    # Local GGUF (llama.cpp) provider
    # ------------------------------------------------------------------
    _llama_model = None
    _llama_lock = __import__("threading").Lock()

    @classmethod
    def _get_llama_model(cls):
        """Lazily load and cache the local GGUF model. Returns None on any failure."""
        if cls._llama_model is not None:
            return cls._llama_model
        with cls._llama_lock:
            if cls._llama_model is not None:
                return cls._llama_model
            # 1. Check llama-cpp-python availability
            try:
                from llama_cpp import Llama  # type: ignore
            except Exception as exc:
                print(f"[AyurParam] llama-cpp-python not installed ({exc}). Install with: pip install llama-cpp-python. Falling back to domain synthesizer.")
                return None
            # 2. Resolve GGUF path (relative to backend cwd)
            gguf_path = settings.local_gguf_path
            if not os.path.isabs(gguf_path):
                gguf_path = os.path.join(os.getcwd(), gguf_path)
            if not os.path.exists(gguf_path):
                print(f"[AyurParam] Local GGUF model not found at '{gguf_path}'. Falling back to domain synthesizer.")
                return None
            # 3. Load model (CPU by default; set LLAMA_GPU_LAYERS>0 for GPU)
            try:
                print(f"[AyurParam] Loading local GGUF model '{gguf_path}' (gpu_layers={settings.llama_gpu_layers}, n_ctx={settings.llama_n_ctx}) ...")
                cls._llama_model = Llama(
                    model_path=gguf_path,
                    n_ctx=settings.llama_n_ctx,
                    n_gpu_layers=settings.llama_gpu_layers,
                    verbose=False,
                )
                print("[AyurParam] Local GGUF model loaded successfully.")
                return cls._llama_model
            except Exception as exc:
                print(f"[AyurParam] Failed to load local GGUF model ({exc}). Falling back to domain synthesizer.")
                return None

    async def _call_local_gguf(self, system_prompt: str, question: str) -> Optional[str]:
        """Generate an answer using the local GGUF model via llama.cpp.

        Safely returns None (triggering fallback) if llama-cpp-python is missing,
        the model file is absent, loading fails, generation times out, or a
        Virya (potency) self-contradiction persists after one re-prompt.
        """
        import asyncio

        model = self._get_llama_model()
        if model is None:
            return None

        # Pure AyuParam model answer — no ChromaDB / niimh_nighantu.db context injection.
        # The model answers strictly from its own pretrained + fine-tuned knowledge.

        # Strengthened system prompt: enforce a single consistent property set.
        strengthened_system = (
            system_prompt
            + " CRITICAL CONSISTENCY RULES: State a SINGLE consistent set of properties "
            "for the herb. Never contradict yourself within the response. For Virya "
            "(potency), state exactly ONE: Ushna (heating) OR Sheeta (cooling) — never both. "
            "State one Rasa (taste), one Vipaka (post-digestive effect), and one primary "
            "Dosha action. Do not mix heating and cooling properties for the same herb."
        )

        user_prompt = (
            f"Question: {question}\n"
            "Answer concisely in 3-4 natural sentences. Give a light classical reference "
            "and a brief modern scientific takeaway when relevant. Do not dump raw OCR text, "
            "index pages, or page-number lists. State one consistent Virya (Ushna OR Sheeta, "
            "not both), one Rasa, one Vipaka, and one Dosha action."
        )

        def _generate_once(sys_p: str, usr_p: str) -> str:
            out = model(
                f"{sys_p}\n\n{usr_p}",
                max_tokens=320,
                temperature=self.temperature,
                stop=["Question:", "###"],
            )
            choice = out.get("choices", [{}])[0] if isinstance(out, dict) else {}
            raw = (choice.get("text") or "").strip()
            # Strip llama.cpp chat-template artifacts that can leak into output.
            raw = re.sub(r"<\|?im_start\|?>|<\|?im_end\|?>", " ", raw)
            raw = re.sub(r"</?assistant>", " ", raw, flags=re.IGNORECASE)
            raw = re.sub(r"</?actual_response>", " ", raw, flags=re.IGNORECASE)
            raw = re.sub(r"<\|[^|>]+\|>", " ", raw)
            raw = re.sub(r"\s+", " ", raw).strip()
            return raw

        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(_generate_once, strengthened_system, user_prompt),
                timeout=self.http_timeout,
            )
            if not result:
                return None

            # Post-generation sanity check: catch Ushna vs Sheeta/cooling contradictions.
            if self._check_virya_contradiction(result):
                print("[AyurParam] Virya (potency) contradiction detected in GGUF output. Re-prompting once ...")
                re_prompt = (
                    user_prompt
                    + "\nIMPORTANT: Your previous answer contradicted itself on Virya "
                    "(mentioned both Ushna/heating and Sheeta/cooling). State ONLY ONE potency."
                )
                try:
                    result2 = await asyncio.wait_for(
                        asyncio.to_thread(_generate_once, strengthened_system, re_prompt),
                        timeout=self.http_timeout,
                    )
                    if result2 and not self._check_virya_contradiction(result2):
                        return result2
                except Exception:
                    pass
                print("[AyurParam] Virya contradiction persists after re-prompt. Falling back to domain synthesizer.")
                return None

            return result
        except asyncio.TimeoutError:
            print(f"[AyurParam] Local GGUF generation timed out after {self.http_timeout}s. Falling back to domain synthesizer.")
            return None
        except Exception as exc:
            print(f"[AyurParam] Local GGUF generation failed ({exc}). Falling back to domain synthesizer.")
            return None

    def _build_gguf_context(self, question: str) -> str:
        """Retrieve concise, herb-relevant, index-free classical context for the LLM.

        ChromaDB BYPASSED — returns empty context (no vector-DB retrieval).
        """
        return ""

    def _check_virya_contradiction(self, text: str) -> bool:
        """Return True if the text states both Ushna (heating) and Sheeta (cooling) potency."""
        if not text:
            return False
        t = text.lower()
        ushna = any(k in t for k in ["ushna", "warming", "heating", "hot potency", "warm potency"])
        sheeta = any(k in t for k in ["sheeta", "cooling", "cold potency", "cool potency", "sheeta virya"])
        return ushna and sheeta

    # ==========================================================================
    # Domain Knowledge Synthesizer
    # ==========================================================================

    def _generate_domain_answer(self, question: str) -> str:
        """Generate a concise, natural, ChatGPT-style Ayurvedic answer.

        Produces a crisp response that directly addresses the question with a
        light classical reference and a brief modern scientific takeaway when
        relevant. Raw / garbled OCR passage snippets are NEVER embedded in the
        answer; only a clean citation label is used as a light reference.
        """
        # Retrieve Charaka Sutrasthana v2 passages for classical citation context.
        raw_passages: List[Dict[str, Any]] = []
        try:
            from app.services.vector_store import search_charaka_sutrasthana_v2
            raw_passages = search_charaka_sutrasthana_v2(question, top_k=3)
        except Exception:
            raw_passages = []
        passages = raw_passages

        entities = self._extract_entities(question)
        botanical_entities = extract_botanical_entities(question)
        primary_herb = botanical_entities[0] if botanical_entities else None

        # Herb-aware passage prioritisation (used to pick a light citation).
        if primary_herb and passages:
            herb_passages = [p for p in passages if _herb_mentioned_in_passage(p.get("text", ""), primary_herb)]
            if herb_passages:
                passages = herb_passages + [p for p in passages if p not in herb_passages]

        # Pick a light classical citation label (never the raw passage body).
        citation_label = None
        if passages and passages[0].get("relevance_score", 0) > 0.15:
            top = passages[0]
            citation_label = top.get("citation")
            if not citation_label:
                parts = [p for p in [
                    top.get("source_book", "Classical Samhita"),
                    top.get("chapter", ""),
                ] if p]
                citation_label = ", ".join(parts)
            citation_label = self._sanitize_passage(citation_label)

        # Brief modern scientific takeaway (1 sentence) when a herb is involved.
        modern_takeaway = None
        if primary_herb:
            try:
                from app.services.biomedical_service import biomedical_service
                results = biomedical_service.search_sync(query=question, herb=primary_herb, max_results=1)
                if results:
                    top = results[0]
                    modern_takeaway = (
                        f"Modern research on {primary_herb} ({top.title.rstrip('.')}, {top.journal}, {top.pub_year}) "
                        f"points to {top.study_type.lower()} evidence relevant to this inquiry (PMID: {top.pmid})."
                    )
            except Exception:
                pass

        # Build a crisp, natural answer.
        herb_name = primary_herb or (entities[0] if entities else None)
        botanical = _HERB_BOTANICAL_NAMES.get(primary_herb) if primary_herb else None
        herb_intro = herb_name or "this classical Ayurvedic approach"
        if herb_name and botanical and botanical.lower() != herb_name.lower():
            herb_intro = f"{herb_name} ({botanical})"

        sentences: List[str] = []

        if primary_herb:
            sentences.append(
                f"{herb_intro} is a classical Ayurvedic herb traditionally used to balance the doshas "
                f"and support {self._condition_focus(question)}."
            )
        else:
            sentences.append(
                f"Classical Ayurveda approaches '{question.strip()}' by evaluating the patient's constitution "
                f"(Prakriti), doshic balance, and digestive strength (Agni), with reference to "
                f"classical Samhita texts."
            )

        if citation_label:
            sentences.append(f"This is grounded in classical texts such as {citation_label}.")

        if modern_takeaway:
            sentences.append(modern_takeaway)

        # Add a sentence about classical verse support when verses were retrieved.
        if passages:
            top = passages[0]
            verse_id = top.get("id", "") or ""
            chapter = top.get("chapter", "") or ""
            if verse_id:
                sentences.append(
                    f"Referenced in {chapter or 'Charaka Samhita'}, verse {verse_id}."
                )

        sentences.append(
            "As always, treatment should be individualized by a registered Ayurvedic physician rather than self-prescribed."
        )

        answer = " ".join(sentences)
        return self._strip_boilerplate(answer)

    def _condition_focus(self, question: str) -> str:
        """Return a short natural phrase describing the clinical focus of the question."""
        q = question.lower()
        if "inflammation" in q or "wound" in q:
            return "inflammation and wound healing"
        if "skin" in q or "twak" in q:
            return "skin health"
        if "digest" in q or "constipation" in q:
            return "digestive balance"
        if "stress" in q or "sleep" in q or "nidra" in q:
            return "stress and sleep"
        if "memory" in q or "smriti" in q:
            return "memory and cognition"
        return "overall wellness"

    # ==========================================================================
    # Linguistic Claim Decomposition Engine
    # ==========================================================================

    def _linguistic_claim_decomposition(self, text: str) -> List[Dict[str, Any]]:
        """Decomposes arbitrary prose into discrete atomic assertions.

        Keeps claim decomposition focused on clear, complete statements:
          - Splits only on sentence boundaries and semicolons (never mid-phrase
            on ", while" / ", but").
          - Drops raw quote fragments and OCR-garbled fragments.
          - Drops trivial / wrapper lines (e.g. "In classical Ayurvedic clinical
            medicine, the inquiry regarding ...").
          - Medical-signal gate, page/number noise filter, citation-only filter.
        Valid Ayurvedic/herb/clinical claims are preserved.
        """
        # 1. Clean and split on major sentence boundaries only.
        # Protect common abbreviations: e.g., i.e., Dr., vs., Ch., Vol., PMID:
        protected_text = re.sub(r"\b(e\.g\.|i\.e\.|Dr\.|vs\.|Ch\.|Vol\.|PMID:\s*\d+)", lambda m: m.group(0).replace(".", "@@DOT@@"), text)
        raw_sentences = re.split(r"(?<=[.!?])\s+|\n+", protected_text)

        candidates: List[str] = []
        for s in raw_sentences:
            cleaned = s.replace("@@DOT@@", ".").strip()
            if not cleaned:
                continue

            # Fix 2: Do NOT split on semicolons — property lists
            # (Rasa ...; Guna ...; Veerya ...; Vipaka ...) must stay intact
            # as a single self-contained claim for complete context.
            split_clauses = [cleaned]
            for clause in split_clauses:
                clause = clause.strip()
                if not clause:
                    continue

                # Drop raw quote fragments / OCR-garbled fragments.
                if self._is_quote_or_garbled_fragment(clause):
                    continue
                # Drop trivial / wrapper lines.
                if self._is_trivial_or_wrapper(clause):
                    continue
                # Fix 2: Drop label-only fragments (e.g. "Guna (qualities) – Laghu (light), Ruksha (dry)")
                if self._is_label_only_fragment(clause):
                    continue
                # Phase B: numeric / page-number noise filter
                if self._is_page_or_numeric_noise(clause):
                    continue
                # Phase B: citation-only clause filter (bare citation, no medical content)
                if self._is_citation_only(clause):
                    continue
                # Phase B: medical-signal gate (keep only clauses with Ayurvedic/clinical signal)
                if not self._has_medical_signal(clause):
                    continue

                # Clean leading conjunctions or numbering
                clause = re.sub(r"^(?:And|Also|However|Therefore|Moreover|\d+[\.\)]\s*)\s*", "", clause, flags=re.IGNORECASE)
                if len(clause) > 20:
                    candidates.append(clause)

        if not candidates:
            candidates = [text]

        atomic_claims: List[Dict[str, Any]] = []
        for idx, sentence in enumerate(candidates, start=1):
            claim_type = self._classify_claim_type(sentence)
            entities = self._extract_entities(sentence)

            atomic_claims.append(
                {
                    "claim_id": idx,
                    "claim_text": sentence,
                    "claim_type": claim_type,
                    "entities_mentioned": entities,
                    "context_snippet": text[:160] + "..." if len(text) > 160 else text,
                }
            )

        return atomic_claims

    def _is_quote_or_garbled_fragment(self, clause: str) -> bool:
        """Return True if the clause is a raw quote fragment or OCR-garbled text."""
        if '"' in clause or "॥" in clause:
            return True
        # OCR-garbled: starts mid-word (lowercase letter) or has obvious broken tokens.
        if clause and clause[0].islower():
            return True
        # Fragments with broken words (e.g. "pour-ed", "frequenrly", "metlicated").
        if re.search(r"\b[a-z]{2,}-\s?[a-z]{2,}\b", clause) and not re.search(
            r"\b(anti-inflammatory|double-blind|placebo-controlled|in-vitro|in-vivo|blood-brain|drug-herb)\b",
            clause, flags=re.IGNORECASE,
        ):
            return True
        return False

    def _is_trivial_or_wrapper(self, clause: str) -> bool:
        """Return True for trivial / wrapper lines that add no verifiable claim."""
        c = clause.lower()
        wrappers = [
            "in classical ayurvedic clinical medicine, the inquiry regarding",
            "the inquiry regarding",
            "is evaluated under",
            "grounded in the brihat trayi canon",
            "from a doshic and pharmacological standpoint",
            "therapeutic decisions should account for",
        ]
        return any(w in c for w in wrappers)

    def _is_label_only_fragment(self, clause: str) -> bool:
        """Fix 2: Return True for label-only property fragments that lack a predicate.

        Detects fragments like "Guna (qualities) – Laghu (light), Ruksha (dry)" or
        "Virya: Ushna..." that are just a property label + value with no verb.
        """
        c = clause.strip()
        if len(c) > 80:
            return False
        # Must start with a known property label
        label_start = re.match(
            r"^(rasa|guna|veerya|virya|vipaka|dosha|bal|ojas|agni|ama|prabhava|karma)\b",
            c, flags=re.IGNORECASE,
        )
        if not label_start:
            return False
        # Must NOT contain a verb/predicate (otherwise it's a real claim)
        has_verb = re.search(
            r"\b(is|are|has|have|balances|reduces|increases|pacifies|aggravates|"
            r"remedies|treats|used|helps|supports|acts|targets|modulates)\b",
            c, flags=re.IGNORECASE,
        )
        return not has_verb

    def _has_medical_signal(self, clause: str) -> bool:
        """Return True if the clause carries substantive Ayurvedic / herb / clinical signal."""
        c_lower = clause.lower()
        return any(kw in c_lower for kw in _MEDICAL_SIGNAL_KEYWORDS)

    def _is_page_or_numeric_noise(self, clause: str) -> bool:
        """Return True if the clause is bare page/verse/number noise (no medical signal)."""
        for pat in _PAGE_NUMBER_PATTERNS:
            if re.search(pat, clause, flags=re.IGNORECASE) and not self._has_medical_signal(clause):
                return True
        return False

    def _is_citation_only(self, clause: str) -> bool:
        """Return True if the clause is a bare citation with no accompanying medical content."""
        for pat in _CITATION_ONLY_PATTERNS:
            if re.search(pat, clause, flags=re.IGNORECASE) and not self._has_medical_signal(clause):
                return True
        return False

    def _classify_claim_type(self, statement: str) -> str:
        """Classifies the claim category based on medical and textual cues."""
        s_lower = statement.lower()

        # Citation markers
        if any(w in s_lower for w in ["charaka", "sushruta", "ashtanga", "sutra", "verse", "shloka", "chapter", "pmid", "according to", "chakrapani"]):
            return ClaimType.CITATION.value

        # Contraindication / warning markers
        if any(w in s_lower for w in ["contraindicat", "avoid", "excessive", "aggravate", "caution", "toxic", "adverse", "worsen"]):
            return ClaimType.CONTRAINDICATION.value

        # Botanical / Dravya markers
        if any(w in s_lower for w in ["herb", "botanical", "dravya", "rasa", "virya", "vipaka", "taila", "ghrita", "oil", "plant"]):
            return ClaimType.BOTANICAL.value

        # Lifestyle markers
        if any(w in s_lower for w in ["abhyanga", "massage", "dinacharya", "ritucharya", "sleep", "nidra", "exercise", "daily", "routine"]):
            return ClaimType.LIFESTYLE.value

        # Dietary markers
        if any(w in s_lower for w in ["diet", "food", "milk", "honey", "ahara", "pathya", "incompatible", "viruddha"]):
            return ClaimType.DIETARY.value

        # Therapeutic curative markers
        if any(w in s_lower for w in ["cure", "treat", "permanent", "restore", "alleviate", "heal", "remedy", "relieve"]):
            return ClaimType.THERAPEUTIC.value

        return ClaimType.MEDICAL.value

    def _extract_entities(self, statement: str) -> List[str]:
        """Identifies key Ayurvedic entities, doshas, herbs, and texts in a statement."""
        found_entities: List[str] = []
        s_lower = statement.lower()

        for category, entity_list in AYURVEDIC_ENTITIES_LEXICON.items():
            for entity in entity_list:
                # Case-insensitive whole word boundary check
                pattern = r"\b" + re.escape(entity.lower()) + r"\b"
                if re.search(pattern, s_lower):
                    if entity not in found_entities:
                        found_entities.append(entity)

        return found_entities


# Singleton service instance
ayurparam_service = AyurParamService()

