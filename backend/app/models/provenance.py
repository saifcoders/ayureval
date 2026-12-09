"""Pydantic models for Source Provenance & Metadata Schema (COGNEXA Phase 1)."""

from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field
from datetime import datetime
import uuid


class SourceType(str, Enum):
    CLASSICAL_TEXT = "classical_text"
    COMMENTARY = "commentary"
    BIOMEDICAL_LIVE = "biomedical_live"
    BIOMEDICAL_CURATED = "biomedical_curated"
    SAFETY_GUIDELINES = "safety_guidelines"
    WEB_SCRAPER = "web_scraper"
    NIGHANTU = "nighantu"
    RESEARCH_ARTICLE = "research_article"
    OCR_SCAN = "ocr_scan"


class OCREngine(str, Enum):
    TESSERACT = "tesseract"
    EASYOCR = "easyocr"
    UNAVAILABLE = "unavailable"


class AccessMethod(str, Enum):
    CHROMADB_VECTOR = "chromadb_vector"
    PUBMED_EUTILS = "pubmed_eutils"
    LOCAL_JSON = "local_json"
    WEB_SCRAPE = "web_scrape"


class SourceStatus(str, Enum):
    CONNECTED = "Connected"
    SEARCHABLE = "Searchable"
    RETRIEVED = "Retrieved"
    VERIFIED = "Verified"
    UNAVAILABLE = "Unavailable"
    LINK_ONLY = "Link only"


class ReviewStatus(str, Enum):
    RAW = "raw"
    PARSED = "parsed"
    NORMALISED = "normalised"
    NEEDS_REVIEW = "needs_review"
    REVIEWED = "reviewed"
    VERIFIED = "verified"
    REJECTED = "rejected"


class AlignmentStatus(str, Enum):
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    PARTIALLY_SUPPORTS = "partially_supports"
    UNSUBSTANTIATED = "unsubstantiated"


class EvidenceRole(str, Enum):
    CLASSICAL = "classical"
    BIOMEDICAL = "biomedical"
    SAFETY = "safety"
    COMMENTARY = "commentary"


class RetrievalStatus(str, Enum):
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    TIMEOUT = "timeout"


