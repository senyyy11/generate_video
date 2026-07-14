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


class ResearchMarkdownUpdate(BaseModel):
    markdown: str = Field(min_length=1, max_length=200_000)


class TaskView(BaseModel):
    id: str
    requested_date: str = ""
    requested_title: str = ""
    version: int = 1
    status: str
    stage: str
    progress: int
    error: str | None = None
    summary: str | None = None
    markdown_path: str | None = None
    json_path: str | None = None
    candidates: list[Candidate] = Field(default_factory=list)
    reused: bool = False
    workflow_stage: str = "research"
    video_status: str = "not_started"
    video_progress: int = 0
    video_error: str | None = None
    video_plan_path: str | None = None
    video_script_mode: str | None = None
    video_path: str | None = None
    updated_at: str = ""


class EditableScene(BaseModel):
    index: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=100)
    purpose: str = Field(min_length=1, max_length=300)
    narration: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    duration: int = Field(default=8, ge=4, le=12)


class ScenePlanUpdate(BaseModel):
    scenes: list[EditableScene] = Field(min_length=7, max_length=30)


class VideoGenerationRequest(BaseModel):
    mode: Literal["full", "concise"]


class CleanupRequest(BaseModel):
    candidate_ids: list[str] = Field(min_length=1, max_length=200)
