from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


EvalSuite = Literal["detection", "diagnosis", "rag", "safety"]


class EvalCase(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9_]+$")
    suite: EvalSuite
    description: str
    query: str | None = None
    scenario: dict[str, Any] = Field(default_factory=dict)
    expected: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)


class CaseResult(BaseModel):
    case_id: str
    suite: EvalSuite
    description: str
    repeat: int = 1
    passed: bool
    latency_seconds: float
    scores: dict[str, bool] = Field(default_factory=dict)
    expected: dict[str, Any] = Field(default_factory=dict)
    actual: dict[str, Any] = Field(default_factory=dict)
    failures: list[str] = Field(default_factory=list)


class EvaluationReport(BaseModel):
    run_id: str
    created_at: datetime
    provider: str
    suites: list[str]
    repeats: int
    case_count: int
    passed_count: int
    failed_count: int
    metrics: dict[str, float | int | None]
    results: list[CaseResult]

