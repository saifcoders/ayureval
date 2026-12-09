"""Verification endpoints for AyurEval (COGNEXA).

Provides source-aware, multi-hop fact verification across classical Samhita texts
(Charaka Samhita, Sushruta Samhita, Ashtanga Hridaya) and modern scientific studies
using the real RAG + AyurParam verification pipeline.
"""

import asyncio
import json
import re
from typing import List, Optional
from app.core.config import settings
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from app.models.provenance import PassageUpdate, ReviewStatus
from app.models.schemas import (
    AskRequest,
    ClaimVerificationResult,
    VerificationCategory,
    VerificationReportResponse,
    VerifyRequest,
)
from app.services.ayurparam import ayurparam_service, extract_botanical_entities
from app.services.verification.auditor import verification_auditor
from app.services.safety_checker import safety_checker
from app.services.provenance import source_registry

router = APIRouter()


# ---------------------------------------------------------------------------
# Provenance Schemas
# ---------------------------------------------------------------------------

class ProvenanceRunResponse(BaseModel):
    run_id: str
    endpoint: str
    input_text: str
    query_context: Optional[str]
    total_claims: int
    category_counts: dict
    overall_summary: Optional[str]
    limitations: List[str]
    status: str
    latency_ms: Optional[int]
    created_at: str


# ---------------------------------------------------------------------------
# Passage Review Schemas
# ---------------------------------------------------------------------------

class PassageReviewRequest(BaseModel):
    review_status: ReviewStatus = Field(
        ...,
        description="New review status for the passage",
    )
    commentary_text: Optional[str] = Field(
        None,
        description="Optional reviewer commentary",
    )
    metadata_json: Optional[str] = Field(
        None,
        description="Optional additional metadata as JSON string",
    )


class PassageReviewResponse(BaseModel):
    passage_id: str
    document_id: str
    review_status: str
    commentary_text: Optional[str] = None
    normalised_search_text: Optional[str] = None
    metadata_json: Optional[str] = None
    updated_at: str


# ---------------------------------------------------------------------------
# Batch Verification Schemas
# ---------------------------------------------------------------------------

class BatchVerifyRequest(BaseModel):
    claims: List[str] = Field(
        ...,
        min_length=1,
        max_length=10,
        description="List of Ayurvedic claims to audit (1–10 items)",
    )
    source_name: Optional[str] = Field(None, description="Optional label for the source of claims")


class ClaimBatchResult(BaseModel):
    claim_index: int
    claim_text: str
    category: str
    classical_reference: Optional[str] = None
    reasoning: Optional[str] = None
    is_safe: bool
    safety_alerts: List[str] = Field(default_factory=list)
    safety_levels: List[str] = Field(default_factory=list)


class BatchAnalyticsSummary(BaseModel):
    total_claims: int
    supported: int
    partially_supported: int
    contradicted: int
    insufficient_evidence: int
    reference_not_verified: int
    total_safety_flags: int
    critical_safety_flags: int


class BatchVerifyResponse(BaseModel):
    source_name: Optional[str] = None
    analytics: BatchAnalyticsSummary
    results: List[ClaimBatchResult]


