from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, HttpUrl


class ResearchRequest(BaseModel):
    date: date
    title: str = Field(min_length=2, max_length=500)
    force_refresh: bool = False


class Candidate(BaseModel):
    title: str
    summary: str = ""
    url: str = ""
    score: float = 0.0


class Source(BaseModel):
    title: str
    url: HttpUrl
    publisher: str = ""
    published_at: str = ""
    source_type: Literal["primary", "media", "other"] = "other"
    supports: list[str] = Field(default_factory=list)


class Claim(BaseModel):
    id: str
    text: str
    certainty: Literal["confirmed", "reported", "inference", "unverified"]
    source_urls: list[HttpUrl] = Field(default_factory=list)


class ResearchContent(BaseModel):
    one_sentence_summary: str
    event: str
    background: str
    core_mechanism: str
    why_it_matters: str
    potential_impact: str
    controversies_and_uncertainties: str
    video_key_points: list[str]
    timeline: list[str] = Field(default_factory=list)
    claims: list[Claim]
    sources: list[Source]


class TaskView(BaseModel):
    id: str
    status: str
    stage: str
    progress: int
    error: str | None = None
    summary: str | None = None
    markdown_path: str | None = None
    json_path: str | None = None
    candidates: list[Candidate] = Field(default_factory=list)
    reused: bool = False

