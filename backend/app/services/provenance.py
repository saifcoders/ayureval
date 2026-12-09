"""Source Provenance & Metadata Service (COGNEXA Phase 1).

Manages SQLite database for source registry, document/passage metadata,
retrieval audit trail, and verification run persistence.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.core.config import settings
from app.models.provenance import (
    AccessMethod,
    AlignmentStatus,
    AuditRun,
    AuditRunCreate,
    AuditRunStatus,
    Claim,
    ClaimCreate,
    ClaimEvidence,
    ClaimEvidenceCreate,
    Document,
    DocumentCreate,
    EvidenceItem,
    EvidenceItemCreate,
    EvidenceRole,
    OCREngine,
    Passage,
    PassageCreate,
    PassageUpdate,
    RetrievalRecord,
    RetrievalRecordCreate,
    RetrievalStatus,
    ReviewStatus,
    Source,
    SourceCreate,
    SourceStatus,
    SourceType,
    generate_claim_id,
    generate_id,
    generate_run_id,
)

logger = logging.getLogger(__name__)


class SourceRegistry:
    """Thread-safe SQLite-backed registry for sources, documents, passages, and audit trails."""

    _instance: Optional["SourceRegistry"] = None
    _lock = threading.Lock()

    def __new__(cls) -> "SourceRegistry":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self) -> None:
        if self._initialized:
            return
        self.db_path = Path(settings.PROVENANCE_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._init_db()
        self._seed_sources()
        self._initialized = True

    @staticmethod
    def generate_run_id(endpoint: str) -> str:
        """Generate a run ID with endpoint prefix."""
        return f"run_{endpoint.strip('/').replace('/', '_')}_{uuid.uuid4().hex[:8]}"

    @staticmethod
    def generate_id(prefix: str = "") -> str:
        """Generate a unique ID with optional prefix."""
        return f"{prefix}{uuid.uuid4().hex[:12]}" if prefix else uuid.uuid4().hex[:12]

    def _get_conn(self) -> sqlite3.Connection:
        if not hasattr(self._local, "conn") or self._local.conn is None:
            self._local.conn = sqlite3.connect(
                str(self.db_path),
                check_same_thread=False,
                timeout=30.0,
            )
            self._local.conn.row_factory = sqlite3.Row
            self._local.conn.execute("PRAGMA foreign_keys = ON")
            self._local.conn.execute("PRAGMA journal_mode = WAL")
        return self._local.conn

    @contextmanager
    def transaction(self):
        conn = self._get_conn()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def _init_db(self) -> None:
        with self.transaction() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS sources (
                    source_id       TEXT PRIMARY KEY,
                    display_name    TEXT NOT NULL,
                    source_type     TEXT NOT NULL,
                    base_url        TEXT,
                    access_method   TEXT NOT NULL,
                    licence         TEXT,
                    permission_basis TEXT,
                    status          TEXT NOT NULL DEFAULT 'Connected',
                    enabled_for_retrieval BOOLEAN NOT NULL DEFAULT 1,
                    last_checked_at TIMESTAMP,
                    last_retrieval_at TIMESTAMP,
                    metadata_json   TEXT,
                    created_at      TIMESTAMP NOT NULL DEFAULT (datetime('now')),
                    updated_at      TIMESTAMP NOT NULL DEFAULT (datetime('now'))
                );

                CREATE TABLE IF NOT EXISTS documents (
                    document_id       TEXT PRIMARY KEY,
                    source_id         TEXT NOT NULL REFERENCES sources(source_id),
                    corpus_type       TEXT NOT NULL,
                    title             TEXT NOT NULL,
                    chapter           TEXT,
                    verse_range       TEXT,
                    language          TEXT DEFAULT 'sanskrit',
                    external_id       TEXT,
                    chroma_collection TEXT DEFAULT 'classical_samhitas',
                    metadata_json     TEXT,
                    created_at        TIMESTAMP NOT NULL DEFAULT (datetime('now'))
                );
                CREATE INDEX IF NOT EXISTS idx_documents_source ON documents(source_id);

                CREATE TABLE IF NOT EXISTS passages (
                    passage_id              TEXT PRIMARY KEY,
                    document_id             TEXT NOT NULL REFERENCES documents(document_id),
                    chunk_index             INTEGER NOT NULL,
                    original_text           TEXT NOT NULL,
                    normalised_search_text  TEXT NOT NULL,
                    sanskrit_text           TEXT,
                    transliteration         TEXT,
                    translation_en          TEXT,
                    commentary_text         TEXT,
                    verse_number            TEXT,
                    embedding_vector_id     TEXT,
                    chroma_collection       TEXT DEFAULT 'classical_samhitas',
                    review_status           TEXT NOT NULL DEFAULT 'raw',
                    source_type             TEXT,
                    page_number             INTEGER,
                    ocr_engine              TEXT,
                    ocr_confidence          REAL,
                    parent_passage_id       TEXT,
                    child_passage_ids       TEXT,
                    metadata_json           TEXT,
                    created_at              TIMESTAMP NOT NULL DEFAULT (datetime('now')),
                    updated_at              TIMESTAMP NOT NULL DEFAULT (datetime('now'))
                );
                CREATE INDEX IF NOT EXISTS idx_passages_doc ON passages(document_id);
                CREATE INDEX IF NOT EXISTS idx_passages_embedding ON passages(embedding_vector_id);
                CREATE INDEX IF NOT EXISTS idx_passages_review ON passages(review_status);

                CREATE TABLE IF NOT EXISTS retrieval_records (
                    retrieval_id          TEXT PRIMARY KEY,
                    query_text            TEXT NOT NULL,
                    query_embedding_hash  TEXT,
                    source_id             TEXT NOT NULL REFERENCES sources(source_id),
                    chroma_collection     TEXT DEFAULT 'classical_samhitas',
                    top_k                 INTEGER NOT NULL,
                    passed_threshold      BOOLEAN NOT NULL,
                    results_json          TEXT NOT NULL,
                    latency_ms            INTEGER,
                    status                TEXT NOT NULL DEFAULT 'success',
                    error_message         TEXT,
                    created_at            TIMESTAMP NOT NULL DEFAULT (datetime('now'))
                );
                CREATE INDEX IF NOT EXISTS idx_retrieval_source ON retrieval_records(source_id);
                CREATE INDEX IF NOT EXISTS idx_retrieval_created ON retrieval_records(created_at);

                CREATE TABLE IF NOT EXISTS evidence_items (
                    evidence_id     TEXT PRIMARY KEY,
                    claim_id        TEXT NOT NULL,
                    passage_id      TEXT REFERENCES passages(passage_id),
                    retrieval_id    TEXT REFERENCES retrieval_records(retrieval_id),
                    alignment       TEXT NOT NULL,
                    relevance_score REAL,
                    role            TEXT NOT NULL,
                    created_at      TIMESTAMP NOT NULL DEFAULT (datetime('now'))
                );
                CREATE INDEX IF NOT EXISTS idx_evidence_claim ON evidence_items(claim_id);
                CREATE INDEX IF NOT EXISTS idx_evidence_passage ON evidence_items(passage_id);

                CREATE TABLE IF NOT EXISTS claims (
                    claim_id        TEXT PRIMARY KEY,
                    run_id          TEXT NOT NULL,
                    claim_seq       INTEGER NOT NULL,
                    claim_text      TEXT NOT NULL,
                    claim_type      TEXT,
                    entities_json   TEXT,
                    context_snippet TEXT,
                    created_at      TIMESTAMP NOT NULL DEFAULT (datetime('now'))
                );
                CREATE INDEX IF NOT EXISTS idx_claims_run ON claims(run_id);

                CREATE TABLE IF NOT EXISTS claim_evidence (
                    claim_id    TEXT NOT NULL REFERENCES claims(claim_id),
                    evidence_id TEXT NOT NULL REFERENCES evidence_items(evidence_id),
                    PRIMARY KEY (claim_id, evidence_id)
                );

                CREATE TABLE IF NOT EXISTS audit_runs (
                    run_id              TEXT PRIMARY KEY,
                    endpoint            TEXT NOT NULL,
                    input_text          TEXT NOT NULL,
                    query_context       TEXT,
                    total_claims        INTEGER NOT NULL,
                    category_counts_json TEXT,
                    overall_summary     TEXT,
                    limitations_json    TEXT,
                    status              TEXT NOT NULL DEFAULT 'completed',
                    latency_ms          INTEGER,
                    created_at          TIMESTAMP NOT NULL DEFAULT (datetime('now'))
                );
                CREATE INDEX IF NOT EXISTS idx_audit_runs_created ON audit_runs(created_at);

                -- Trigger to update source status on successful retrieval
                CREATE TRIGGER IF NOT EXISTS trg_retrieval_updates_source
                AFTER INSERT ON retrieval_records
                WHEN NEW.passed_threshold = 1 AND NEW.status = 'success'
                BEGIN
                    UPDATE sources
                    SET last_retrieval_at = datetime('now'),
                        status = 'Retrieved',
                        updated_at = datetime('now')
                    WHERE source_id = NEW.source_id;
                END;
            """)
            self._migrate_schema(conn)

    def _migrate_schema(self, conn: sqlite3.Connection) -> None:
        """Safely add Phase 2 columns to existing passages table if missing."""
        phase2_columns = {
            "passages": [
                ("parent_passage_id", "TEXT"),
                ("child_passage_ids", "TEXT"),
                ("source_type", "TEXT"),
                ("page_number", "INTEGER"),
                ("ocr_engine", "TEXT"),
                ("ocr_confidence", "REAL"),
            ]
        }
        for table, columns in phase2_columns.items():
            existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            for col_name, col_type in columns:
                if col_name not in existing:
                    try:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_type}")
                    except sqlite3.OperationalError:
                        pass  # Column may have been added by concurrent migration
        # Create indexes on Phase 2 columns (may already exist)
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_passages_parent ON passages(parent_passage_id)")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_passages_source_type ON passages(source_type)")
        except sqlite3.OperationalError:
            pass

    def _seed_sources(self) -> None:
        seed_sources = [
            {
                "source_id": "charaka_samhita",
                "display_name": "Charaka Samhita",
                "source_type": SourceType.CLASSICAL_TEXT,
                "base_url": "https://niimh.nic.in",
                "access_method": AccessMethod.CHROMADB_VECTOR,
                "licence": "Public Domain (NIIMH)",
                "permission_basis": "NIIMH public corpus via e-Samhita portal",
                "status": SourceStatus.CONNECTED,
                "enabled_for_retrieval": True,
                "metadata_json": json.dumps({
                    "chapter_bounds": {"sutrasthana": 30, "chikitsasthana": 30},
                    "chroma_collection": "classical_samhitas"
                })
            },
            {
                "source_id": "sushruta_samhita",
                "display_name": "Sushruta Samhita",
                "source_type": SourceType.CLASSICAL_TEXT,
                "base_url": "https://niimh.nic.in",
                "access_method": AccessMethod.CHROMADB_VECTOR,
                "licence": "Public Domain (NIIMH)",
                "permission_basis": "NIIMH public corpus via e-Samhita portal",
                "status": SourceStatus.CONNECTED,
                "enabled_for_retrieval": True,
                "metadata_json": json.dumps({"chroma_collection": "classical_samhitas"})
            },
            {
                "source_id": "ashtanga_hridaya",
                "display_name": "Ashtanga Hridaya",
                "source_type": SourceType.CLASSICAL_TEXT,
                "base_url": "https://niimh.nic.in",
                "access_method": AccessMethod.CHROMADB_VECTOR,
                "licence": "Public Domain (NIIMH)",
                "permission_basis": "NIIMH public corpus via e-Samhita portal",
                "status": SourceStatus.CONNECTED,
                "enabled_for_retrieval": True,
                "metadata_json": json.dumps({"chroma_collection": "classical_samhitas"})
            },
            {
                "source_id": "chakrapani_commentary",
                "display_name": "Chakrapani Datta (Ayurveda Dipika)",
                "source_type": SourceType.COMMENTARY,
                "base_url": "https://niimh.nic.in",
                "access_method": AccessMethod.CHROMADB_VECTOR,
                "licence": "Public Domain",
                "permission_basis": "Traditional commentary in public domain",
                "status": SourceStatus.CONNECTED,
                "enabled_for_retrieval": True,
                "metadata_json": json.dumps({"chroma_collection": "classical_samhitas"})
            },
            {
                "source_id": "dalhana_commentary",
                "display_name": "Dalhana (Nibandha Samgraha)",
                "source_type": SourceType.COMMENTARY,
                "base_url": "https://niimh.nic.in",
                "access_method": AccessMethod.CHROMADB_VECTOR,
                "licence": "Public Domain",
                "permission_basis": "Traditional commentary in public domain",
                "status": SourceStatus.CONNECTED,
                "enabled_for_retrieval": True,
                "metadata_json": json.dumps({"chroma_collection": "classical_samhitas"})
            },
            {
                "source_id": "pubmed_live",
                "display_name": "PubMed Live (NCBI E-utilities)",
                "source_type": SourceType.BIOMEDICAL_LIVE,
                "base_url": "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/",
                "access_method": AccessMethod.PUBMED_EUTILS,
                "licence": "NCBI API Terms of Use",
                "permission_basis": "NCBI E-utilities ToS + optional API key (NCBI_API_KEY env var)",
                "status": SourceStatus.CONNECTED,
                "enabled_for_retrieval": True,
                "metadata_json": json.dumps({"rate_limit": "3 req/s (10 with API key)"})
            },
            {
                "source_id": "pubmed_curated",
                "display_name": "Curated Biomedical Cache",
                "source_type": SourceType.BIOMEDICAL_CURATED,
                "base_url": "file://./data/scientific/curated_evidence.json",
                "access_method": AccessMethod.LOCAL_JSON,
                "licence": "CC-BY / PMID abstracts",
                "permission_basis": "Curated abstracts under fair use for research",
                "status": SourceStatus.VERIFIED,
                "enabled_for_retrieval": True,
                "metadata_json": json.dumps({"entries": 27})
            },
            {
                "source_id": "api_safety_guidelines",
                "display_name": "Ayurvedic Pharmacopoeia of India Safety Guidelines",
                "source_type": SourceType.SAFETY_GUIDELINES,
                "base_url": "file://./data/scientific/safety_guidelines.json",
                "access_method": AccessMethod.LOCAL_JSON,
                "licence": "Government of India (API)",
                "permission_basis": "API Pharmacopoeia public standards",
                "status": SourceStatus.VERIFIED,
                "enabled_for_retrieval": True,
                "metadata_json": json.dumps({"herb_profiles": 12})
            },
            # ---- External verified source catalog (link-only; per-text license verification required) ----
            {
                "source_id": "niimh_e_charaka_samhita",
                "display_name": "NIIMH E-Charaka Samhita",
                "source_type": SourceType.CLASSICAL_TEXT,
                "base_url": "http://niimh.nic.in/ebooks/e-CharakaSamhita/",
                "access_method": AccessMethod.WEB_SCRAPE,
                "licence": "NIIMH Public Domain (link only)",
                "permission_basis": "NIIMH e-Samhita portal — link-only index; per-text license verification required before bulk download",
                "status": SourceStatus.LINK_ONLY,
                "enabled_for_retrieval": False,
                "metadata_json": json.dumps({"category": "samhita", "source": "external_sources_manifest.json"})
            },
            {
                "source_id": "niimh_e_sushruta_samhita",
                "display_name": "NIIMH E-Sushruta Samhita",
                "source_type": SourceType.CLASSICAL_TEXT,
                "base_url": "http://niimh.nic.in/ebooks/e-SushrutaSamhita/",
                "access_method": AccessMethod.WEB_SCRAPE,
                "licence": "NIIMH Public Domain (link only)",
                "permission_basis": "NIIMH e-Samhita portal — link-only index; per-text license verification required before bulk download",
                "status": SourceStatus.LINK_ONLY,
                "enabled_for_retrieval": False,
                "metadata_json": json.dumps({"category": "samhita", "source": "external_sources_manifest.json"})
            },
            {
                "source_id": "niimh_e_madhava_nidana",
                "display_name": "NIIMH E-Madhava Nidana",
                "source_type": SourceType.CLASSICAL_TEXT,
                "base_url": "http://niimh.nic.in/ebooks/e-MadhavaNidana/",
                "access_method": AccessMethod.WEB_SCRAPE,
                "licence": "NIIMH Public Domain (link only)",
                "permission_basis": "NIIMH e-Samhita portal — link-only index; per-text license verification required before bulk download",
                "status": SourceStatus.LINK_ONLY,
                "enabled_for_retrieval": False,
                "metadata_json": json.dumps({"category": "nidana", "source": "external_sources_manifest.json"})
            },
            {
                "source_id": "sushruta_project_etexts",
                "display_name": "Suśruta Project eTexts",
                "source_type": SourceType.CLASSICAL_TEXT,
                "base_url": "https://sushrutaproject.github.io/eTexts/",
                "access_method": AccessMethod.WEB_SCRAPE,
                "licence": "Public Domain / Project-specific",
                "permission_basis": "Suśruta Project eTexts — link-only; per-text license verification required before bulk download",
                "status": SourceStatus.LINK_ONLY,
                "enabled_for_retrieval": False,
                "metadata_json": json.dumps({"category": "samhita", "source": "external_sources_manifest.json"})
            },
            {
                "source_id": "europe_pmc",
                "display_name": "Europe PMC RESTful Web Service",
                "source_type": SourceType.RESEARCH_ARTICLE,
                "base_url": "https://europepmc.org/RestfulWebService",
                "access_method": AccessMethod.WEB_SCRAPE,
                "licence": "Europe PMC Terms of Use",
                "permission_basis": "Europe PMC REST API — link-only; per-text license verification required before bulk download",
                "status": SourceStatus.LINK_ONLY,
                "enabled_for_retrieval": False,
                "metadata_json": json.dumps({"category": "research_article", "source": "external_sources_manifest.json"})
            },
            {
                "source_id": "crossref",
                "display_name": "Crossref REST API",
                "source_type": SourceType.RESEARCH_ARTICLE,
                "base_url": "https://api.crossref.org",
                "access_method": AccessMethod.WEB_SCRAPE,
                "licence": "Crossref Terms of Use",
                "permission_basis": "Crossref REST API — link-only; per-text license verification required before bulk download",
                "status": SourceStatus.LINK_ONLY,
                "enabled_for_retrieval": False,
                "metadata_json": json.dumps({"category": "research_article", "source": "external_sources_manifest.json"})
            },
        ]

        # 25 NIIMH E-Nighantu entries (letters a–y), appended non-destructively
        nighantu_entries = [
            ("niimh_e_nighantu_a", "NIIMH E-Nighantu — Abhidhanaratnamala", "a", "abhidhanaratnamala"),
            ("niimh_e_nighantu_b", "NIIMH E-Nighantu — Nighantu B", "b", "nighantub"),
            ("niimh_e_nighantu_c", "NIIMH E-Nighantu — Nighantu C", "c", "nighantuc"),
            ("niimh_e_nighantu_d", "NIIMH E-Nighantu — Nighantu D", "d", "nighantud"),
            ("niimh_e_nighantu_e", "NIIMH E-Nighantu — Nighantu E", "e", "nighantue"),
            ("niimh_e_nighantu_f", "NIIMH E-Nighantu — Nighantu F", "f", "nighantuf"),
            ("niimh_e_nighantu_g", "NIIMH E-Nighantu — Nighantu G", "g", "nighantug"),
            ("niimh_e_nighantu_h", "NIIMH E-Nighantu — Nighantu H", "h", "nighantuh"),
            ("niimh_e_nighantu_i", "NIIMH E-Nighantu — Nighantu I", "i", "nighantui"),
            ("niimh_e_nighantu_j", "NIIMH E-Nighantu — Nighantu J", "j", "nighantuj"),
            ("niimh_e_nighantu_k", "NIIMH E-Nighantu — Nighantu K", "k", "nighantuk"),
            ("niimh_e_nighantu_l", "NIIMH E-Nighantu — Nighantu L", "l", "nighantul"),
            ("niimh_e_nighantu_m", "NIIMH E-Nighantu — Nighantu M", "m", "nighantum"),
            ("niimh_e_nighantu_n", "NIIMH E-Nighantu — Nighantu N", "n", "nighantun"),
            ("niimh_e_nighantu_o", "NIIMH E-Nighantu — Nighantu O", "o", "nighantuo"),
            ("niimh_e_nighantu_p", "NIIMH E-Nighantu — Nighantu P", "p", "nighantup"),
            ("niimh_e_nighantu_q", "NIIMH E-Nighantu — Nighantu Q", "q", "nighantuq"),
            ("niimh_e_nighantu_r", "NIIMH E-Nighantu — Nighantu R", "r", "nighantur"),
            ("niimh_e_nighantu_s", "NIIMH E-Nighantu — Nighantu S", "s", "nighantus"),
            ("niimh_e_nighantu_t", "NIIMH E-Nighantu — Nighantu T", "t", "nighantut"),
            ("niimh_e_nighantu_u", "NIIMH E-Nighantu — Nighantu U", "u", "nighantu"),
            ("niimh_e_nighantu_v", "NIIMH E-Nighantu — Nighantu V", "v", "nighantuv"),
            ("niimh_e_nighantu_w", "NIIMH E-Nighantu — Nighantu W", "w", "nighantuw"),
            ("niimh_e_nighantu_x", "NIIMH E-Nighantu — Nighantu X", "x", "nighantux"),
            ("niimh_e_nighantu_y", "NIIMH E-Nighantu — Nighantu Y", "y", "nighantuy"),
        ]
        for _sid, _dname, _letter, _slug in nighantu_entries:
            seed_sources.append({
                "source_id": _sid,
                "display_name": _dname,
                "source_type": SourceType.NIGHANTU,
                "base_url": f"http://niimh.nic.in/ebooks/e-Nighantu/{_slug}/?mod=read",
                "access_method": AccessMethod.WEB_SCRAPE,
                "licence": "NIIMH Public Domain (link only)",
                "permission_basis": "NIIMH e-Nighantu portal — link-only index; per-text license verification required before bulk download",
                "status": SourceStatus.LINK_ONLY,
                "enabled_for_retrieval": False,
                "metadata_json": json.dumps({"category": "nighantu", "letter": _letter, "source": "external_sources_manifest.json"})
            })

        with self.transaction() as conn:
            for s in seed_sources:
                conn.execute("""
                    INSERT OR IGNORE INTO sources (source_id, display_name, source_type, base_url, access_method,
                                                     licence, permission_basis, status, enabled_for_retrieval, metadata_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    s["source_id"], s["display_name"], s["source_type"].value, s["base_url"],
                    s["access_method"].value, s["licence"], s["permission_basis"],
                    s["status"].value, s["enabled_for_retrieval"], s["metadata_json"]
                ))
        logger.info("Seeded %d sources into provenance database", len(seed_sources))

    # =========================================================================
    # Source CRUD
    # =========================================================================

    def create_source(self, source: SourceCreate) -> Source:
        with self.transaction() as conn:
            conn.execute("""
                INSERT INTO sources (source_id, display_name, source_type, base_url, access_method,
                                     licence, permission_basis, status, enabled_for_retrieval, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                source.source_id, source.display_name, source.source_type.value, source.base_url,
                source.access_method.value, source.licence, source.permission_basis,
                source.status.value, source.enabled_for_retrieval, source.metadata_json
            ))
        return self.get_source(source.source_id)

    def get_source(self, source_id: str) -> Optional[Source]:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM sources WHERE source_id = ?", (source_id,)).fetchone()
        return self._row_to_source(row) if row else None

    def list_sources(self, enabled_only: bool = False) -> List[Source]:
        with self.transaction() as conn:
            if enabled_only:
                rows = conn.execute("SELECT * FROM sources WHERE enabled_for_retrieval = 1 ORDER BY source_id").fetchall()
            else:
                rows = conn.execute("SELECT * FROM sources ORDER BY source_id").fetchall()
        return [self._row_to_source(r) for r in rows]

    def update_source_status(self, source_id: str, status: SourceStatus, checked: bool = False) -> bool:
        with self.transaction() as conn:
            if checked:
                conn.execute("""
                    UPDATE sources SET status = ?, last_checked_at = datetime('now'), updated_at = datetime('now')
                    WHERE source_id = ?
                """, (status.value, source_id))
            else:
                conn.execute("""
                    UPDATE sources SET status = ?, updated_at = datetime('now') WHERE source_id = ?
                """, (status.value, source_id))
            return conn.total_changes > 0

    def _row_to_source(self, row: sqlite3.Row) -> Source:
        return Source(
            source_id=row["source_id"],
            display_name=row["display_name"],
            source_type=SourceType(row["source_type"]),
            base_url=row["base_url"],
            access_method=AccessMethod(row["access_method"]),
            licence=row["licence"],
            permission_basis=row["permission_basis"],
            status=SourceStatus(row["status"]),
            enabled_for_retrieval=bool(row["enabled_for_retrieval"]),
            last_checked_at=datetime.fromisoformat(row["last_checked_at"]) if row["last_checked_at"] else None,
            last_retrieval_at=datetime.fromisoformat(row["last_retrieval_at"]) if row["last_retrieval_at"] else None,
            metadata_json=row["metadata_json"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    # =========================================================================
    # Document CRUD
    # =========================================================================

    def create_document(self, doc: DocumentCreate) -> Document:
        with self.transaction() as conn:
            conn.execute("""
                INSERT INTO documents (document_id, source_id, corpus_type, title, chapter,
                                       verse_range, language, external_id, chroma_collection, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                doc.document_id, doc.source_id, doc.corpus_type, doc.title,
                doc.chapter, doc.verse_range, doc.language, doc.external_id,
                doc.chroma_collection, doc.metadata_json
            ))
        return self.get_document(doc.document_id)

    def get_document(self, document_id: str) -> Optional[Document]:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM documents WHERE document_id = ?", (document_id,)).fetchone()
        if not row:
            return None
        return Document(
            document_id=row["document_id"],
            source_id=row["source_id"],
            corpus_type=row["corpus_type"],
            title=row["title"],
            chapter=row["chapter"],
            verse_range=row["verse_range"],
            language=row["language"],
            external_id=row["external_id"],
            chroma_collection=row["chroma_collection"],
            metadata_json=row["metadata_json"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    def list_documents_by_source(self, source_id: str) -> List[Document]:
        with self.transaction() as conn:
            rows = conn.execute("SELECT * FROM documents WHERE source_id = ? ORDER BY document_id", (source_id,)).fetchall()
        return [Document(
            document_id=r["document_id"], source_id=r["source_id"], corpus_type=r["corpus_type"],
            title=r["title"], chapter=r["chapter"], verse_range=r["verse_range"],
            language=r["language"], external_id=r["external_id"],
            chroma_collection=r["chroma_collection"], metadata_json=r["metadata_json"],
            created_at=datetime.fromisoformat(r["created_at"])
        ) for r in rows]

    # =========================================================================
    # Passage CRUD
    # =========================================================================

    def create_passage(self, passage: PassageCreate) -> Passage:
        with self.transaction() as conn:
            conn.execute("""
                INSERT INTO passages (passage_id, document_id, chunk_index, original_text,
                                      normalised_search_text, sanskrit_text, transliteration,
                                      translation_en, commentary_text, verse_number,
                                      embedding_vector_id, chroma_collection, review_status, metadata_json,
                                      parent_passage_id, child_passage_ids, source_type, page_number,
                                      ocr_engine, ocr_confidence)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                passage.passage_id, passage.document_id, passage.chunk_index,
                passage.original_text, passage.normalised_search_text,
                passage.sanskrit_text, passage.transliteration,
                passage.translation_en, passage.commentary_text, passage.verse_number,
                passage.embedding_vector_id, passage.chroma_collection,
                passage.review_status.value, passage.metadata_json,
                passage.parent_passage_id, passage.child_passage_ids,
                passage.source_type, passage.page_number,
                passage.ocr_engine, passage.ocr_confidence
            ))
        return self.get_passage(passage.passage_id)

    def get_passage(self, passage_id: str) -> Optional[Passage]:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM passages WHERE passage_id = ?", (passage_id,)).fetchone()
        if not row:
            return None
        return Passage(
            passage_id=row["passage_id"],
            document_id=row["document_id"],
            chunk_index=row["chunk_index"],
            original_text=row["original_text"],
            normalised_search_text=row["normalised_search_text"],
            sanskrit_text=row["sanskrit_text"],
            transliteration=row["transliteration"],
            translation_en=row["translation_en"],
            commentary_text=row["commentary_text"],
            verse_number=row["verse_number"],
            embedding_vector_id=row["embedding_vector_id"],
            chroma_collection=row["chroma_collection"],
            review_status=ReviewStatus(row["review_status"]),
            metadata_json=row["metadata_json"],
            parent_passage_id=row["parent_passage_id"],
            child_passage_ids=row["child_passage_ids"],
            source_type=row["source_type"],
            page_number=row["page_number"],
            ocr_engine=row["ocr_engine"],
            ocr_confidence=row["ocr_confidence"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def get_passage_by_embedding_id(self, embedding_vector_id: str) -> Optional[Passage]:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM passages WHERE embedding_vector_id = ?", (embedding_vector_id,)).fetchone()
        if not row:
            return None
        return Passage(
            passage_id=row["passage_id"],
            document_id=row["document_id"],
            chunk_index=row["chunk_index"],
            original_text=row["original_text"],
            normalised_search_text=row["normalised_search_text"],
            sanskrit_text=row["sanskrit_text"],
            transliteration=row["transliteration"],
            translation_en=row["translation_en"],
            commentary_text=row["commentary_text"],
            verse_number=row["verse_number"],
            embedding_vector_id=row["embedding_vector_id"],
            chroma_collection=row["chroma_collection"],
            review_status=ReviewStatus(row["review_status"]),
            metadata_json=row["metadata_json"],
            parent_passage_id=row["parent_passage_id"],
            child_passage_ids=row["child_passage_ids"],
            source_type=row["source_type"],
            page_number=row["page_number"],
            ocr_engine=row["ocr_engine"],
            ocr_confidence=row["ocr_confidence"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def list_passages_by_document(self, document_id: str) -> List[Passage]:
        with self.transaction() as conn:
            rows = conn.execute("SELECT * FROM passages WHERE document_id = ? ORDER BY chunk_index", (document_id,)).fetchall()
        return [Passage(
            passage_id=r["passage_id"], document_id=r["document_id"], chunk_index=r["chunk_index"],
            original_text=r["original_text"], normalised_search_text=r["normalised_search_text"],
            sanskrit_text=r["sanskrit_text"], transliteration=r["transliteration"],
            translation_en=r["translation_en"], commentary_text=r["commentary_text"],
            verse_number=r["verse_number"], embedding_vector_id=r["embedding_vector_id"],
            chroma_collection=r["chroma_collection"], review_status=ReviewStatus(r["review_status"]),
            metadata_json=r["metadata_json"],
            parent_passage_id=r["parent_passage_id"],
            child_passage_ids=r["child_passage_ids"],
            source_type=r["source_type"],
            page_number=r["page_number"],
            ocr_engine=r["ocr_engine"],
            ocr_confidence=r["ocr_confidence"],
            created_at=datetime.fromisoformat(r["created_at"]),
            updated_at=datetime.fromisoformat(r["updated_at"])
        ) for r in rows]

    def update_passage(self, passage_id: str, update: PassageUpdate) -> Optional[Passage]:
        """Update a passage's review status and other fields (PATCH endpoint support)."""
        with self.transaction() as conn:
            fields = []
            values = []
            if update.review_status is not None:
                fields.append("review_status = ?")
                values.append(update.review_status.value)
            if update.commentary_text is not None:
                fields.append("commentary_text = ?")
                values.append(update.commentary_text)
            if update.normalised_search_text is not None:
                fields.append("normalised_search_text = ?")
                values.append(update.normalised_search_text)
            if update.metadata_json is not None:
                fields.append("metadata_json = ?")
                values.append(update.metadata_json)
            if not fields:
                return self.get_passage(passage_id)
            fields.append("updated_at = datetime('now')")
            values.append(passage_id)
            conn.execute(
                f"UPDATE passages SET {', '.join(fields)} WHERE passage_id = ?",
                values
            )
        return self.get_passage(passage_id)

    def list_all_passages(self) -> List[Passage]:
        """Return all passages ordered by document_id, chunk_index."""
        with self.transaction() as conn:
            rows = conn.execute("SELECT * FROM passages ORDER BY document_id, chunk_index").fetchall()
        return [Passage(
            passage_id=r["passage_id"], document_id=r["document_id"], chunk_index=r["chunk_index"],
            original_text=r["original_text"], normalised_search_text=r["normalised_search_text"],
            sanskrit_text=r["sanskrit_text"], transliteration=r["transliteration"],
            translation_en=r["translation_en"], commentary_text=r["commentary_text"],
            verse_number=r["verse_number"], embedding_vector_id=r["embedding_vector_id"],
            chroma_collection=r["chroma_collection"], review_status=ReviewStatus(r["review_status"]),
            metadata_json=r["metadata_json"],
            parent_passage_id=r["parent_passage_id"],
            child_passage_ids=r["child_passage_ids"],
            source_type=r["source_type"],
            page_number=r["page_number"],
            ocr_engine=r["ocr_engine"],
            ocr_confidence=r["ocr_confidence"],
            created_at=datetime.fromisoformat(r["created_at"]),
            updated_at=datetime.fromisoformat(r["updated_at"])
        ) for r in rows]

    def link_passages(self, parent_id: str, child_ids: List[str]) -> None:
        """Set parent/child relationships between passages."""
        child_json = json.dumps(child_ids)
        with self.transaction() as conn:
            # Update parent to reference children
            conn.execute(
                "UPDATE passages SET child_passage_ids = ? WHERE passage_id = ?",
                (child_json, parent_id)
            )
            # Update each child to reference parent
            for child_id in child_ids:
                conn.execute(
                    "UPDATE passages SET parent_passage_id = ? WHERE passage_id = ?",
                    (parent_id, child_id)
                )

    # =========================================================================
    # Retrieval Records
    # =========================================================================

    def log_retrieval(self, record: RetrievalRecordCreate) -> RetrievalRecord:
        with self.transaction() as conn:
            conn.execute("""
                INSERT INTO retrieval_records (retrieval_id, query_text, query_embedding_hash,
                                               source_id, chroma_collection, top_k, passed_threshold,
                                               results_json, latency_ms, status, error_message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                record.retrieval_id, record.query_text, record.query_embedding_hash,
                record.source_id, record.chroma_collection, record.top_k, record.passed_threshold,
                record.results_json, record.latency_ms, record.status.value, record.error_message
            ))
        return self.get_retrieval_record(record.retrieval_id)

    def get_retrieval_record(self, retrieval_id: str) -> Optional[RetrievalRecord]:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM retrieval_records WHERE retrieval_id = ?", (retrieval_id,)).fetchone()
        if not row:
            return None
        return RetrievalRecord(
            retrieval_id=row["retrieval_id"],
            query_text=row["query_text"],
            query_embedding_hash=row["query_embedding_hash"],
            source_id=row["source_id"],
            chroma_collection=row["chroma_collection"],
            top_k=row["top_k"],
            passed_threshold=bool(row["passed_threshold"]),
            results_json=row["results_json"],
            latency_ms=row["latency_ms"],
            status=RetrievalStatus(row["status"]),
            error_message=row["error_message"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    # =========================================================================
    # Evidence Items
    # =========================================================================

    def create_evidence_item(self, evidence: EvidenceItemCreate) -> EvidenceItem:
        with self.transaction() as conn:
            conn.execute("""
                INSERT INTO evidence_items (evidence_id, claim_id, passage_id, retrieval_id,
                                            alignment, relevance_score, role)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                evidence.evidence_id, evidence.claim_id, evidence.passage_id,
                evidence.retrieval_id, evidence.alignment.value,
                evidence.relevance_score, evidence.role.value
            ))
        return self.get_evidence_item(evidence.evidence_id)

    def get_evidence_item(self, evidence_id: str) -> Optional[EvidenceItem]:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM evidence_items WHERE evidence_id = ?", (evidence_id,)).fetchone()
        if not row:
            return None
        return EvidenceItem(
            evidence_id=row["evidence_id"],
            claim_id=row["claim_id"],
            passage_id=row["passage_id"],
            retrieval_id=row["retrieval_id"],
            alignment=AlignmentStatus(row["alignment"]),
            relevance_score=row["relevance_score"],
            role=EvidenceRole(row["role"]),
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    def list_evidence_by_claim(self, claim_id: str) -> List[EvidenceItem]:
        with self.transaction() as conn:
            rows = conn.execute("SELECT * FROM evidence_items WHERE claim_id = ?", (claim_id,)).fetchall()
        return [EvidenceItem(
            evidence_id=r["evidence_id"], claim_id=r["claim_id"], passage_id=r["passage_id"],
            retrieval_id=r["retrieval_id"], alignment=AlignmentStatus(r["alignment"]),
            relevance_score=r["relevance_score"], role=EvidenceRole(r["role"]),
            created_at=datetime.fromisoformat(r["created_at"])
        ) for r in rows]

    # =========================================================================
    # Claims
    # =========================================================================

    def create_claim(self, claim: ClaimCreate) -> Claim:
        with self.transaction() as conn:
            conn.execute("""
                INSERT INTO claims (claim_id, run_id, claim_seq, claim_text, claim_type, entities_json, context_snippet)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                claim.claim_id, claim.run_id, claim.claim_seq,
                claim.claim_text, claim.claim_type, claim.entities_json, claim.context_snippet
            ))
        return self.get_claim(claim.claim_id)

    def get_claim(self, claim_id: str) -> Optional[Claim]:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM claims WHERE claim_id = ?", (claim_id,)).fetchone()
        if not row:
            return None
        return Claim(
            claim_id=row["claim_id"],
            run_id=row["run_id"],
            claim_seq=row["claim_seq"],
            claim_text=row["claim_text"],
            claim_type=row["claim_type"],
            entities_json=row["entities_json"],
            context_snippet=row["context_snippet"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    def list_claims_by_run(self, run_id: str) -> List[Claim]:
        with self.transaction() as conn:
            rows = conn.execute("SELECT * FROM claims WHERE run_id = ? ORDER BY claim_seq", (run_id,)).fetchall()
        return [Claim(
            claim_id=r["claim_id"], run_id=r["run_id"], claim_seq=r["claim_seq"],
            claim_text=r["claim_text"], claim_type=r["claim_type"],
            entities_json=r["entities_json"], context_snippet=r["context_snippet"],
            created_at=datetime.fromisoformat(r["created_at"])
        ) for r in rows]

    # =========================================================================
    # Claim-Evidence Links
    # =========================================================================

    def link_claim_evidence(self, link: ClaimEvidenceCreate) -> None:
        with self.transaction() as conn:
            conn.execute("""
                INSERT OR IGNORE INTO claim_evidence (claim_id, evidence_id) VALUES (?, ?)
            """, (link.claim_id, link.evidence_id))

    # =========================================================================
    # Audit Runs
    # =========================================================================

    def create_audit_run(self, run: AuditRunCreate) -> AuditRun:
        with self.transaction() as conn:
            conn.execute("""
                INSERT INTO audit_runs (run_id, endpoint, input_text, query_context,
                                        total_claims, category_counts_json, overall_summary,
                                        limitations_json, status, latency_ms)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                run.run_id, run.endpoint, run.input_text, run.query_context,
                run.total_claims, run.category_counts_json, run.overall_summary,
                run.limitations_json, run.status.value, run.latency_ms
            ))
        return self.get_audit_run(run.run_id)

    def get_audit_run(self, run_id: str) -> Optional[AuditRun]:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM audit_runs WHERE run_id = ?", (run_id,)).fetchone()
        if not row:
            return None
        return AuditRun(
            run_id=row["run_id"],
            endpoint=row["endpoint"],
            input_text=row["input_text"],
            query_context=row["query_context"],
            total_claims=row["total_claims"],
            category_counts_json=row["category_counts_json"],
            overall_summary=row["overall_summary"],
            limitations_json=row["limitations_json"],
            status=AuditRunStatus(row["status"]),
            latency_ms=row["latency_ms"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    def list_audit_runs(self, limit: int = 50, offset: int = 0) -> List[AuditRun]:
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_runs ORDER BY created_at DESC LIMIT ? OFFSET ?", (limit, offset)
            ).fetchall()
        return [AuditRun(
            run_id=r["run_id"], endpoint=r["endpoint"], input_text=r["input_text"],
            query_context=r["query_context"], total_claims=r["total_claims"],
            category_counts_json=r["category_counts_json"], overall_summary=r["overall_summary"],
            limitations_json=r["limitations_json"], status=AuditRunStatus(r["status"]),
            latency_ms=r["latency_ms"], created_at=datetime.fromisoformat(r["created_at"])
        ) for r in rows]


# Singleton instance
source_registry = SourceRegistry()