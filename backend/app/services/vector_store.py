"""Vector database storage and semantic retrieval service for AyurEval.

Integrates ChromaDB with persistent embeddings to ingest and retrieve
canonical passages from the Brihat Trayi (Charaka, Sushruta, Ashtanga Hridaya)
and traditional commentaries.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Union
from pydantic import BaseModel, Field

from app.core.config import settings
from app.services.provenance import (
    source_registry,
    DocumentCreate,
    PassageCreate,
    RetrievalRecordCreate,
    RetrievalStatus,
    ReviewStatus,
)

# ChromaDB import with graceful embedding function configuration
import chromadb
from chromadb.api import ClientAPI
from chromadb.api.models.Collection import Collection


# ---------------------------------------------------------------------------
# Pure-Python BM25 (no external dependency)
# ---------------------------------------------------------------------------

def _bm25_tokenize(text: str) -> List[str]:
    """Tokenise normalised search text into lowercased alphanumeric tokens.

    Keeps Devanagari characters intact (they are already NFC-normalised and
    case-less). Splits on whitespace and punctuation boundaries.
    """
    if not text:
        return []
    # Split on whitespace; strip surrounding punctuation but keep Devanagari
    tokens = []
    for raw in text.split():
        tok = raw.strip(".,;:!?\"'()[]{}-–—/\\|«»""''…•·")
        if tok:
            tokens.append(tok.lower())
    return tokens


class BM25Index:
    """In-memory BM25 index over passage normalised_search_text.

    Built lazily from the provenance database. Safe to call when the passages
    table has zero rows (empty index, hybrid search falls back to dense only).
    """

    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self.passages: List[Dict[str, Any]] = []  # passage_id -> metadata
        self.tokenised: List[List[str]] = []  # per-passage token lists
        self.doc_count = 0
        self.avgdl = 0.0
        self.idf: Dict[str, float] = {}
        self._built = False

    def build(self, passages: List[Dict[str, Any]]) -> None:
        """Build or rebuild the BM25 index from a list of passage dicts.

        Each dict must have: passage_id, normalised_search_text, original_text,
        review_status, source_type, embedding_vector_id, document_id.
        """
        self.passages = passages
        self.tokenised = [_bm25_tokenize(p.get("normalised_search_text", "")) for p in passages]
        self.doc_count = len(passages)
        self.avgdl = (sum(len(t) for t in self.tokenised) / self.doc_count) if self.doc_count else 0.0

        # IDF: log((N - n + 0.5) / (n + 0.5)) + 1  (BM25+ smoothing)
        df: Dict[str, int] = {}
        for tokens in self.tokenised:
            for tok in set(tokens):
                df[tok] = df.get(tok, 0) + 1
        self.idf = {}
        for tok, n in df.items():
            self.idf[tok] = max(
                0.0,
                __import__("math").log((self.doc_count - n + 0.5) / (n + 0.5)) + 1.0,
            )
        self._built = True

    def is_empty(self) -> bool:
        return self.doc_count == 0 or not self._built

    def scores(self, query_tokens: List[str]) -> List[float]:
        """Return BM25 score for each indexed passage against the query."""
        if self.is_empty() or not query_tokens:
            return [0.0] * self.doc_count

        import math as _math

        query_freq: Dict[str, int] = {}
        for tok in query_tokens:
            query_freq[tok] = query_freq.get(tok, 0) + 1

        scores: List[float] = [0.0] * self.doc_count
        for p_idx, tokens in enumerate(self.tokenised):
            if not tokens:
                continue
            dl = len(tokens)
            # term frequencies in this document
            tf: Dict[str, int] = {}
            for tok in tokens:
                tf[tok] = tf.get(tok, 0) + 1
            score = 0.0
            for tok, qf in query_freq.items():
                if tok not in tf:
                    continue
                idf = self.idf.get(tok, 0.0)
                tf_val = tf[tok]
                numerator = tf_val * (self.k1 + 1.0)
                denominator = tf_val + self.k1 * (1.0 - self.b + self.b * dl / max(self.avgdl, 1.0))
                score += idf * (numerator / denominator)
            scores[p_idx] = score
        return scores


# ---------------------------------------------------------------------------
# Review status scoring weights (hybrid rerank)
# ---------------------------------------------------------------------------

REVIEW_STATUS_WEIGHTS: Dict[str, float] = {
    "verified": 1.00,
    "reviewed": 0.92,
    "parsed": 0.80,
    "normalised": 0.78,
    "raw": 0.60,
    "needs_review": 0.45,
    "rejected": 0.10,
}


class ClassicalAyurvedicText(BaseModel):
    """Structured data contract for indexing a canonical Ayurvedic shloka or passage."""

    text: str = Field(
        ...,
        description="The Sanskrit shloka (Devanagari/IAST) and/or English translation",
    )
    source_book: str = Field(
        ...,
        description="Canonical text name, e.g. 'Charaka Samhita', 'Sushruta Samhita', 'Ashtanga Hridaya'",
    )
    chapter: str = Field(
        ...,
        description="Section and Adhyaya identifier, e.g. 'Sutrasthana 27 (Annapanavidhi)'",
    )
    verse_number: str = Field(
        ...,
        description="Shloka/verse citation number, e.g. '225-226'",
    )
    commentary: Optional[str] = Field(
        default=None,
        description="Authoritative traditional commentary (Chakrapani Datta, Dalhana, Arunadatta, Hemadri)",
    )
    category: Optional[str] = Field(
        default=None,
        description="Thematic category, e.g. 'Taila Varga', 'Vata Shamana', 'Dinacharya', 'Viruddha Ahara'",
    )


class VectorStoreService:
    """Manages ChromaDB client lifecycle, embedding computation, and similarity search."""

    COLLECTION_NAME = "classical_samhitas"

    def __init__(self, persist_dir: Optional[str] = None):
        """Initialize persistent ChromaDB client and configure embedding function."""
        self.persist_dir = persist_dir or settings.chroma_persist_directory

        # Ensure persist directory exists
        os.makedirs(self.persist_dir, exist_ok=True)

        # Initialize persistent ChromaDB client
        self.client: ClientAPI = chromadb.PersistentClient(path=self.persist_dir)

        # Configure embedding function (Sentence-Transformers / ONNX MiniLM)
        self.embedding_function = self._get_embedding_function()

        # Initialize collection
        self.collection: Collection = self.client.get_or_create_collection(
            name=self.COLLECTION_NAME,
            embedding_function=self.embedding_function,
            metadata={"hnsw:space": "cosine"},
        )

        # BM25 lexical index (built lazily from provenance passages)
        self._bm25: Optional[BM25Index] = None
        self._bm25_dirty = True

    def _get_embedding_function(self):
        """Initializes Sentence-Transformer or Chroma's default ONNX all-MiniLM-L6-v2."""
        try:
            # Check if sentence_transformers is available
            from chromadb.utils import embedding_functions

            # Use Chroma's built-in ONNX all-MiniLM-L6-v2 which runs efficiently on Windows
            return embedding_functions.DefaultEmbeddingFunction()
        except Exception as exc:
            print(f"[VectorStore] Fallback to default embedding function: {exc}")
            from chromadb.utils.embedding_functions import DefaultEmbeddingFunction

            return DefaultEmbeddingFunction()

    def ingest_classical_texts(
        self, texts: List[Union[ClassicalAyurvedicText, Dict[str, Any]]]
    ) -> int:
        """Ingest structured classical Ayurvedic texts into ChromaDB.

        Args:
            texts: List of ClassicalAyurvedicText instances or equivalent dicts.

        Returns:
            Number of documents indexed.
        """
        if not texts:
            return 0

        documents: List[str] = []
        metadatas: List[Dict[str, Any]] = []
        ids: List[str] = []

        # Group by source_book to create documents
        doc_map: Dict[str, List[Dict]] = {}
        for item in texts:
            if isinstance(item, dict):
                obj = ClassicalAyurvedicText(**item)
            else:
                obj = item

            # Create composite searchable representation
            searchable_content = f"{obj.source_book} {obj.chapter} {obj.verse_number}\n{obj.text}"
            if obj.commentary:
                searchable_content += f"\nCommentary: {obj.commentary}"
            if obj.category:
                searchable_content += f"\nCategory: {obj.category}"

            # Deterministic ID based on source and verse
            raw_id = f"{obj.source_book}_{obj.chapter}_{obj.verse_number}"
            hash_suffix = hashlib.md5(searchable_content.encode("utf-8")).hexdigest()[:6]
            doc_id = f"{raw_id.replace(' ', '_').replace('/', '_')}_{hash_suffix}"

            citation = f"{obj.source_book}, {obj.chapter}, Verse {obj.verse_number}"

            documents.append(searchable_content)
            metadatas.append(
                {
                    "source_book": obj.source_book,
                    "chapter": obj.chapter,
                    "verse_number": obj.verse_number,
                    "citation": citation,
                    "commentary": obj.commentary or "",
                    "category": obj.category or "",
                    "original_text": obj.text,
                }
            )
            ids.append(doc_id)

            # Group for provenance document/passage registration
            source_key = obj.source_book.lower().replace(" ", "_").replace(".", "")
            if source_key not in doc_map:
                doc_map[source_key] = []
            doc_map[source_key].append({
                "obj": obj,
                "doc_id": doc_id,
                "searchable_content": searchable_content,
                "citation": citation,
            })

        # Upsert documents into collection
        self.collection.upsert(
            ids=ids,
            documents=documents,
            metadatas=metadatas,
        )

        # Register in provenance database
        self._register_provenance(doc_map)

        # Refresh BM25 lexical index so hybrid search picks up new passages
        self.refresh_bm25_index()

        return len(ids)

    def _register_provenance(self, doc_map: Dict[str, List[Dict]]) -> None:
        """Register documents and passages in provenance database."""
        try:
            # Lazy import to avoid circular dependency with corpus_loader
            from app.services.corpus_loader import _normalise_search_text

            for source_key, items in doc_map.items():
                # Map source_book to source_id and passage source_type
                source_id_map = {
                    "charaka_samhita": ("charaka_samhita", "classical_text"),
                    "sushruta_samhita": ("sushruta_samhita", "classical_text"),
                    "ashtanga_hridaya": ("ashtanga_hridaya", "classical_text"),
                    "bhavaprakasha_nighantu": ("chakrapani_commentary", "nighantu"),
                }
                resolved_source_id, passage_source_type = source_id_map.get(
                    source_key, ("charaka_samhita", "classical_text")
                )

                # Create document
                doc_id = f"doc_{source_key}_{source_registry.generate_id()}"
                source_registry.create_document(
                    DocumentCreate(
                        document_id=doc_id,
                        source_id=resolved_source_id,
                        corpus_type=source_key,
                        title=items[0]["obj"].source_book,
                        chapter=items[0]["obj"].chapter,
                        verse_range=", ".join(set(i["obj"].verse_number for i in items)),
                        language="sanskrit",
                        chroma_collection=self.COLLECTION_NAME,
                    )
                )

                # Create passages
                passage_ids = []
                for chunk_idx, item in enumerate(items):
                    obj = item["obj"]
                    # NFC normalised search text (original_text preserved untouched)
                    normalised = _normalise_search_text(obj.text)
                    passage_id = f"pass_{doc_id}_{chunk_idx}"
                    passage_ids.append(passage_id)
                    source_registry.create_passage(
                        PassageCreate(
                            passage_id=passage_id,
                            document_id=doc_id,
                            chunk_index=chunk_idx,
                            original_text=obj.text,  # preserved untouched
                            normalised_search_text=normalised,  # NFC normalised
                            sanskrit_text=obj.text,
                            translation_en=None,
                            commentary_text=obj.commentary,
                            verse_number=obj.verse_number,
                            embedding_vector_id=item["doc_id"],
                            chroma_collection=self.COLLECTION_NAME,
                            review_status=source_registry.ReviewStatus.PARSED,
                            source_type=passage_source_type,
                            page_number=None,
                            ocr_engine=None,
                            ocr_confidence=None,
                            parent_passage_id=None,
                            child_passage_ids=None,
                        )
                    )
        except Exception as exc:
            print(f"[VectorStore] Provenance registration failed: {exc}")

    def search_classical_sources(
        self, query: str, top_k: int = 3
    ) -> List[Dict[str, Any]]:
        """Perform semantic search across indexed Samhita shlokas and bhashyas.

        Args:
            query: Clinical concept, herb, or therapeutic query.
            top_k: Number of most relevant passages to retrieve.

        Returns:
            List of structured passage dictionaries with book names, chapters, and citations.
        """
        start_time = time.time()
        count = self.collection.count()
        if count == 0:
            return []

        actual_k = min(top_k, count)
        results = self.collection.query(
            query_texts=[query],
            n_results=actual_k,
        )

        passages: List[Dict[str, Any]] = []

        if not results or not results.get("ids") or not results["ids"][0]:
            # Log empty retrieval
            latency_ms = int((time.time() - start_time) * 1000)
            self._log_retrieval(query, "charaka_samhita", actual_k, passages, latency_ms, passed_threshold=False)
            return passages

        ids = results["ids"][0]
        distances = results.get("distances", [[]])[0] if results.get("distances") else []
        metadatas = results.get("metadatas", [[]])[0] if results.get("metadatas") else []
        docs = results.get("documents", [[]])[0] if results.get("documents") else []

        for idx, doc_id in enumerate(ids):
            meta = metadatas[idx] if idx < len(metadatas) else {}
            dist = distances[idx] if idx < len(distances) else 0.0
            relevance = max(0.0, min(1.0, 1.0 - dist))

            passages.append(
                {
                    "id": doc_id,
                    "source_book": meta.get("source_book", "Classical Samhita"),
                    "chapter": meta.get("chapter", "General"),
                    "verse_number": meta.get("verse_number", ""),
                    "citation": meta.get("citation", ""),
                    "text": meta.get("original_text", docs[idx] if idx < len(docs) else ""),
                    "commentary": meta.get("commentary", ""),
                    "category": meta.get("category", ""),
                    "relevance_score": round(relevance, 3),
                    "distance": round(dist, 4) if dist else 0.0,
                }
            )

        # Log retrieval for provenance
        latency_ms = int((time.time() - start_time) * 1000)
        passed_threshold = any(p.get("relevance_score", 0) >= 0.3 for p in passages)
        self._log_retrieval(query, "charaka_samhita", actual_k, passages, latency_ms, passed_threshold)

        return passages

    def _log_retrieval(self, query: str, source_id: str, top_k: int, passages: List[Dict], latency_ms: int, passed_threshold: bool):
        """Log retrieval to provenance database."""
        try:
            retrieval_id = source_registry.generate_id("retr_")
            results_json = json.dumps([
                {"passage_id": p.get("id"), "score": p.get("relevance_score"), "rank": i+1}
                for i, p in enumerate(passages)
            ])
            source_registry.log_retrieval(
                RetrievalRecordCreate(
                    retrieval_id=retrieval_id,
                    query_text=query,
                    source_id=source_id,
                    chroma_collection=self.COLLECTION_NAME,
                    top_k=top_k,
                    passed_threshold=passed_threshold,
                    results_json=results_json,
                    latency_ms=latency_ms,
                    status=RetrievalStatus.SUCCESS if passed_threshold else RetrievalStatus.PARTIAL,
                )
            )
        except Exception as exc:
            print(f"[VectorStore] Provenance logging failed: {exc}")

    def search_classical_sources_batch(
        self, queries: List[str], top_k: int = 2
    ) -> List[List[Dict[str, Any]]]:
        """Perform batched semantic search across indexed Samhita shlokas.

        Embeds all queries in a single vectorized forward pass for high performance.
        """
        start_time = time.time()
        if not queries:
            return []
        count = self.collection.count()
        if count == 0:
            return [[] for _ in queries]

        actual_k = min(top_k, count)
        results = self.collection.query(
            query_texts=queries,
            n_results=actual_k,
        )
        batch_passages: List[List[Dict[str, Any]]] = []
        if not results or not results.get("ids"):
            # Log empty retrievals for each query
            latency_ms = int((time.time() - start_time) * 1000)
            for query in queries:
                self._log_retrieval(query, "charaka_samhita", actual_k, [], latency_ms, passed_threshold=False)
            return [[] for _ in queries]

        all_ids = results["ids"]
        all_distances = results.get("distances") or [[] for _ in queries]
        all_metadatas = results.get("metadatas") or [[] for _ in queries]
        all_docs = results.get("documents") or [[] for _ in queries]

        for q_idx in range(len(queries)):
            passages: List[Dict[str, Any]] = []
            if q_idx < len(all_ids):
                q_ids = all_ids[q_idx]
                q_dists = all_distances[q_idx] if q_idx < len(all_distances) else []
                q_metas = all_metadatas[q_idx] if q_idx < len(all_metadatas) else []
                q_docs = all_docs[q_idx] if q_idx < len(all_docs) else []

                for idx, doc_id in enumerate(q_ids):
                    meta = q_metas[idx] if idx < len(q_metas) else {}
                    dist = q_dists[idx] if idx < len(q_dists) else 0.0
                    relevance = max(0.0, min(1.0, 1.0 - dist))
                    passages.append(
                        {
                            "id": doc_id,
                            "source_book": meta.get("source_book", "Classical Samhita"),
                            "chapter": meta.get("chapter", "General"),
                            "verse_number": meta.get("verse_number", ""),
                            "citation": meta.get("citation", ""),
                            "text": meta.get("original_text", q_docs[idx] if idx < len(q_docs) else ""),
                            "commentary": meta.get("commentary", ""),
                            "category": meta.get("category", ""),
                            "relevance_score": round(relevance, 3),
                            "distance": round(dist, 4) if dist else 0.0,
                        }
                    )
            batch_passages.append(passages)

        # Log retrievals for provenance
        latency_ms = int((time.time() - start_time) * 1000)
        for q_idx, query in enumerate(queries):
            passages = batch_passages[q_idx] if q_idx < len(batch_passages) else []
            passed_threshold = any(p.get("relevance_score", 0) >= 0.3 for p in passages)
            self._log_retrieval(query, "charaka_samhita", actual_k, passages, latency_ms, passed_threshold)

        return batch_passages

    # ------------------------------------------------------------------
    # BM25 lexical index management
    # ------------------------------------------------------------------

    def refresh_bm25_index(self) -> None:
        """Build (or rebuild) the BM25 index from all passages in provenance.db.

        If provenance has no passages but ChromaDB has documents, syncs ChromaDB
        metadata into provenance passages first so the lexical index is populated.
        Safe to call when both are empty (results in an empty index; hybrid
        search gracefully falls back to dense-only scoring).
        """
        try:
            passages = source_registry.list_all_passages()

            # One-time sync: if provenance is empty but ChromaDB has documents,
            # create provenance passages from ChromaDB metadata.
            if not passages and self.collection.count() > 0:
                print("[VectorStore] Provenance empty — syncing passages from ChromaDB metadata ...")
                all_docs = self.collection.get(include=["metadatas", "documents"])
                ids = all_docs.get("ids", [])
                metadatas = all_docs.get("metadatas", [])
                documents = all_docs.get("documents", [])

                from app.services.corpus_loader import _normalise_search_text

                bm25_passages = []
                for i, doc_id in enumerate(ids):
                    meta = metadatas[i] if i < len(metadatas) else {}
                    doc_text = documents[i] if i < len(documents) else ""
                    original_text = meta.get("original_text", doc_text)
                    normalised = _normalise_search_text(original_text)
                    passage_id = f"pass_sync_{doc_id}"
                    try:
                        source_registry.create_passage(
                            source_registry.PassageCreate(
                                passage_id=passage_id,
                                document_id=f"doc_sync_{meta.get('source_book','unknown').lower().replace(' ','_')}",
                                chunk_index=0,
                                original_text=original_text,
                                normalised_search_text=normalised,
                                sanskrit_text=None,
                                transliteration=None,
                                translation_en=None,
                                commentary_text=meta.get("commentary"),
                                verse_number=meta.get("verse_number", ""),
                                embedding_vector_id=doc_id,
                                chroma_collection=self.COLLECTION_NAME,
                            review_status=ReviewStatus.PARSED,
                                source_type=meta.get("category", "classical_text"),
                                page_number=None,
                                ocr_engine=None,
                                ocr_confidence=None,
                                parent_passage_id=None,
                                child_passage_ids=None,
                                metadata_json=json.dumps({"synced_from_chromadb": True}),
                            )
                        )
                    except Exception:
                        pass  # duplicate or constraint — skip
                    bm25_passages.append({
                        "passage_id": passage_id,
                        "document_id": f"doc_sync_{meta.get('source_book','unknown').lower().replace(' ','_')}",
                        "embedding_vector_id": doc_id,
                        "original_text": original_text,
                        "normalised_search_text": normalised,
                        "review_status": "parsed",
                        "source_type": meta.get("category", "classical_text"),
                    })
                passages = source_registry.list_all_passages()
                self._bm25 = BM25Index()
                self._bm25.build(bm25_passages)
                self._bm25_dirty = False
                print(f"[VectorStore] Synced {len(bm25_passages)} passages from ChromaDB into BM25 index.")
                return

            bm25_passages = [
                {
                    "passage_id": p.passage_id,
                    "document_id": p.document_id,
                    "embedding_vector_id": p.embedding_vector_id,
                    "original_text": p.original_text,
                    "normalised_search_text": p.normalised_search_text,
                    "review_status": p.review_status.value if hasattr(p.review_status, "value") else str(p.review_status),
                    "source_type": p.source_type or "classical_text",
                }
                for p in passages
            ]
            self._bm25 = BM25Index()
            self._bm25.build(bm25_passages)
            self._bm25_dirty = False
        except Exception as exc:
            print(f"[VectorStore] BM25 index build failed: {exc}")
            self._bm25 = BM25Index()
            self._bm25.build([])
            self._bm25_dirty = False
        except Exception as exc:
            print(f"[VectorStore] BM25 index build failed: {exc}")
            self._bm25 = BM25Index()
            self._bm25.build([])
            self._bm25_dirty = False

    # ------------------------------------------------------------------
    # Hybrid search: dense (ChromaDB) + lexical (BM25) with review-status weighting
    # ------------------------------------------------------------------

    def hybrid_search(
        self,
        query: str,
        top_k: int = 3,
        alpha: float = 0.6,
    ) -> List[Dict[str, Any]]:
        """Hybrid retrieval combining dense vector search with BM25 lexical matching.

        Args:
            query: Natural-language query.
            top_k: Number of passages to return.
            alpha: Weight for dense score vs BM25 score (0.0 = pure BM25, 1.0 = pure dense).

        Returns:
            List of passage dicts with ``original_text`` preserved, plus
            ``dense_score``, ``bm25_score``, ``hybrid_score``, and
            ``review_status`` breakdowns. Passages are boosted/deprioritised
            according to ``review_status``.
        """
        start_time = time.time()

        # ---- Dense retrieval via ChromaDB ----
        dense_results = self.search_classical_sources(query, top_k=max(top_k * 3, 10))
        dense_by_id: Dict[str, Dict[str, Any]] = {}
        for p in dense_results:
            dense_by_id[p["id"]] = p

        # ---- BM25 lexical retrieval ----
        if self._bm25_dirty or self._bm25 is None:
            self.refresh_bm25_index()

        query_tokens = _bm25_tokenize(query)
        bm25_scores = self._bm25.scores(query_tokens) if not self._bm25.is_empty() else []

        # Normalise BM25 scores to [0, 1] and keep only top-N candidates
        bm25_by_id: Dict[str, float] = {}
        pid_to_bm25_meta: Dict[str, Dict[str, Any]] = {}
        if bm25_scores:
            max_bm25 = max(bm25_scores) if bm25_scores else 0.0
            scored = [
                (bm25_scores[idx] / max_bm25 if max_bm25 > 0 else 0.0, passage)
                for idx, passage in enumerate(self._bm25.passages)
            ]
            scored.sort(key=lambda x: x[0], reverse=True)
            BM25_TOP_N = 20
            for norm_score, passage in scored[:BM25_TOP_N]:
                if norm_score <= 0:
                    break
                pid = passage["passage_id"]
                bm25_by_id[pid] = norm_score
                pid_to_bm25_meta[pid] = passage

        # ---- Collect candidate passage IDs (union of dense + top BM25) ----
        candidate_ids = set(dense_by_id.keys()) | set(bm25_by_id.keys())

        # Build embedding_vector_id -> metadata lookup (O(1))
        emb_id_to_meta: Dict[str, Dict[str, Any]] = {}
        for passage in pid_to_bm25_meta.values():
            ev_id = passage.get("embedding_vector_id")
            if ev_id:
                emb_id_to_meta[ev_id] = passage

        # ---- Score fusion ----
        fused: List[Dict[str, Any]] = []
        seen_ids: set = set()

        for pid in candidate_ids:
            if pid in seen_ids:
                continue
            seen_ids.add(pid)

            dense_score = 0.0
            bm25_score = 0.0
            passage_meta: Dict[str, Any] = {}
            review_status = "raw"
            source_type = "classical_text"
            original_text = ""
            chroma_id = pid

            if pid in dense_by_id:
                d = dense_by_id[pid]
                dense_score = d.get("relevance_score", 0.0)
                passage_meta = d
                chroma_id = d.get("id", pid)
                original_text = d.get("text", "")
                review_status = d.get("review_status", "raw")
                source_type = d.get("source_type", "classical_text")

            if pid in bm25_by_id:
                bm25_score = bm25_by_id[pid]
                if not passage_meta and pid in pid_to_bm25_meta:
                    bm = pid_to_bm25_meta[pid]
                    passage_meta = bm
                    original_text = bm.get("original_text", original_text)
                    review_status = bm.get("review_status", review_status)
                    source_type = bm.get("source_type", source_type)

            # If we only have BM25 (no dense), try to find the passage by embedding_vector_id
            if not passage_meta and pid in emb_id_to_meta:
                bm = emb_id_to_meta[pid]
                passage_meta = bm
                original_text = bm.get("original_text", original_text)
                review_status = bm.get("review_status", review_status)
                source_type = bm.get("source_type", source_type)

            # Normalise dense score to [0, 1]
            dense_norm = max(0.0, min(1.0, dense_score))

            # Weighted fusion
            hybrid_score = alpha * dense_norm + (1.0 - alpha) * bm25_score

            # Review-status weighting: boost verified, deprioritise needs_review/rejected
            status_weight = REVIEW_STATUS_WEIGHTS.get(review_status, 0.60)
            final_score = hybrid_score * status_weight

            fused.append(
                {
                    "id": chroma_id,
                    "source_book": passage_meta.get("source_book", "Classical Samhita"),
                    "chapter": passage_meta.get("chapter", "General"),
                    "verse_number": passage_meta.get("verse_number", ""),
                    "citation": passage_meta.get("citation", ""),
                    "text": original_text,
                    "commentary": passage_meta.get("commentary", ""),
                    "category": passage_meta.get("category", ""),
                    "dense_score": round(dense_norm, 4),
                    "bm25_score": round(bm25_score, 4),
                    "hybrid_score": round(hybrid_score, 4),
                    "review_status": review_status,
                    "source_type": source_type,
                    "relevance_score": round(final_score, 4),
                    "distance": passage_meta.get("distance", 0.0),
                    "_final_score": final_score,
                }
            )

        # Sort by final score descending
        fused.sort(key=lambda x: x["_final_score"], reverse=True)
        top = fused[:top_k]

        # Clean up internal field
        for p in top:
            p.pop("_final_score", None)

        # Log retrieval for provenance (use hybrid score as relevance)
        latency_ms = int((time.time() - start_time) * 1000)
        passed_threshold = any(p.get("relevance_score", 0) >= 0.3 for p in top)
        try:
            self._log_retrieval(query, "charaka_samhita", len(top), top, latency_ms, passed_threshold)
        except Exception:
            pass

        return top

    # ------------------------------------------------------------------
    # Charaka Samhita full master dataset (merged Sutrasthana v2 + all staged batches)
    # ------------------------------------------------------------------

    def search_charaka_sutrasthana_v2(
        self,
        query: str,
        top_k: int = 5,
    ) -> List[Dict[str, Any]]:
        """Query the merged Charaka Samhita full master SQLite store.

        The store merges ``charaka_sutrasthana_master_v2.db`` (29 Sutra_Sthana
        chapters) with all staged batches (batch_01–batch_09 covering
        Nidana, Vimana, Sharira, Indriya, Chikitsa, Kalpa, Siddhi Sthanas)
        into ``charaka_samhita_master_full.db``.

        Searches ``sanskrit_text``, ``transliteration``, ``english_translation``,
        ``chapter``, and ``topic_heading`` using case-insensitive LIKE matching
        across split query terms (OR matching). Results are scored by field
        priority (chapter > topic_heading > english > transliteration > sanskrit)
        since English coverage is partial while Sanskrit/transliteration coverage
        is near-complete.

        Topic-keyword boost: when topic keywords (dosha, agni, ama, mandagni,
        vata, pitta, kapha, matra, basti, jwara, rasa, snigdha, ushna) appear
        in the query, matching verses receive a score boost. Sthana/chapter name
        cues (e.g. sutrasthana/dinacharya -> Sutra_Sthana, vatavyadhi ->
        Vatavyadhi_Chikitsa, siddhi/basti -> Siddhi_Sthana) also boost matching
        rows so relevant verses rank ahead of unrelated chapters.

        Text fallback: the ``text`` field prefers ``english_translation`` and
        falls back cleanly to ``transliteration`` and ``sanskrit_text`` when
        English is empty (e.g. low-English chapters such as Vatavyadhi_Chikitsa
        or Rasa_Vimana).

        Args:
            query: Search term or phrase (Ayurveda concept, herb, verse fragment).
            top_k: Maximum number of results to return.

        Returns:
            List of passage dicts with verse ID, chapter name, sthana, and
            available text fields (Sanskrit, transliteration, English) for
            citation.
        """
        db_path = settings.charaka_samhita_master_full_db_path
        # Try multiple candidate paths for Docker deployment compatibility:
        # 1. Configured relative path (local dev from backend/app/)
        # 2. /app/data/<filename> (Docker deployment)
        # 3. backend/data/<filename> relative to project root
        candidate_paths = [
            db_path,
            f"/app/data/{os.path.basename(db_path)}",
            os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", os.path.basename(db_path)),
        ]
        resolved_db_path = None
        for p in candidate_paths:
            if os.path.exists(p):
                resolved_db_path = p
                break
        if not resolved_db_path:
            # Fall back to v2.db with same candidate logic
            db_path_v2 = settings.charaka_sutrasthana_v2_db_path
            candidate_paths_v2 = [
                db_path_v2,
                f"/app/data/{os.path.basename(db_path_v2)}",
                os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", os.path.basename(db_path_v2)),
            ]
            for p in candidate_paths_v2:
                if os.path.exists(p):
                    resolved_db_path = p
                    break
        if not resolved_db_path:
            print(f"[VectorStore] Charaka master DB not found in any candidate path; tried: {candidate_paths}")
            return []
        db_path = resolved_db_path

        import sqlite3

        # Topic keywords that trigger boosting when present in the query
        topic_keywords = {
            "dosha", "agni", "ama", "mandagni", "vata", "pitta", "kapha",
            "matra", "basti", "jwara", "rasa", "snigdha", "ushna",
        }

        # Sthana/chapter name cues mapped from explicit/implicit query terms.
        sthana_cues: Dict[str, List[str]] = {
            "Sutra_Sthana": [
                "sutrasthana", "sutra sthana", "daily regimen", "dinacharya",
                "ritucharya", "seasonal regimen", "matrashiteeya", "annapanavidhi",
                "vatakalakaliya", "deerghanjiviteeya", "sankshaririyam",
            ],
            "Chikitsa_Sthana": [
                "chikitsa", "chikitsasthana", "vatavyadhi", "vata vyadhi",
                "jwara chikitsa", "rasayana chikitsa", "fever treatment",
            ],
            "Siddhi_Sthana": [
                "siddhi", "siddhisthana", "basti", "phala basti", "phalamatra",
                "basti siddhi",
            ],
            "Nidana_Sthana": ["nidana", "nidanasthana", "diagnosis"],
            "Vimana_Sthana": ["vimana", "vimanasthana"],
            "Sharira_Sthana": ["sharira", "sharirasthana", "anatomy"],
            "Indriya_Sthana": ["indriya", "indriyasthana", "prognosis"],
            "Kalpa_Sthana": ["kalpa", "kalpasthana"],
        }

        # Detect which sthanas/chapters are cued by the query
        cued_sthanas: set = set()
        cued_chapters: set = set()
        q_lower = query.lower()
        for sthana, cues in sthana_cues.items():
            for cue in cues:
                if cue in q_lower:
                    cued_sthanas.add(sthana)
                    if any(
                        cue in c
                        for c in [
                            "matrashiteeya", "annapanavidhi", "vatakalakaliya",
                            "deerghanjiviteeya", "sankshaririyam", "vatavyadhi",
                            "jwara", "rasayana", "phalamatra", "basti",
                        ]
                    ):
                        cued_chapters.add(cue)

        stop_words = {
            "the", "a", "an", "and", "or", "in", "on", "at", "to", "for", "of", "with",
            "by", "from", "as", "is", "are", "was", "were", "be", "been", "being",
            "have", "has", "had", "do", "does", "did", "will", "would", "could",
            "should", "may", "might", "can", "must", "shall", "not", "no", "yes",
            "this", "that", "it", "its", "they", "them", "their", "he", "she",
            "according", "explain", "role", "charaka", "samhita", "adhyaya",
            "sthana", "chapter", "verse", "text", "what", "describe", "tell",
        }

        raw_terms = re.split(r"[\s,.;:!?()\[\]{}]+", query.lower())
        terms = [t for t in raw_terms if t and len(t) >= 3 and t not in stop_words]
        if not terms:
            terms = [query.lower()]

        # Which topic keywords appear in the query (for boosting)
        query_topic_terms = {t for t in terms if t in topic_keywords}

        # Build WHERE clause: match ANY term in ANY searchable field
        or_clauses = []
        params: List[str] = []
        for term in terms:
            like = f"%{term}%"
            or_clauses.append(
                "(chapter LIKE ? OR topic_heading LIKE ? OR sanskrit_text LIKE ? "
                "OR transliteration LIKE ? OR english_translation LIKE ?)"
            )
            params.extend([like, like, like, like, like])
        where_sql = " OR ".join(or_clauses)

        try:
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT canonical_verse_id, chapter, section_type, topic_heading,
                       verse_number, sanskrit_text, transliteration,
                       english_translation, vimarsha_or_notes, source_url, sthana
                FROM records
                WHERE {where_sql}
                """,
                params,
            ).fetchall()
            conn.close()
        except Exception as exc:
            print(f"[VectorStore] Charaka master query failed: {exc}")
            return []

        results: List[Dict[str, Any]] = []

        for row in rows:
            ch = (row["chapter"] or "").lower()
            th = (row["topic_heading"] or "").lower()
            sa = (row["sanskrit_text"] or "").lower()
            tr = (row["transliteration"] or "").lower()
            en = (row["english_translation"] or "").lower()

            # Score: field-priority weight × number of matching terms
            score = 0
            field_matches: List[str] = []
            matched_terms: set = set()

            for term in terms:
                t = term.lower()
                if t in ch:
                    score += 3
                    field_matches.append("chapter")
                    matched_terms.add(t)
                if t in th:
                    score += 2
                    field_matches.append("topic_heading")
                    matched_terms.add(t)
                if t in en:
                    score += 2
                    field_matches.append("english")
                    matched_terms.add(t)
                if t in tr:
                    score += 1
                    field_matches.append("transliteration")
                    matched_terms.add(t)
                if t in sa:
                    score += 1
                    field_matches.append("sanskrit")
                    matched_terms.add(t)

            if score == 0:
                continue

            # Topic-keyword boost (increased weight)
            topic_boost = 0.0
            if query_topic_terms:
                row_topic_matches = 0
                for tt in query_topic_terms:
                    if tt in ch or tt in th or tt in en or tt in tr or tt in sa:
                        row_topic_matches += 1
                if row_topic_matches > 0:
                    topic_boost = 0.40 * row_topic_matches  # increased from 0.25

            # Sthana/chapter cue boost
            cue_boost = 0.0
            row_sthana = (row["sthana"] or "")
            if cued_sthanas and row_sthana in cued_sthanas:
                cue_boost += 0.30
            if cued_chapters:
                for cc in cued_chapters:
                    if cc in ch:
                        cue_boost += 0.30
                        break

            # Normalize base score
            max_score = len(terms) * 9  # chapter(3)+topic(2)+english(2)+transliteration(1)+sanskrit(1)
            relevance = min(score / max_score, 1.0) if max_score > 0 else 0.0
            relevance = min(relevance + topic_boost + cue_boost, 1.0)

            field_matches = list(dict.fromkeys(field_matches))

            # Build snippet from highest-priority matching field
            snippet = ""
            snippet_field = ""
            field_to_column = {
                "chapter": "chapter",
                "topic_heading": "topic_heading",
                "english": "english_translation",
                "transliteration": "transliteration",
                "sanskrit": "sanskrit_text",
            }
            for field in ["chapter", "topic_heading", "english", "transliteration", "sanskrit"]:
                if field in field_matches:
                    col = field_to_column[field]
                    text = row[col] or ""
                    best_idx = -1
                    best_term = ""
                    for term in terms:
                        idx = text.lower().find(term)
                        if idx >= 0 and (best_idx == -1 or idx < best_idx):
                            best_idx = idx
                            best_term = term
                    if best_idx >= 0:
                        snippet = text[max(0, best_idx - 40): best_idx + 80]
                        snippet_field = field
                        break

            # Text fallback: english -> transliteration -> sanskrit
            text = (row["english_translation"] or "").strip()
            if not text:
                text = (row["transliteration"] or "").strip()
            if not text:
                text = (row["sanskrit_text"] or "").strip()

            results.append(
                {
                    "id": row["canonical_verse_id"],
                    "source_book": "Charaka Samhita",
                    "chapter": row["chapter"] or "",
                    "sthana": row["sthana"] or "",
                    "verse_number": row["verse_number"] or "",
                    "citation": f"Charaka Samhita, {row['chapter']}, {row['canonical_verse_id']}",
                    "text": text,
                    "sanskrit_text": row["sanskrit_text"] or "",
                    "transliteration": row["transliteration"] or "",
                    "english_translation": row["english_translation"] or "",
                    "commentary": row["vimarsha_or_notes"] or "",
                    "category": row["section_type"] or "",
                    "topic_heading": row["topic_heading"] or "",
                    "relevance_score": round(relevance, 3),
                    "field_matches": field_matches,
                    "snippet": snippet,
                    "snippet_field": snippet_field,
                    "source_type": "charaka_samhita_master_full",
                    "matched_terms": sorted(matched_terms),
                    "source_url": row["source_url"] or "",
                }
            )

        results.sort(key=lambda x: -x["relevance_score"])
        return results[:top_k]


# Singleton instance for application-wide reuse.
# Initialized defensively: if ChromaDB/ONNX runtime is unavailable at import
# time (e.g., minimal deploy image), we degrade gracefully rather than
# crashing the entire application startup.
try:
    vector_store = VectorStoreService()
except Exception as _exc:  # noqa: BLE001
    print(f"[VectorStore] Deferred initialization (ChromaDB unavailable at import): {_exc}")
    vector_store = None


def _require_vector_store():
    """Ensure vector_store is available; raise a clear error if not."""
    if vector_store is None:
        raise RuntimeError(
            "VectorStoreService is not available (ChromaDB/ONNX runtime "
            "not initialized). Set MODEL_DOWNLOAD_URL or ensure chromadb "
            "and onnxruntime are installed."
        )
    return vector_store


def search_classical_sources(query: str, top_k: int = 3) -> List[Dict[str, Any]]:
    """Convenience functional interface to search the vector database."""
    return _require_vector_store().search_classical_sources(query=query, top_k=top_k)


def search_classical_sources_batch(
    queries: List[str], top_k: int = 2
) -> List[List[Dict[str, Any]]]:
    """Convenience functional interface for batched vector search."""
    return _require_vector_store().search_classical_sources_batch(queries=queries, top_k=top_k)


def hybrid_search(
    query: str, top_k: int = 3, alpha: float = 0.6
) -> List[Dict[str, Any]]:
    """Convenience functional interface for hybrid dense + BM25 search."""
    return _require_vector_store().hybrid_search(query=query, top_k=top_k, alpha=alpha)


def search_charaka_sutrasthana_v2(query: str, top_k: int = 5) -> List[Dict[str, Any]]:
    """Convenience functional interface to search the Charaka v2 SQLite dataset."""
    return _require_vector_store().search_charaka_sutrasthana_v2(query=query, top_k=top_k)


# Authentic canonical sample dataset representing the Brihat Trayi
AUTHENTIC_SAMHITA_SAMPLES: List[Dict[str, Any]] = [
    {
        "text": "तैलं वातहरं त्वच्यं बल्यं स्निग्धं च पित्तकृत्। कषायं मधुरं तिक्तं सूक्ष्मोष्णं च विपाकतः॥ (Sesame oil alleviates Vata dosha, enhances skin texture and lustre, promotes bodily strength, possesses unctuous qualities, and mildly elevates Pitta. It is astringent, sweet, and bitter in taste, deeply permeating (sukshma), and heating in post-digestive effect.)",
        "source_book": "Charaka Samhita",
        "chapter": "Sutrasthana, Chapter 27 (Annapanavidhi Adhyaya)",
        "verse_number": "225-226",
        "commentary": "Chakrapani Datta in Ayurveda Dipika emphasizes that while Ghrita (ghee) is supreme for pacifying Pitta, Tila Taila is categorically foremost among all unctuous substances (sneha dravyas) for Vata shamana due to its vyavayi (rapidly permeating) and ushna (warming) virya.",
        "category": "Taila Varga / Vata Shamana",
    },
    {
        "text": "न चाभिघाताभिहतं गात्रमभ्यङ्गसेविनः। विकारं भजतेऽत्यर्थं कायायसकरं च यत्॥ (The body of a person accustomed to daily Abhyanga (warm oil massage) does not easily succumb to external traumatic injury or structural displacement, nor is it overwhelmed by physical exhaustion and fatigue from strenuous bodily exertion.)",
        "source_book": "Charaka Samhita",
        "chapter": "Sutrasthana, Chapter 5 (Matrashitiya Adhyaya)",
        "verse_number": "88-89",
        "commentary": "Chakrapani Datta clarifies that regular unction fosters Abhighata-sahatva—the tissue resilience that cushions joints, protects neuro-muscular pathways, and maintains physiological stability against environmental trauma.",
        "category": "Dinacharya / Abhyanga Regimen",
    },
    {
        "text": "वातश्लेष्महरं तैलं लघु सूक्ष्मं विपाके कटु। दीपनं वृष्यमायुष्यं मेधास्मृतिकरं परम्॥ (Tila Taila pacifies Vata and Kapha, is light, subtle, pungent in post-digestive conversion (katu vipaka), kindles digestive agni (deepana), acts as a reproductive tonic (vrishya), prolongs lifespan, and acts as an exceptional promoter of intellect and memory (medha-smriti-karam).)",
        "source_book": "Sushruta Samhita",
        "chapter": "Sutrasthana, Chapter 45 (Dravadravya Vidhi)",
        "verse_number": "112",
        "commentary": "Dalhana in Nibandha Samgraha explains that the sukshma (micro-penetrating) quality of sesame oil allows it to transport therapeutic active principles directly across deep srotas (micro-circulatory channels) into asthi and majja dhatus.",
        "category": "Dravya Guna / Sneha",
    },
    {
        "text": "अभ्यङ्गमाचरेन्नित्यं स जराश्रमवातहा। दृष्टिप्रसादपुष्ट्यायुःस्वप्नसुत्वक्त्वदार्ढ्यकृत्॥ (One should practice oil massage (Abhyanga) regularly every day; it wards off premature aging (jara), relieves exhaustion (shrama) and aggravated Vata, clarifies eyesight, nourishes the body tissues, increases longevity, induces sound sleep, and imparts firm muscle tone and radiant skin.)",
        "source_book": "Ashtanga Hridaya",
        "chapter": "Sutrasthana, Chapter 2 (Dinacharya Adhyaya)",
        "verse_number": "8-9",
        "commentary": "Arunadatta in Sarvanga Sundara notes that daily abhyanga pacifies Vyana and Prana Vata, which govern sensory transmission and neuro-motor coordination, stabilizing somatic tone throughout the circadian cycle.",
        "category": "Dinacharya / Daily Regimen",
    },
    {
        "text": "मत्स्यैस्तु पयोऽभ्यवहरेत्... (Consuming fish together with milk is strongly incompatible (Viruddha Ahara). Both possess opposing potencies (viruddha virya)—fish being intensely heating and milk being cooling—which mutually disrupt metabolism and cause micro-channel blockage (srotorodha).)",
        "source_book": "Charaka Samhita",
        "chapter": "Sutrasthana, Chapter 26 (Atreyabhadrakapyiya Adhyaya)",
        "verse_number": "82-83",
        "commentary": "Chakrapani Datta emphasizes that conflicting viryas trigger Mahavisha-like vascular and cutaneous reactions by vitiating Rakta and Pitta doshas simultaneously.",
        "category": "Viruddha Ahara / Dietary Incompatibilities",
    },
    {
        "text": "अश्वगन्धा कषायोष्णा तिक्ता कट्वी च शुक्रला। मारुते श्लैष्मिके क्षीणे कासे श्वासे क्षये हिता॥ (Ashwagandha is astringent, bitter, and pungent in taste, heating in potency, promotes reproductive tissue (shukrala), and is beneficial in aggravated Vata, Kapha, emaciation (kshaya), cough, dyspnoea, and physical wasting.)",
        "source_book": "Bhavaprakasha Nighantu",
        "chapter": "Haritakyadi Varga",
        "verse_number": "189-190",
        "commentary": "Classical Rasayana treatises describe Ashwagandha as Balya (strength-promoting) and Rasayana (rejuvenative), particularly effective in degenerative conditions of Vata-Vyadhi.",
        "category": "Rasayana / Dravya Guna",
    },
]