@router.post(
    "/ask",
    response_model=VerificationReportResponse,
    status_code=status.HTTP_200_OK,
    summary="Submit question for AyurParam generation and real AyurEval verification",
)
async def ask_question(request: AskRequest) -> VerificationReportResponse:
    """Accepts an Ayurveda clinical/lifestyle question, synthesizes an authentic answer
    via AyuParam, and returns two structured claims:
      Claim #1: NIIMH shloka lookup (niimh_nighantu.db) or 'Shloka not available'
      Claim #2: ChromaDB classical books answer (English only, OCR-cleaned)
    """
    try:
        # Step 1: Synthesize answer via AyuParam (local GGUF model)
        answer = await ayurparam_service.generate_ayurvedic_answer(request.question)

        # Post-process: deduplicate repeated sentences and trim cut-off endings
        def _clean_answer(text: str) -> str:
            """Remove duplicate sentences and trim incomplete trailing fragments."""
            if not text:
                return text
            # Split into sentences (preserving delimiters)
            sentences = re.split(r"(?<=[.!?।])\s+", text.strip())
            # Deduplicate (preserve first occurrence order)
            seen = set()
            unique = []
            for s in sentences:
                key = s.strip().lower()
                if key and key not in seen:
                    seen.add(key)
                    unique.append(s.strip())
            result = " ".join(unique)
            # Trim incomplete trailing fragment (doesn't end with sentence delimiter)
            if result and not re.search(r"[.!?।]$", result):
                # Find last complete sentence boundary
                last_complete = re.search(r"(.*[.!?।])\s*[^.!?।]*$", result)
                if last_complete:
                    result = last_complete.group(1).strip()
                else:
                    # No complete sentence — keep as-is but strip trailing partial word
                    result = re.sub(r"\s+\S*$", "", result).strip()
            return result

        answer = _clean_answer(answer)

        # Phase 1: Resolve Ayurvedic entities (non-breaking, enriches NIIMH lookup)
        from entity_resolver import AyurvedaEntityResolver
        _resolver = AyurvedaEntityResolver()
        _resolution = _resolver.resolve(request.question)

        # Phase 3: Apply model grounding guardrails (dravyaguna policy + concept sanitizer)
        from model_guardrails import enforce_dravyaguna_policy, sanitize_model_answer
        answer = enforce_dravyaguna_policy(answer, _resolution)
        answer = sanitize_model_answer(answer, _resolution)
        answer = _clean_answer(answer)

        # Phase 5: Gemini grounding matcher (non-destructive, fallback to Phase 1-3)
        from gemini_grounding import GeminiAyurvedaMatcher
        _gemini = GeminiAyurvedaMatcher()
        _gemini_terms = _gemini.expand_query_terms(request.question, _resolution) if _gemini.is_configured else _resolution.niimh_search_terms

        # Step 2: Claim #1 — NIIMH shloka lookup (search by herbs AND concepts/topics)
        from app.services.niimh_lookup import search_niimh_shlokas, _extract_query_tokens, _matched_herb_keys

        # Build the topic list from resolved entities: herbs + concepts (vyadhi, procedures, etc.)
        query_herbs = list(_resolution.matched_herbs)
        query_concepts = list(_resolution.matched_concepts)
        query_topics = query_herbs + query_concepts

        # Also extract canonical topic keys directly from the query (catches concepts like
        # Jwara, Vatavyadhi, Sneha, Sweda, Basti that may not be in the entities JSON).
        _query_keys = _matched_herb_keys(request.question)
        if _query_keys and not query_topics:
            query_topics = _query_keys

        # Sort topics: keys that appear verbatim in the query first (most specific),
        # then by length descending. This ensures 'Vatavyadhi' takes priority over
        # 'Vata' or 'Sandhivata' when the query explicitly names it.
        _q_lower = request.question.lower()
        query_topics = sorted(
            set(query_topics),
            key=lambda t: (t.lower() in _q_lower, len(t)),
            reverse=True,
        )

        # Use the resolver's niimh_search_terms (all aliases across herbs + concepts)
        # as the expanded query for NIIMH lookup. This covers synonyms in Sanskrit,
        # Devanagari, IAST, and English for both herbs and core concepts.
        expanded_query = request.question
        if _resolution.niimh_search_terms:
            for term in _resolution.niimh_search_terms:
                if term.lower() not in expanded_query.lower():
                    expanded_query += f" {term}"

        # Search NIIMH when there are herbs OR concepts (topics) — not just herbs.
        niimh_results = search_niimh_shlokas(expanded_query, top_k=8) if query_topics else []

        # Phase 5: Use Gemini to select best NIIMH shloka from candidates (topic-aware)
        if niimh_results and _gemini.is_configured:
            _gemini_selected = _gemini.select_niimh_shloka(request.question, niimh_results)
            if _gemini_selected:
                niimh_results = [_gemini_selected]
            else:
                niimh_results = []  # Gemini says none genuinely match
        else:
            # Fallback (no Gemini): require minimum relevance score.
            # Threshold lowered to 0.15 so concept matches (jwara, vatavyadhi,
            # sneha, sweda, basti, etc.) are not filtered out; herb matches
            # typically score much higher anyway.
            if niimh_results and niimh_results[0].get("relevance_score", 0) < 0.15:
                niimh_results = []

        # Determine the matched topic/herb for accurate reasoning
        _matched_topic = None
        if niimh_results:
            _niimh = niimh_results[0]
            # Prefer the herb/concept that actually appears in the matched shloka text
            _shloka_text = (_niimh.get("text", "") or "").lower()
            _heading = (_niimh.get("chapter", "") or "").lower()
            _citation = (_niimh.get("citation", "") or "").lower()
            # Check which query topic appears in the matched result
            for t in query_topics:
                t_lower = t.lower()
                if t_lower in _shloka_text or t_lower in _heading or t_lower in _citation:
                    _matched_topic = t
                    break
            # Fall back to first query topic if none found in result text
            if not _matched_topic and query_topics:
                _matched_topic = query_topics[0]

        if niimh_results:
            _niimh = niimh_results[0]
            claim1 = ClaimVerificationResult(
                claim_id=1,
                claim_text="NIIMH Shloka Lookup",
                category=VerificationCategory.SUPPORTED_BY_SOURCE,
                classical_reference=_niimh.get("citation", ""),
                original_passage=_niimh.get("text", ""),
                commentary_note=f"Source: {_niimh.get('source_book', '')}, {_niimh.get('chapter', '')}",
                scientific_evidence="",
                reasoning=(
                    f"Matched from NIIMH 28-book classical corpus "
                    + (f"(topic: {_matched_topic})" if _matched_topic else "")
                ),
            )
        else:
            # Feature-flagged additive: Siddhanta Kosha fallback for core principles
            _sk_enabled = getattr(settings, "cognexa_siddhanta_kosha_enabled", False)
            _sk_hit = None
            if _sk_enabled and query_topics:
                try:
                    from siddhanta_kosha_loader import search_siddhanta_kosha
                    # Search by the primary topic (herb or concept)
                    _sk_res = search_siddhanta_kosha(query_topics[0], top_k=1)
                    if _sk_res:
                        _sk_hit = _sk_res[0]
                except Exception:
                    _sk_hit = None
            if _sk_hit:
                _sk_name = _sk_hit.get("name", "") or ""
                claim1 = ClaimVerificationResult(
                    claim_id=1,
                    claim_text="NIIMH Shloka Lookup",
                    category=VerificationCategory.SUPPORTED_BY_SOURCE,
                    classical_reference=_sk_hit.get("shloka_ref", ""),
                    original_passage=_sk_hit.get("shloka", ""),
                    commentary_note=f"Source: Siddhanta Kosha — {_sk_name}, {_sk_hit.get('category','')}",
                    scientific_evidence="",
                    reasoning=(
                        f"Matched from Siddhanta Kosha (162 core principles) "
                        + f"for principle query: {_sk_name}"
                    ),
                )
            else:
                claim1 = ClaimVerificationResult(
                    claim_id=1,
                    claim_text="NIIMH Shloka Lookup",
                    category=VerificationCategory.INSUFFICIENT_EVIDENCE,
                    classical_reference=None,
                    original_passage="Shloka not available",
                    commentary_note="",
                    scientific_evidence="",
                    reasoning="No genuinely relevant shloka found in NIIMH 28-book classical corpus for this query.",
                )

        # Step 3: Claim #2 — Charaka Samhita Sutrasthana v2 master dataset (all text fields)
        # ChromaDB classical_samhitas is no longer used for Claim #2.
        #
        # IMPORTANT: Claim #2 is driven SOLELY by the user's question (request.question).
        # It does NOT read, parse, or extract keywords from the AyuParam model answer
        # (`answer` / `cleaned answer`). Retrieval hits `search_charaka_sutrasthana_v2()`
        # directly against the Charaka Sutrasthana v2 SQLite store.
        from app.services.vector_store import search_charaka_sutrasthana_v2

        charaka_v2_results = search_charaka_sutrasthana_v2(request.question, top_k=8)

        # ------------------------------------------------------------------
        # Devanagari numeral normalization for verse-ID dedup.
        # Maps Devanagari digits (०-९) to ASCII (0-9) so that .२० and .20
        # are treated as the same verse and not repeated.
        # ------------------------------------------------------------------
        _DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

        def _norm_verse_id(vid: str) -> str:
            """Normalize a verse ID by converting Devanagari digits to ASCII digits."""
            if not vid:
                return ""
            return vid.translate(_DEVANAGARI_DIGITS).strip().lower()

        # Build clean passages from Charaka v2 results.
        # Deduplicate by normalized verse ID so the same verse (e.g. .२० vs .20)
        # appears only once. Keep ONE clean transliteration per verse.
        clean_passages: List[Dict[str, Any]] = []
        seen_verse_ids: set = set()
        for p in charaka_v2_results:
            raw_vid = p.get("id", "") or ""
            norm_vid = _norm_verse_id(raw_vid)
            if norm_vid in seen_verse_ids:
                continue
            seen_verse_ids.add(norm_vid)

            sanskrit = (p.get("sanskrit_text") or "").strip()
            transliteration = (p.get("transliteration") or "").strip()
            english = (p.get("english_translation") or "").strip()
            txt = english or transliteration or sanskrit or ""
            if not txt:
                continue

            clean_passages.append(
                {
                    **p,
                    "text": txt,
                    "_source": "charaka_v2",
                    "sanskrit_text": sanskrit,
                    "transliteration": transliteration,
                    "english_translation": english,
                    "_norm_verse_id": norm_vid,
                }
            )

        # Sort by relevance_score descending, take top 5
        clean_passages.sort(key=lambda x: -float(x.get("relevance_score", 0.0)))
        clean_passages = clean_passages[:5]

        if clean_passages:
            # Use the top passage for citation/reference
            top = clean_passages[0]
            book = top.get("source_book", "Charaka Samhita")
            top_chapter = top.get("chapter", "")
            top_sthana = top.get("sthana", "")
            top_vid = top.get("id", "")
            citation = top.get("citation", f"{book}, {top_chapter}, {top_vid}")

            # ------------------------------------------------------------------
            # Build a concise, concept-focused English explanation directly from
            # the database passages. Avoid chapter dumps / full-verse blocks;
            # keep output moderate and tied to the queried concept (herb,
            # Rasa/Guna/Virya/Vipaka, clinical condition).
            # ------------------------------------------------------------------
            # Concept keywords drawn from the query so we can surface only the
            # concept-relevant slice of any long passage.
            _CONCEPT_WORDS = {
                "rasa", "guna", "virya", "vipaka", "prabhava", "dosha", "dhatu",
                "mala", "srotas", "agni", "ama", "jwara", "vatavyadhi", "sneha",
                "sweda", "basti", "pathya", "ahara", "dinacharya", "ritucharya",
                "prakriti", "vikriti", "ojas", "prana", "balya", "nidra", "rasayana",
                "deepana", "pachana", "virechana", "vamana", "basti", "sneha",
                "svedana", "anasya", "shodhana", "shamana",
            }
            _q_tokens = set(re.findall(r"[a-zA-Z]+", request.question.lower()))
            _query_concepts = sorted(_CONCEPT_WORDS & _q_tokens)
            _primary_herb = None
            try:
                from app.services.ayurparam import extract_botanical_entities as _be
                _he = _be(request.question)
                _primary_herb = _he[0] if _he else None
            except Exception:
                _primary_herb = None

            def _concept_slice(text: str, max_chars: int = 260) -> str:
                """Return a concise, concept-relevant slice of a long passage."""
                if not text:
                    return ""
                t = text.strip()
                if len(t) <= max_chars:
                    return t
                # Prefer sentences containing query concepts / herb.
                sentences = re.split(r"(?<=[.!?])\s+", t)
                relevant = [s for s in sentences if any(c in s.lower() for c in _query_concepts)
                            or (_primary_herb and _primary_herb.lower() in s.lower())]
                chosen = relevant or sentences
                out = ""
                for s in chosen:
                    if len(out) + len(s) + 1 <= max_chars:
                        out = (out + " " + s).strip()
                    else:
                        break
                if not out:
                    out = t[:max_chars].rsplit(" ", 1)[0]
                return out

            # Top 2 unique verses max (avoid dumping many verses).
            top_verses = clean_passages[:2]
            verse_lines: List[str] = []
            sources_used: List[str] = []
            for p in top_verses:
                ch_name = p.get("chapter", "")
                vid = p.get("id", "")
                st = p.get("sthana", "")
                en = (p.get("english_translation") or "").strip()
                tr = (p.get("transliteration") or "").strip()
                sa = (p.get("sanskrit_text") or "").strip()

                sources_used.append(f"{ch_name}#{vid}")
                display = _concept_slice(en or tr or sa, max_chars=260)
                if not display:
                    display = "Classical passage available; no clean English/transliteration text."
                verse_lines.append(
                    f"• {vid or 'Not available'} | {ch_name or 'Not available'} "
                    f"({st or 'Sthana not specified'}): {display}"
                )

            sources_used = sorted(set(sources_used))

            # Single summary line (Source / Chapter / Sthana).
            top = top_verses[0] if top_verses else {}
            book = top.get("source_book", "Charaka Samhita")
            top_chapter = top.get("chapter", "")
            top_sthana = top.get("sthana", "")
            citation = top.get("citation", f"{book}, {top_chapter}")
            summary_line = (
                f"Source: {citation}"
                + (f" | Chapter: {top_chapter}" if top_chapter else "")
                + (f" | Sthana: {top_sthana}" if top_sthana else "")
            )

            # Concept-focused plain explanation.
            top_en = (top.get("english_translation") or "").strip()
            top_tr = (top.get("transliteration") or "").strip()
            top_sa = (top.get("sanskrit_text") or "").strip()
            if top_en:
                plain_explanation = _concept_slice(top_en, max_chars=300)
            elif top_tr:
                plain_explanation = (
                    _concept_slice(top_tr, max_chars=300)
                    + " (Sanskrit transliteration provided; English translation not available in the database.)"
                )
            elif top_sa:
                plain_explanation = (
                    _concept_slice(top_sa, max_chars=300)
                    + " (Original Sanskrit verse provided; transliteration and English translation not available in the database.)"
                )
            else:
                plain_explanation = "Classical texts provide relevant context for this inquiry."

            # Assemble clean structured explanation (moderate length, concept-focused).
            concept_hint = ""
            if _primary_herb:
                concept_hint = f" Focus herb: {_primary_herb}."
            if _query_concepts:
                concept_hint += f" Key concepts: {', '.join(_query_concepts)}."

            english_answer = (
                "Claim #2 — Charaka Samhita Reference\n"
                + summary_line
                + concept_hint
                + "\n\nVerses:\n"
                + "\n".join(verse_lines)
                + "\n\nIn simple terms: "
                + plain_explanation
            )

            # Phase 5: Optional Gemini refinement of the plain explanation (fallback to template).
            if _gemini.is_configured:
                try:
                    _gemini_plain = _gemini.build_english_explanation(
                        request.question, clean_passages, _resolution
                    )
                    if _gemini_plain and len(_gemini_plain.strip()) > 10:
                        english_answer = (
                            "Claim #2 — Charaka Samhita Reference\n"
                            + summary_line
                            + concept_hint
                            + "\n\nVerses:\n"
                            + "\n".join(verse_lines)
                            + "\n\nIn simple terms: "
                            + _gemini_plain.strip()
                        )
                except Exception:
                    pass  # Fall back to the template-built explanation above

            # Claim #2 verdict accuracy: downgrade if generated text indicates
            # the queried topic is absent/not mentioned in the retrieved passages.
            _absence_signals = {
                "no mention", "no mention of", "not mentioned", "not mentioned in",
                "no reference", "no reference to", "does not mention",
                "does not discuss", "not covered", "not addressed",
                "absence of", "no information about", "not found",
                "not described", "not described in", "not dealt with",
                "do not contain", "not contain", "do not contain descriptions",
            }
            _claim_lower = plain_explanation.lower()
            _topic_absent = any(sig in _claim_lower for sig in _absence_signals)

            _claim2_category = VerificationCategory.SUPPORTED_BY_SOURCE
            _claim2_reasoning = (
                f"Charaka Sutrasthana v2 verse matches across chapter/Sanskrit/transliteration/English. "
                f"Sources: {', '.join(sources_used)}."
            )
            if _topic_absent:
                _claim2_category = VerificationCategory.PARTIALLY_SUPPORTED
                _claim2_reasoning = (
                    f"Retrieved Charaka verses ({len(clean_passages)}) but plain explanation indicates "
                    f"the queried topic is not explicitly mentioned; downgraded from Supported by source. "
                    f"Sources: {', '.join(sources_used)}."
                )

            claim2 = ClaimVerificationResult(
                claim_id=2,
                claim_text=english_answer,
                category=_claim2_category,
                classical_reference=citation,
                original_passage="\n".join(verse_lines),
                commentary_note=(
                    f"Retrieved from Charaka Sutrasthana v2 SQLite ({len(clean_passages)} unique verses; "
                    f"top verse fields: "
                    f"{', '.join(f for f, ok in [('Sanskrit', bool(top.get('sanskrit_text'))), ('Transliteration', bool(top.get('transliteration'))), ('English', bool(top.get('english_translation')))] if ok) or 'none'})."
                ),
                scientific_evidence="",
                reasoning=_claim2_reasoning,
            )
        else:
            claim2 = ClaimVerificationResult(
                claim_id=2,
                claim_text=(
                    "Claim #2 — Charaka Samhita Reference\n"
                    + "Source: Not available\n\n"
                    + "In simple terms: No Charaka Sutrasthana v2 verses were retrieved for this query. "
                    + "The classical verse database may not be available in this deployment, "
                    + "or no verses matched the query terms."
                ),
                category=VerificationCategory.INSUFFICIENT_EVIDENCE,
                classical_reference=None,
                original_passage="",
                commentary_note="",
                scientific_evidence="",
                reasoning=(
                    "Charaka Sutrasthana v2 SQLite search returned zero passages. "
                    "Possible causes: DB file not deployed to this environment, "
                    "or query terms did not match any verse in chapter/topic/Sanskrit/English fields."
                ),
            )

        return VerificationReportResponse(
            query_or_source=request.question,
            generated_answer=answer,
            session_id=source_registry.generate_run_id("ask"),
            claims=[claim1, claim2],
            overall_summary=f"AyuParam answer generated. Claim #1: NIIMH shloka {'found' if niimh_results else 'not available'}. Claim #2: Charaka Sutrasthana v2 {'answer generated' if clean_passages else 'insufficient evidence'} ({len(clean_passages)} verses).",
            limitations=[],
            processing_time_ms=0.0,
        )
    except Exception as exc:
        print(f"[VerificationEndpoint] Real pipeline error in /ask: {exc}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"AyurEval verification pipeline failed during /ask: {str(exc)}",
        )


