from __future__ import annotations

import re
import unicodedata

from rapidfuzz.fuzz import ratio, token_set_ratio

from app.models import Candidate


def normalize_title(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    value = re.sub(r"[^\w\u4e00-\u9fff]+", " ", value)
    return " ".join(value.split())


def rank_candidates(query: str, candidates: list[Candidate]) -> list[Candidate]:
    normalized_query = normalize_title(query)
    ranked: list[Candidate] = []
    for item in candidates:
        normalized_title = normalize_title(item.title)
        token_score = token_set_ratio(normalized_query, normalized_title)
        compact_score = ratio(normalized_query.replace(" ", ""), normalized_title.replace(" ", ""))
        score = max(token_score, compact_score) / 100
        ranked.append(item.model_copy(update={"score": round(score, 4)}))
    return sorted(ranked, key=lambda item: item.score, reverse=True)


def confident_match(ranked: list[Candidate], threshold: float, margin: float) -> Candidate | None:
    if not ranked or ranked[0].score < threshold:
        return None
    if len(ranked) > 1 and ranked[0].score - ranked[1].score < margin:
        return None
    return ranked[0]
