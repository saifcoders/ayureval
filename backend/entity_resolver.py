"""
Ayurveda Entity Resolver — Phase 1 of the Ayurveda AI architecture upgrade.

Loads data/ayurveda_entities.json and provides:
  - Word-boundary entity matching (herbs, formulations, concepts/vyadhi)
  - Intent detection (single_herb, formulation, comparison, procedure, physiology,
    vyadhi, chikitsa_branch, general_ayurveda)
  - Synonym expansion for NIIMH shloka lookup (Sanskrit / Devanagari / IAST / English)
  - ChromaDB boost terms and negative traps for downstream retrieval reranking

Read-only: does NOT modify niimh_nighantu.db or ChromaDB.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
_BACKEND_DIR = Path(__file__).resolve().parent
_ENTITIES_PATH = _BACKEND_DIR.parent / "data" / "ayurveda_entities.json"


@dataclass
class EntityResolution:
    """Structured result of entity resolution for a user query."""

    intent: str = "general_ayurveda"
    allow_dravyaguna_properties: bool = False
    matched_herbs: List[str] = field(default_factory=list)
    matched_formulations: List[str] = field(default_factory=list)
    matched_concepts: List[str] = field(default_factory=list)
    niimh_search_terms: List[str] = field(default_factory=list)
    chroma_boost_terms: List[str] = field(default_factory=list)
    negative_traps: List[str] = field(default_factory=list)


class AyurvedaEntityResolver:
    """Resolves Ayurvedic entities and intent from user queries.

    Uses word-boundary matching to avoid false substring matches.
    """

    def __init__(self, entities_path: Optional[Path] = None) -> None:
        """Load the entity database from JSON.

        Args:
            entities_path: Optional override path to ayurveda_entities.json.
        """
        self._path = entities_path or _ENTITIES_PATH
        self._data: Dict[str, Any] = {}
        self._load()

    def _load(self) -> None:
        """Safely load and validate the entity JSON."""
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                self._data = json.load(f)
        except FileNotFoundError:
            print(f"[EntityResolver] WARNING: {self._path} not found. Using empty registry.")
            self._data = {"herbs": {}, "formulations": {}, "concepts_and_vyadhi": {}}
        except json.JSONDecodeError as exc:
            print(f"[EntityResolver] WARNING: Invalid JSON in {self._path}: {exc}")
            self._data = {"herbs": {}, "formulations": {}, "concepts_and_vyadhi": {}}

    def resolve(self, query: str) -> EntityResolution:
        """Resolve entities and intent from a user query.

        Args:
            query: The user's question or claim text.

        Returns:
            EntityResolution with intent, matched entities, search terms, and traps.
        """
        if not query or not query.strip():
            return EntityResolution()

        q_lower = query.lower().strip()
        result = EntityResolution()

        # Match herbs
        herbs = self._data.get("herbs", {})
        for name, info in herbs.items():
            if self._entity_in_query(name, info, q_lower):
                result.matched_herbs.append(name)
                result.allow_dravyaguna_properties = True
                result.niimh_search_terms.extend(self._all_aliases(info))
                result.chroma_boost_terms.extend(self._all_aliases(info))
                result.negative_traps.extend(info.get("negative_traps", []))

        # Match formulations
        formulations = self._data.get("formulations", {})
        for name, info in formulations.items():
            if self._entity_in_query(name, info, q_lower):
                result.matched_formulations.append(name)
                result.allow_dravyaguna_properties = True
                result.niimh_search_terms.extend(self._all_aliases(info))
                result.chroma_boost_terms.extend(self._all_aliases(info))
                result.negative_traps.extend(info.get("negative_traps", []))

        # Match concepts/vyadhi
        concepts = self._data.get("concepts_and_vyadhi", {})
        for name, info in concepts.items():
            if self._entity_in_query(name, info, q_lower):
                result.matched_concepts.append(name)
                # Concepts do NOT allow dravyaguna properties
                result.niimh_search_terms.extend(self._all_aliases(info))
                result.negative_traps.extend(info.get("negative_traps", []))

        # Detect intent
        result.intent = self._detect_intent(q_lower, result)

        # Deduplicate
        result.niimh_search_terms = list(dict.fromkeys(result.niimh_search_terms))
        result.chroma_boost_terms = list(dict.fromkeys(result.chroma_boost_terms))
        result.negative_traps = list(dict.fromkeys(result.negative_traps))

        return result

    def _entity_in_query(self, name: str, info: Dict[str, Any], q_lower: str) -> bool:
        """Check if an entity (by any alias) appears in the query using word boundaries."""
        aliases = self._all_aliases(info)
        for alias in aliases:
            pattern = r"\b" + re.escape(alias.lower()) + r"\b"
            if re.search(pattern, q_lower):
                return True
        return False

    def _all_aliases(self, info: Dict[str, Any]) -> List[str]:
        """Collect all aliases from an entity's alias dict."""
        aliases: List[str] = []
        alias_dict = info.get("aliases", {})
        for _lang, values in alias_dict.items():
            if isinstance(values, list):
                aliases.extend(values)
            elif isinstance(values, str):
                aliases.append(values)
        # Also include canonical name
        canonical = info.get("canonical_name", "")
        if canonical and canonical not in aliases:
            aliases.append(canonical)
        return aliases

    def _detect_intent(self, q_lower: str, result: EntityResolution) -> str:
        """Detect the intent of the query based on matched entities and keywords."""
        # Comparison: multiple entities matched
        total_matches = len(result.matched_herbs) + len(result.matched_formulations) + len(result.matched_concepts)
        if total_matches >= 2:
            return "comparison"

        # Single herb
        if len(result.matched_herbs) == 1 and not result.matched_formulations:
            return "single_herb"

        # Formulation
        if result.matched_formulations:
            return "formulation"

        # Concept-based intents
        if result.matched_concepts:
            for c in result.matched_concepts:
                cat = self._data.get("concepts_and_vyadhi", {}).get(c, {}).get("category", "")
                if cat == "procedure":
                    return "procedure"
                if cat == "physiology":
                    return "physiology"
                if cat == "vyadhi":
                    return "vyadhi"
                if cat == "chikitsa_branch":
                    return "chikitsa_branch"

        return "general_ayurveda"

    def get_entity_info(self, name: str) -> Optional[Dict[str, Any]]:
        """Get full entity info by canonical name.

        Args:
            name: Canonical entity name.

        Returns:
            Entity info dict or None if not found.
        """
        for category in ("herbs", "formulations", "concepts_and_vyadhi"):
            entities = self._data.get(category, {})
            if name in entities:
                return entities[name]
        return None