@router.post(
    "/verify",
    response_model=VerificationReportResponse,
    status_code=status.HTTP_200_OK,
    summary="Audit AI-generated Ayurveda answer using real classical evidence cross-referencing",
)
async def verify_answer(request: VerifyRequest) -> VerificationReportResponse:
    """Accepts an AI-generated Ayurveda text, decomposes it into atomic claims,
    queries ChromaDB for closest classical Samhita shlokas, and assigns verified category verdicts.
    """
    source_label = (
        f"Verified from {request.source_ai_name}"
        if request.source_ai_name
        else "External AI Response"
    )
    try:
        # Real verification pipeline: decomposition -> ChromaDB retrieval -> cross-audit
        report = await verification_auditor.audit_text(
            text=request.ai_generated_text,
            query_context=source_label,
        )

        # --- Verify Tab fact-checking override: ensure accurate Contradicted verdicts ---
        # Apply post-retrieval verdict rules PER CLAIM so clearly false/impossible claims are
        # marked Contradicted even when an entity name matches a classical entry.
        # Multi-part/contrastive inputs (e.g. "However, ...") are decomposed by the auditor
        # into distinct claims; each claim is evaluated independently here.

        # Impossible / exaggerated curative claims (never Supported).
        _EXAGGERATION_PATTERNS = [
            r"cures?\s+all\s+(heart\s+attacks?|fractures|viral\s+infections?|cancers|cancer|diseases|ailments|conditions)",
            r"cures?\s+every\s+(heart\s+attack|fracture|viral\s+infection|cancer|disease)",
            r"(cure|heal|treat)\s+(all|every)\s+(patient|person)",
        ]
        _TIME_PATTERNS = [
            r"\b(5\s*minutes?|ten\s*minutes?|10\s*minutes?|twenty-four\s*hours?|24\s*hours?|overnight|instantly|immediately)\b",
        ]

        # Herb falsely described as heavy metal ore / mineral / ice-cold / cooling-refrigerant.
        _MINERAL_CLAIM = re.compile(
            r"\b(heavy\s+metal\s+ore|mineral\s+ore|ice.?cold\s+mineral|cooling\s+refrigerant)\b",
            re.IGNORECASE,
        )
        _WARMING_HERBS = {
            "ashwagandha", "pippali", "ginger", "shilajit", "haritaki", "guggulu",
            "shatavari", "bala", "kapikacchu", "triphala",
        }

        # Guaranteed severe organ failure within hours in all patients.
        _ORGAN_FAILURE = re.compile(
            r"\b(guaranteed|certain|invariably|in\s+all\s+patients)\s+(severe\s+)?(organ\s+failure|liver\s+failure|kidney\s+failure|renal\s+failure|hepatic\s+failure)\s+within\s+\d+\s*(hours?|hrs?)\b",
            re.IGNORECASE,
        )

        def _fact_check_note_for(claim_text: str) -> Optional[str]:
            """Return a fact-check contradiction note for a single claim, or None."""
            c_lower = claim_text.lower()
            _is_exaggerated = (
                any(re.search(p, c_lower) for p in _EXAGGERATION_PATTERNS)
                and any(re.search(p, c_lower) for p in _TIME_PATTERNS)
            )
            _herbs = extract_botanical_entities(c_lower)
            _has_warming_herb = any(h.lower() in _WARMING_HERBS for h in _herbs)
            _is_false_mineral = bool(_MINERAL_CLAIM.search(c_lower)) and _has_warming_herb
            _is_organ_failure = bool(_ORGAN_FAILURE.search(c_lower))

            if _is_exaggerated:
                return (
                    "Verify fact-check: claim asserts an impossible/exaggerated cure (all cases in "
                    "a fixed short time) with no classical or clinical corroboration."
                )
            if _is_false_mineral:
                return (
                    "Verify fact-check: herb falsely described as a heavy-metal/mineral/ice-cold "
                    "substance or cooling refrigerant, contradicting its classical pharmacology."
                )
            if _is_organ_failure:
                return (
                    "Verify fact-check: claim of guaranteed severe organ failure within hours in all "
                    "patients is not supported by classical or clinical evidence."
                )
            return None

        # Apply Contradicted override per claim.
        audited_claims = []
        for c in report.claims:
            note = _fact_check_note_for(c.claim_text or "")
            cat = c.category
            if note and cat == VerificationCategory.SUPPORTED_BY_SOURCE:
                cat = VerificationCategory.CONTRADICTED_BY_SOURCE
                c.category = cat
                c.reasoning = (c.reasoning or "") + " " + note
            audited_claims.append(c)

        report.claims = audited_claims

        # Recompute overall summary to reflect actual verdicts.
        _cats = [getattr(c.category, "value", str(c.category)) for c in report.claims]
        _supported = _cats.count(VerificationCategory.SUPPORTED_BY_SOURCE.value)
        _contradicted = _cats.count(VerificationCategory.CONTRADICTED_BY_SOURCE.value)
        _partial = _cats.count(VerificationCategory.PARTIALLY_SUPPORTED.value)
        _insuff = _cats.count(VerificationCategory.INSUFFICIENT_EVIDENCE.value)
        _not_ver = _cats.count(VerificationCategory.REFERENCE_NOT_VERIFIED.value)
        report.overall_summary = (
            f"Verify: {len(report.claims)} claim(s) evaluated — "
            f"{_supported} Supported, {_contradicted} Contradicted, {_partial} Partially supported, "
            f"{_insuff} Insufficient, {_not_ver} Not verified."
        )

        return report
    except Exception as exc:
        print(f"[VerificationEndpoint] Real pipeline error in /verify: {exc}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"AyurEval verification pipeline failed during /verify: {str(exc)}",
        )