class AuditRunStatus(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    PARTIAL = "partial"


class SourceBase(BaseModel):
    source_id: str = Field(..., description="Stable unique identifier")
    display_name: str = Field(..., description="Human-readable name")
    source_type: SourceType = Field(..., description="Category of source")
    base_url: Optional[str] = Field(None, description="Origin URL or file path")
    access_method: AccessMethod = Field(..., description="How this source is accessed")
    licence: Optional[str] = Field(None, description="Licence or terms of use")
    permission_basis: Optional[str] = Field(None, description="Legal/access justification")
    status: SourceStatus = Field(default=SourceStatus.CONNECTED, description="Availability state")
    enabled_for_retrieval: bool = Field(default=True, description="Whether pipelines may use this source")
    metadata_json: Optional[str] = Field(None, description="Extensible JSON metadata")


class SourceCreate(SourceBase):
    pass


class SourceUpdate(BaseModel):
    display_name: Optional[str] = None
    source_type: Optional[SourceType] = None
    base_url: Optional[str] = None
    access_method: Optional[AccessMethod] = None
    licence: Optional[str] = None
    permission_basis: Optional[str] = None
    status: Optional[SourceStatus] = None
    enabled_for_retrieval: Optional[bool] = None
    metadata_json: Optional[str] = None


class Source(SourceBase):
    last_checked_at: Optional[datetime] = None
    last_retrieval_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class DocumentBase(BaseModel):
    document_id: str = Field(..., description="Logical document identifier")
    source_id: str = Field(..., description="References sources.source_id")
    corpus_type: str = Field(..., description="Corpus category")
    title: str = Field(..., description="Document title")
    chapter: Optional[str] = None
    verse_range: Optional[str] = None
    language: str = Field(default="sanskrit")
    external_id: Optional[str] = None
    chroma_collection: str = Field(default="classical_samhitas")
    metadata_json: Optional[str] = None


class DocumentCreate(DocumentBase):
    pass


class Document(DocumentBase):
    created_at: datetime

    class Config:
        from_attributes = True


class PassageBase(BaseModel):
    passage_id: str = Field(..., description="Unique passage identifier")
    document_id: str = Field(..., description="References documents.document_id")
    chunk_index: int = Field(..., description="Order within document")
    original_text: str = Field(..., description="Raw text as ingested (never modified)")
    normalised_search_text: str = Field(..., description="Normalised text for embedding/search")
    sanskrit_text: Optional[str] = None
    transliteration: Optional[str] = None
    translation_en: Optional[str] = None
    commentary_text: Optional[str] = None
    verse_number: Optional[str] = None
    embedding_vector_id: Optional[str] = Field(None, description="ChromaDB document ID")
    chroma_collection: str = Field(default="classical_samhitas")
    review_status: ReviewStatus = Field(default=ReviewStatus.RAW)
    metadata_json: Optional[str] = None
    # Phase 2 fields
    parent_passage_id: Optional[str] = Field(None, description="References parent passage (e.g. chapter -> verse)")
    child_passage_ids: Optional[str] = Field(None, description="JSON array of child passage IDs")
    source_type: Optional[str] = Field(None, description="classical_text/commentary/nighantu/research_article/ocr_scan")
    page_number: Optional[int] = Field(None, description="PDF page number for scanned/OCR sources")
    ocr_engine: Optional[str] = Field(None, description="tesseract/easyocr/unavailable")
    ocr_confidence: Optional[float] = Field(None, description="OCR confidence score 0.0-1.0")


class PassageCreate(PassageBase):
    pass


class PassageUpdate(BaseModel):
    review_status: Optional[ReviewStatus] = None
    commentary_text: Optional[str] = None
    normalised_search_text: Optional[str] = None
    metadata_json: Optional[str] = None


class Passage(PassageBase):
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class RetrievalRecordBase(BaseModel):
    retrieval_id: str = Field(..., description="Unique retrieval identifier")
    query_text: str = Field(..., description="Original query")
    query_embedding_hash: Optional[str] = None
    source_id: str = Field(..., description="References sources.source_id")
    chroma_collection: str = Field(default="classical_samhitas")
    top_k: int = Field(..., description="Number of results requested")
    passed_threshold: bool = Field(..., description="Whether any result met relevance threshold")
    results_json: str = Field(..., description="JSON array of {passage_id, score, rank}")
    latency_ms: Optional[int] = None
    status: RetrievalStatus = Field(default=RetrievalStatus.SUCCESS)
    error_message: Optional[str] = None


class RetrievalRecordCreate(RetrievalRecordBase):
    pass


class RetrievalRecord(RetrievalRecordBase):
    created_at: datetime

    class Config:
        from_attributes = True


class EvidenceItemBase(BaseModel):
    evidence_id: str = Field(..., description="Unique evidence identifier")
    claim_id: str = Field(..., description="References claims.claim_id")
    passage_id: Optional[str] = Field(None, description="References passages.passage_id")
    retrieval_id: Optional[str] = Field(None, description="References retrieval_records.retrieval_id")
    alignment: AlignmentStatus = Field(..., description="Alignment with claim")
    relevance_score: Optional[float] = None
    role: EvidenceRole = Field(..., description="Evidence stream role")


class EvidenceItemCreate(EvidenceItemBase):
    pass


class EvidenceItem(EvidenceItemBase):
    created_at: datetime

    class Config:
        from_attributes = True


class ClaimBase(BaseModel):
    claim_id: str = Field(..., description="Composite: run_id + claim_seq")
    run_id: str = Field(..., description="Audit run identifier")
    claim_seq: int = Field(..., description="Sequential claim number")
    claim_text: str = Field(..., description="Atomic claim text")
    claim_type: Optional[str] = None
    entities_json: Optional[str] = None
    context_snippet: Optional[str] = None


class ClaimCreate(ClaimBase):
    pass


class Claim(ClaimBase):
    created_at: datetime

    class Config:
        from_attributes = True


class ClaimEvidenceBase(BaseModel):
    claim_id: str = Field(..., description="References claims.claim_id")
    evidence_id: str = Field(..., description="References evidence_items.evidence_id")


class ClaimEvidenceCreate(ClaimEvidenceBase):
    pass


class ClaimEvidence(ClaimEvidenceBase):
    class Config:
        from_attributes = True


class AuditRunBase(BaseModel):
    run_id: str = Field(..., description="Unique audit run identifier")
    endpoint: str = Field(..., description="API endpoint: /ask, /verify, /batch, /dual_audit")
    input_text: str = Field(..., description="Original question or AI text")
    query_context: Optional[str] = None
    total_claims: int = Field(..., description="Number of claims processed")
    category_counts_json: Optional[str] = None
    overall_summary: Optional[str] = None
    limitations_json: Optional[str] = None
    status: AuditRunStatus = Field(default=AuditRunStatus.COMPLETED)
    latency_ms: Optional[int] = None


class AuditRunCreate(AuditRunBase):
    pass


class AuditRun(AuditRunBase):
    created_at: datetime

    class Config:
        from_attributes = True


def generate_id(prefix: str = "") -> str:
    """Generate a unique ID with optional prefix."""
    return f"{prefix}{uuid.uuid4().hex[:12]}" if prefix else uuid.uuid4().hex[:12]


def generate_run_id(endpoint: str) -> str:
    """Generate a run ID with endpoint prefix."""
    return f"run_{endpoint.strip('/').replace('/', '_')}_{uuid.uuid4().hex[:8]}"


def generate_claim_id(run_id: str, seq: int) -> str:
    """Generate a claim ID from run_id and sequence."""
    return f"{run_id}_claim_{seq}"