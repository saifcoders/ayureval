"""Read-only loader for Siddhanta Kosha (162 core Ayurvedic principles)."""
import json, os
from typing import List, Dict, Optional

_DEFAULT_PATH = os.path.join(os.path.dirname(__file__), "data", "siddhanta_kosha.json")

def load_siddhanta_kosha(path: str = _DEFAULT_PATH) -> List[Dict]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            return []
        out = []
        for e in data:
            if not isinstance(e, dict):
                continue
            out.append({
                "name": e.get("name", ""),
                "category": e.get("category", ""),
                "shloka": e.get("shloka", ""),
                "shloka_ref": e.get("shloka_ref", ""),
                "explanation": e.get("explanation", ""),
                "clinical_importance": e.get("clinical_importance", ""),
                "source": "Siddhanta Kosha",
            })
        return out
    except Exception:
        return []

def search_siddhanta_kosha(query: str, entries: Optional[List[Dict]] = None, top_k: int = 5) -> List[Dict]:
    if entries is None:
        entries = load_siddhanta_kosha()
    if not entries or not query:
        return []
    q = query.lower()
    tokens = [t for t in q.split() if len(t) > 2]
    scored = []
    for e in entries:
        hay = (e["name"] + " " + e["category"] + " " + e["explanation"] + " " + e["shloka"]).lower()
        score = 0
        for t in tokens:
            if t in hay:
                score += 1
        # name match bonus
        if any(t in e["name"].lower() for t in tokens):
            score += 3
        if score > 0:
            scored.append((score, e))
    scored.sort(key=lambda x: -x[0])
    return [e for _, e in scored[:top_k]]

_CACHED = None
def get_entries() -> List[Dict]:
    global _CACHED
    if _CACHED is None:
        _CACHED = load_siddhanta_kosha()
    return _CACHED