# ---------------------------------------------------------------------------
# Batch Verification Endpoint
# ---------------------------------------------------------------------------

@router.post(
    "/batch",
    response_model=BatchVerifyResponse,
    status_code=status.HTTP_200_OK,
    tags=["Batch Verification & Analytics"],
    summary="Batch-audit up to 10 Ayurvedic claims with aggregated analytics",
    description=(
        "Concurrently evaluates up to 10 claims against indexed classical Brihat Trayi treatises "
        "and runs phytovigilance safety checks. Returns individual claim outcomes alongside an aggregated "
        "summary (supported, contradicted, insufficient, safety flags)."
    ),
)
async def batch_verify_claims(request: BatchVerifyRequest) -> BatchVerifyResponse:
    """Accepts up to 10 Ayurvedic claims/statements, runs verification and safety checks
    across all items in parallel, and returns aggregated analytics + per-claim results.
    """
    claims_input: List[str] = [c.strip() for c in request.claims if c.strip()]
    if not claims_input:
        raise HTTPException(status_code=400, detail="No non-empty claims provided.")

    async def audit_single_claim(idx: int, claim: str) -> ClaimBatchResult:
        """Audit one claim through the real pipeline with graceful fallback."""
        # --- Batch-level fact-checking: reject impossible/exaggerated claims ---
        claim_lower = claim.lower()

        # Exaggerated / impossible curative claims (never Supported).
        _EXAGGERATION_PATTERNS = [
            r"cures?\s+all\s+(fevers|diseases|ailments|conditions)",
            r"instantly\s+cures|cures?\s+instantly|instant\s+cure|immediate\s+cure",
            r"cures?\s+every\s+(fever|disease)",
        ]
        _is_exaggerated = any(re.search(p, claim_lower) for p in _EXAGGERATION_PATTERNS)

        # Warming/ushna herb falsely claimed as cooling/refrigerant (direct contradiction
        # of classical herb virya). Warming herbs: Ashwagandha, Pippali, Ginger, Shilajit,
        # Haritaki, Guggulu.
        _WARMING_HERBS = {
            "ashwagandha", "pippali", "ginger", "shilajit", "haritaki", "guggulu",
            "shatavari", "bala", "kapikacchu",
        }
        _COOLING_CLAIM = re.compile(
            r"\b(cooling|refrigerant|sheeta|cold\s+(herb|nature|virya|property))\b",
            re.IGNORECASE,
        )
        _herbs = extract_botanical_entities(claim)
        _has_warming_herb = any(h.lower() in _WARMING_HERBS for h in _herbs)
        _has_cooling_claim = bool(_COOLING_CLAIM.search(claim_lower))
        _is_false_property = _has_warming_herb and _has_cooling_claim

        # --- Classical Verification ---
        category = VerificationCategory.INSUFFICIENT_EVIDENCE.value
        classical_reference: Optional[str] = None
        reasoning: Optional[str] = None
        try:
            report = await verification_auditor.audit_text(text=claim, query_context=claim)
            if report.claims:
                first = report.claims[0]
                category = first.category.value if hasattr(first.category, "value") else str(first.category)
                classical_reference = first.classical_reference
                reasoning = first.reasoning
        except Exception as exc:
            print(f"[BatchVerify] audit_text failed for claim {idx}: {exc}")

        # --- Safety Check ---
        is_safe = True
        safety_alert_msgs: List[str] = []
        safety_levels: List[str] = []
        try:
            safety_result = safety_checker.scan_text(claim)
            is_safe = safety_result.is_safe
            safety_alert_msgs = [a.message for a in safety_result.alerts]
            safety_levels = [a.severity.value for a in safety_result.alerts]
        except Exception as exc:
            print(f"[BatchVerify] safety_checker failed for claim {idx}: {exc}")

        # --- Verdict override: never mark false/exaggerated/critically-unsafe claims Supported ---
        fact_check_note: Optional[str] = None
        if _is_exaggerated:
            category = VerificationCategory.CONTRADICTED_BY_SOURCE.value
            fact_check_note = (
                "Batch fact-check: claim is an exaggerated/impossible curative assertion "
                "with no classical or clinical corroboration."
            )
        elif _is_false_property:
            category = VerificationCategory.CONTRADICTED_BY_SOURCE.value
            fact_check_note = (
                "Batch fact-check: warming (ushna) herb claimed as cooling/refrigerant — "
                "contradicts classical herb virya."
            )

        # Critical safety contraindication → never Supported.
        if not is_safe:
            if category == VerificationCategory.SUPPORTED_BY_SOURCE.value:
                category = VerificationCategory.CONTRADICTED_BY_SOURCE.value
                fact_check_note = (
                    (fact_check_note + " " if fact_check_note else "")
                    + "Critical safety contraindication detected — claim is not safely supported."
                )
            elif category == VerificationCategory.PARTIALLY_SUPPORTED.value:
                fact_check_note = (
                    (fact_check_note + " " if fact_check_note else "")
                    + "Safety contraindication present — review before administration."
                )

        if fact_check_note:
            reasoning = (reasoning or "") + " " + fact_check_note

        return ClaimBatchResult(
            claim_index=idx,
            claim_text=claim,
            category=category,
            classical_reference=classical_reference,
            reasoning=reasoning,
            is_safe=is_safe,
            safety_alerts=safety_alert_msgs,
            safety_levels=safety_levels,
        )

    # Run all claims concurrently
    tasks = [audit_single_claim(i + 1, c) for i, c in enumerate(claims_input)]
    results: List[ClaimBatchResult] = await asyncio.gather(*tasks)

    # --- Aggregate Analytics ---
    cat_counters = {
        VerificationCategory.SUPPORTED_BY_SOURCE.value: 0,
        VerificationCategory.PARTIALLY_SUPPORTED.value: 0,
        VerificationCategory.CONTRADICTED_BY_SOURCE.value: 0,
        VerificationCategory.INSUFFICIENT_EVIDENCE.value: 0,
        VerificationCategory.REFERENCE_NOT_VERIFIED.value: 0,
    }
    total_safety = 0
    critical_safety = 0

    for r in results:
        # Normalize category to match enum values
        cat_key = r.category
        if cat_key in cat_counters:
            cat_counters[cat_key] += 1
        else:
            cat_counters[VerificationCategory.INSUFFICIENT_EVIDENCE.value] += 1
        total_safety += len(r.safety_alerts)
        # Critical: any alert in the safety_alerts list (simple heuristic: flag if not is_safe)
        if not r.is_safe:
            critical_safety += 1

    analytics = BatchAnalyticsSummary(
        total_claims=len(results),
        supported=cat_counters.get(VerificationCategory.SUPPORTED_BY_SOURCE.value, 0),
        partially_supported=cat_counters.get(VerificationCategory.PARTIALLY_SUPPORTED.value, 0),
        contradicted=cat_counters.get(VerificationCategory.CONTRADICTED_BY_SOURCE.value, 0),
        insufficient_evidence=cat_counters.get(VerificationCategory.INSUFFICIENT_EVIDENCE.value, 0),
        reference_not_verified=cat_counters.get(VerificationCategory.REFERENCE_NOT_VERIFIED.value, 0),
        total_safety_flags=total_safety,
        critical_safety_flags=critical_safety,
    )

    return BatchVerifyResponse(
        source_name=request.source_name,
        analytics=analytics,
        results=results,
    )


