from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class DiagnoseRequest(BaseModel):
    message: str = Field(min_length=2, max_length=2000)
    session_id: str | None = Field(default=None, max_length=64)


class DiagnosisReport(BaseModel):
    run_id: str
    session_id: str
    mode: Literal["llm", "rules"]
    device_id: str | None = None
    severity: Literal["normal", "warning", "critical", "unknown"] = "unknown"
    summary: str
    evidence: list[str] = []
    possible_causes: list[str] = []
    suggestions: list[str] = []
    citations: list[dict[str, Any]] = []
    tool_trace: list[dict[str, Any]] = []
    approval_requests: list[dict[str, Any]] = []
    llm_fallback_reason: str | None = None
    llm_provider: Literal["openai", "deepseek"] | None = None
    llm_model: str | None = None


class ApprovalDecision(BaseModel):
    approved: bool
    decided_by: str = Field(default="operator", min_length=1, max_length=80)
    comment: str = Field(default="", max_length=500)


class ReindexRequest(BaseModel):
    use_embeddings: bool = False


class KnowledgeSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    top_k: int = Field(default=4, ge=1, le=10)


class FaultInjectionRequest(BaseModel):
    device_id: str = Field(pattern=r"^device_\d{3}$")
    error_code: Literal["E102", "E103", "E105", "E106"]
