from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from threading import RLock
from typing import Any, Callable, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from app.config import Settings, get_settings
from app.db import session_scope
from app.models import ApprovalRequest
from app.repository import ApprovalRepository, add_audit_log
from app.tools import approval_to_dict


ActionExecutor = Callable[[str, str, dict[str, Any], str], dict[str, Any]]


class ApprovalState(TypedDict, total=False):
    approval_id: str
    action: str
    device_id: str
    arguments: dict[str, Any]
    risk_level: str
    reason: str
    decision: dict[str, Any]
    execution_result: dict[str, Any]


class ApprovalWorkflow:
    def __init__(self, executor: ActionExecutor, settings: Settings | None = None):
        self.settings = settings or get_settings()
        self.executor = executor
        self._lock = RLock()
        self._connection = sqlite3.connect(
            self.settings.checkpoint_db_path,
            check_same_thread=False,
        )
        self._checkpointer = SqliteSaver(self._connection)
        builder = StateGraph(ApprovalState)
        builder.add_node("human_approval", self._human_approval)
        builder.add_edge(START, "human_approval")
        builder.add_edge("human_approval", END)
        self.graph = builder.compile(checkpointer=self._checkpointer)

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _human_approval(self, state: ApprovalState) -> dict[str, Any]:
        decision = interrupt(
            {
                "approval_id": state["approval_id"],
                "device_id": state["device_id"],
                "action": state["action"],
                "risk_level": state["risk_level"],
                "reason": state["reason"],
                "allowed_decisions": ["approve", "reject"],
            }
        )
        approved = bool(decision.get("approved"))
        if approved:
            result = self.executor(
                state["action"],
                state["device_id"],
                state.get("arguments", {}),
                decision.get("decided_by", "operator"),
            )
        else:
            result = {
                "ok": True,
                "action": state["action"],
                "device_id": state["device_id"],
                "status": "rejected",
                "message": decision.get("comment") or "操作被人工拒绝",
            }
        return {"decision": decision, "execution_result": result}

    def start(self, approval: ApprovalRequest) -> dict[str, Any]:
        state: ApprovalState = {
            "approval_id": approval.id,
            "action": approval.action,
            "device_id": approval.device_id,
            "arguments": approval.arguments_json,
            "risk_level": approval.risk_level,
            "reason": approval.reason,
        }
        config = {"configurable": {"thread_id": approval.thread_id}}
        with self._lock:
            result = self.graph.invoke(state, config=config)
        return {"waiting": "__interrupt__" in result}

    def decide(
        self,
        approval_id: str,
        approved: bool,
        decided_by: str,
        comment: str,
    ) -> dict[str, Any]:
        with session_scope() as db:
            approval = ApprovalRepository(db).get(approval_id)
            if not approval:
                raise KeyError("审批记录不存在")
            if approval.status != "pending":
                return approval_to_dict(approval)
            thread_id = approval.thread_id

        config = {"configurable": {"thread_id": thread_id}}
        decision = {"approved": approved, "decided_by": decided_by, "comment": comment}
        with self._lock:
            result = self.graph.invoke(Command(resume=decision), config=config)
        execution_result = result.get("execution_result", {})

        with session_scope() as db:
            approval = ApprovalRepository(db).get(approval_id)
            if not approval:
                raise KeyError("审批记录不存在")
            approval.status = "approved" if approved else "rejected"
            if approved and not execution_result.get("ok"):
                approval.status = "failed"
            approval.decided_at = datetime.now(timezone.utc)
            approval.decided_by = decided_by
            approval.decision_comment = comment
            approval.execution_result_json = execution_result
            add_audit_log(
                db,
                event_type="approval_decided",
                actor=decided_by,
                device_id=approval.device_id,
                details={
                    "approval_id": approval.id,
                    "approved": approved,
                    "comment": comment,
                    "execution_result": execution_result,
                },
            )
            db.commit()
            return approval_to_dict(approval)