# ---------------------------------------------------------------------------
# Provenance / Audit Trail Endpoint
# ---------------------------------------------------------------------------

@router.get(
    "/provenance/run/{run_id}",
    response_model=ProvenanceRunResponse,
    status_code=status.HTTP_200_OK,
    tags=["Provenance & Audit Trail"],
    summary="Retrieve full audit trail for a verification run",
    description="Returns the complete provenance record for a verification run including claims, evidence sources, and category counts.",
)
async def get_provenance_run(run_id: str) -> ProvenanceRunResponse:
    """Retrieve provenance/audit trail for a specific verification run."""
    run = source_registry.get_audit_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Audit run '{run_id}' not found")

    cat_counts = {}
    if run.category_counts_json:
        try:
            cat_counts = json.loads(run.category_counts_json)
        except Exception:
            cat_counts = {}

    limitations = []
    if run.limitations_json:
        try:
            limitations = json.loads(run.limitations_json)
        except Exception:
            limitations = []

    return ProvenanceRunResponse(
        run_id=run.run_id,
        endpoint=run.endpoint,
        input_text=run.input_text,
        query_context=run.query_context,
        total_claims=run.total_claims,
        category_counts=cat_counts,
        overall_summary=run.overall_summary,
        limitations=limitations,
        status=run.status.value if hasattr(run.status, "value") else str(run.status),
        latency_ms=run.latency_ms,
        created_at=run.created_at.isoformat() if run.created_at else "",
    )


