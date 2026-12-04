from __future__ import annotations

from typing import Optional, TypedDict

from pydantic import BaseModel, Field

from .rules import DEFAULTS

# Fallbacks only. A team's rules file (rules/<team>.yaml) overrides them per run; see nodes.fetch_frs.
# One source of truth: the same defaults the compliance agents use.
FIBONACCI = list(DEFAULTS["story"]["point_scale"])
SPLIT_THRESHOLD = DEFAULTS["story"]["split_threshold"]  # stories above this are split
MAX_INVEST_LOOPS = 2
MAX_SPLIT_LOOPS = 2

REQUIRED_SECTIONS = [
    "Purpose",
    "Scope / Out of scope",
    "Actors / Personas",
    "Functional requirements (with IDs)",
    "Business rules",
    "Non-functional requirements",
    "Assumptions",
    "Dependencies",
]


class Story(BaseModel):
    id: str
    title: str
    persona: str
    want: str = ""
    benefit: str = ""
    acceptance_criteria: list[str] = Field(default_factory=list)  # Given/When/Then
    nfrs: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    frs_ref: str = ""
    depends_on: list[str] = Field(default_factory=list)
    value_score: Optional[int] = None  # 1-10, set during ranking
    rank: Optional[int] = None
    points: Optional[int] = None
    point_rationale: str = ""
    parent_id: Optional[str] = None  # set on vertical-split children
    tasks: list[str] = Field(default_factory=list)  # horizontal split lives here
    invest_issues: list[str] = Field(default_factory=list)
    ready: Optional[bool] = None
    ready_reason: str = ""
    sprint: Optional[int] = None


class AgentState(TypedDict, total=False):
    # inputs
    space: str
    page_title: str
    page_id: str
    velocity: int
    team: str  # selects rules/<team>.yaml
    # loaded from the team rules file in fetch_frs
    split_threshold: int
    point_scale: list[int]
    rules_source: str
    rules_version: str
    audit_path: str  # audit JSON written for this run
    # step 1-2
    frs_text: str
    frs_source: dict
    template_report: dict
    gap_report: str
    # step 3-6
    stories: list[Story]
    invest_loops: int
    split_loops: int
    # step 7
    sprint_plan: list[dict]
    sm_report: str
    # step 8
    approved: bool
    feedback: str
    output_path: str