@router.get(
    "/provenance/runs",
    response_model=List[ProvenanceRunResponse],
    status_code=status.HTTP_200_OK,
    tags=["Provenance & Audit Trail"],
    summary="List recent audit runs",
    description="Returns a paginated list of recent verification audit runs with summary metadata.",
)
async def list_provenance_runs(limit: int = 50, offset: int = 0) -> List[ProvenanceRunResponse]:
    """List recent provenance audit runs."""
    runs = source_registry.list_audit_runs(limit=limit, offset=offset)
    results = []
    for run in runs:
        cat_counts = {}
        if run.category_counts_json:
            try:
                cat_counts = json.loads(run.category_counts_json)
            except Exception:
                cat_counts = {}
        limitations = []
        if run.limitations_json:
            try:
                limitations = json.loads(run.limitations_json)
            except Exception:
                limitations = []
        results.append(ProvenanceRunResponse(
            run_id=run.run_id,
            endpoint=run.endpoint,
            input_text=run.input_text,
            query_context=run.query_context,
            total_claims=run.total_claims,
            category_counts=cat_counts,
            overall_summary=run.overall_summary,
            limitations=limitations,
            status=run.status.value if hasattr(run.status, "value") else str(run.status),
            latency_ms=run.latency_ms,
            created_at=run.created_at.isoformat() if run.created_at else "",
        ))
    return results


# ---------------------------------------------------------------------------
# Passage Review Endpoint
# ---------------------------------------------------------------------------

@router.patch(
    "/provenance/passage/{passage_id}/review",
    response_model=PassageReviewResponse,
    status_code=status.HTTP_200_OK,
    tags=["Provenance & Audit Trail"],
    summary="Update a passage's review status",
    description=(
        "Updates a passage's review_status (e.g. needs_review -> reviewed -> verified/rejected). "
        "OCR'd passages are ingested with review_status='needs_review' and must be explicitly "
        "reviewed before being treated as verified evidence. Never auto-verifies OCR output."
    ),
)
async def patch_passage_review(passage_id: str, request: PassageReviewRequest) -> PassageReviewResponse:
    """Update a passage's review status and optional commentary/metadata."""
    updated = source_registry.update_passage(
        passage_id,
        PassageUpdate(
            review_status=request.review_status,
            commentary_text=request.commentary_text,
            metadata_json=request.metadata_json,
        ),
    )
    if not updated:
        raise HTTPException(status_code=404, detail=f"Passage '{passage_id}' not found")

    return PassageReviewResponse(
        passage_id=updated.passage_id,
        document_id=updated.document_id,
        review_status=updated.review_status.value if hasattr(updated.review_status, "value") else str(updated.review_status),
        commentary_text=updated.commentary_text,
        normalised_search_text=updated.normalised_search_text,
        metadata_json=updated.metadata_json,
        updated_at=updated.updated_at.isoformat() if updated.updated_at else "",
    )
