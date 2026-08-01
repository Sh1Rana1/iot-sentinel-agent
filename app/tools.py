from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable
from uuid import uuid4

from sqlalchemy import select

from app.db import session_scope
from app.models import ApprovalRequest, Device
from app.rag import RAGService
from app.repository import ApprovalRepository, DeviceRepository, add_audit_log


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "name": "list_devices",
        "description": "列出所有 IoT 设备及其当前概览。用户未指定设备时先调用。",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "type": "function",
        "name": "get_device_status",
        "description": "查询一台设备的实时状态、关键传感器读数、固件、网关和最后在线时间。",
        "parameters": {
            "type": "object",
            "properties": {"device_id": {"type": "string", "description": "例如 device_002"}},
            "required": ["device_id"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "get_sensor_history",
        "description": "查询过去若干小时的温度、湿度、风扇转速和网络延迟，用于判断趋势。",
        "parameters": {
            "type": "object",
            "properties": {
                "device_id": {"type": "string"},
                "hours": {"type": "integer", "minimum": 1, "maximum": 24},
            },
            "required": ["device_id", "hours"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "get_device_alerts",
        "description": "查询设备告警日志并发现错误码。诊断异常设备时必须调用。",
        "parameters": {
            "type": "object",
            "properties": {
                "device_id": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["device_id", "limit"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "search_error_code",
        "description": "通过 RAG 检索设备文档中的错误码含义和排查步骤。",
        "parameters": {
            "type": "object",
            "properties": {"error_code": {"type": "string", "description": "例如 E102"}},
            "required": ["error_code"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "search_device_manual",
        "description": "通过 RAG 检索设备手册、维护记录、网络排障指南和安全规范。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "top_k": {"type": "integer", "minimum": 1, "maximum": 8},
            },
            "required": ["query", "top_k"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "request_sensitive_action",
        "description": (
            "申请重启、关机或恢复出厂设置。该工具只创建人工审批，不会直接执行操作。"
            "仅在确有必要或用户明确要求操作时调用。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "device_id": {"type": "string"},
                "action": {
                    "type": "string",
                    "enum": ["restart_device", "shutdown_device", "factory_reset"],
                },
                "reason": {"type": "string"},
            },
            "required": ["device_id", "action", "reason"],
            "additionalProperties": False,
        },
    },
]


ApprovalStarter = Callable[[ApprovalRequest], dict[str, Any]]


class ToolRegistry:
    def __init__(
        self,
        rag: RAGService | None = None,
        approval_starter: ApprovalStarter | None = None,
    ):
        self.rag = rag or RAGService()
        self.approval_starter = approval_starter

    def execute(self, name: str, arguments: dict[str, Any], run_id: str) -> dict[str, Any]:
        handlers = {
            "list_devices": self._list_devices,
            "get_device_status": self._get_device_status,
            "get_sensor_history": self._get_sensor_history,
            "get_device_alerts": self._get_device_alerts,
            "search_error_code": self._search_error_code,
            "search_device_manual": self._search_device_manual,
            "request_sensitive_action": self._request_sensitive_action,
        }
        handler = handlers.get(name)
        if not handler:
            return {"ok": False, "error": f"Unknown tool: {name}"}
        try:
            return handler(run_id=run_id, **arguments)
        except TypeError as exc:
            return {"ok": False, "error": f"Invalid arguments for {name}: {exc}"}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def _list_devices(self, run_id: str) -> dict[str, Any]:
        with session_scope() as db:
            return {"ok": True, "data": DeviceRepository(db).list_devices()}

    def _get_device_status(self, device_id: str, run_id: str) -> dict[str, Any]:
        with session_scope() as db:
            data = DeviceRepository(db).get_status(normalize_device_id(device_id))
            return {"ok": bool(data), "data": data, "error": None if data else "设备不存在"}

    def _get_sensor_history(self, device_id: str, hours: int, run_id: str) -> dict[str, Any]:
        device_id = normalize_device_id(device_id)
        with session_scope() as db:
            repository = DeviceRepository(db)
            if not repository.get_status(device_id):
                return {"ok": False, "error": "设备不存在"}
            return {"ok": True, "data": repository.get_history(device_id, hours)}

    def _get_device_alerts(self, device_id: str, limit: int, run_id: str) -> dict[str, Any]:
        device_id = normalize_device_id(device_id)
        with session_scope() as db:
            repository = DeviceRepository(db)
            if not repository.get_status(device_id):
                return {"ok": False, "error": "设备不存在"}
            return {"ok": True, "data": repository.get_alerts(device_id, limit)}

    def _search_error_code(self, error_code: str, run_id: str) -> dict[str, Any]:
        code = error_code.strip().upper()
        with session_scope() as db:
            results = self.rag.search(db, f"{code} 错误码 含义 原因 排查", top_k=3)
            return {"ok": bool(results), "query": code, "data": results}

    def _search_device_manual(self, query: str, top_k: int, run_id: str) -> dict[str, Any]:
        with session_scope() as db:
            results = self.rag.search(db, query, top_k=top_k)
            return {"ok": bool(results), "query": query, "data": results}

    def _request_sensitive_action(
        self,
        device_id: str,
        action: str,
        reason: str,
        run_id: str,
    ) -> dict[str, Any]:
        device_id = normalize_device_id(device_id)
        allowed_actions = {"restart_device", "shutdown_device", "factory_reset"}
        if action not in allowed_actions:
            return {"ok": False, "error": f"不支持的敏感操作: {action}"}

        with session_scope() as db:
            device = DeviceRepository(db).get_status(device_id)
            if not device:
                return {"ok": False, "error": "设备不存在"}

            existing = db.scalar(
                select(ApprovalRequest).where(
                    ApprovalRequest.run_id == run_id,
                    ApprovalRequest.device_id == device_id,
                    ApprovalRequest.action == action,
                    ApprovalRequest.status == "pending",
                )
            )
            if existing:
                return {"ok": True, "requires_approval": True, "approval": approval_to_dict(existing)}

            risk_level = action_risk(action, device["device_type"])
            approval_id = str(uuid4())
            approval = ApprovalRequest(
                id=approval_id,
                run_id=run_id,
                thread_id=f"approval:{approval_id}",
                device_id=device_id,
                action=action,
                arguments_json={},
                risk_level=risk_level,
                reason=reason,
                status="pending",
            )
            ApprovalRepository(db).create(approval)
            add_audit_log(
                db,
                event_type="approval_requested",
                actor="agent",
                device_id=device_id,
                details={"approval_id": approval_id, "action": action, "reason": reason},
            )
            db.commit()

        if self.approval_starter:
            self.approval_starter(approval)
        return {"ok": True, "requires_approval": True, "approval": approval_to_dict(approval)}


def normalize_device_id(device_id: str) -> str:
    value = device_id.strip().lower().replace("-", "_")
    if value.startswith("device") and "_" not in value:
        value = value.replace("device", "device_", 1)
    if value.isdigit():
        value = f"device_{int(value):03d}"
    return value


def action_risk(action: str, device_type: str) -> str:
    if action == "factory_reset":
        return "critical"
    if action == "shutdown_device" or device_type == "iot_gateway":
        return "high"
    return "medium"


def approval_to_dict(row: ApprovalRequest) -> dict[str, Any]:
    return {
        "id": row.id,
        "run_id": row.run_id,
        "thread_id": row.thread_id,
        "device_id": row.device_id,
        "action": row.action,
        "arguments": row.arguments_json,
        "risk_level": row.risk_level,
        "reason": row.reason,
        "status": row.status,
        "requested_at": row.requested_at.isoformat() if row.requested_at else None,
        "decided_at": row.decided_at.isoformat() if row.decided_at else None,
        "decided_by": row.decided_by,
        "decision_comment": row.decision_comment,
        "execution_result": row.execution_result_json,
    }


def execute_sensitive_action(
    action: str,
    device_id: str,
    arguments: dict[str, Any],
    actor: str,
) -> dict[str, Any]:
    with session_scope() as db:
        repository = DeviceRepository(db)
        device = repository.get_status(device_id)
        if not device:
            return {"ok": False, "error": "设备不存在"}

        if action == "restart_device":
            updated = repository.update_status(device_id, "online")
            row = db.get(Device, device_id)
            if row:
                metadata = dict(row.metadata_json or {})
                metadata["maintenance_mode"] = False
                row.metadata_json = metadata
            result = {
                "ok": True,
                "action": action,
                "device_id": device_id,
                "status": "restart_completed",
                "device_status": updated["status"] if updated else None,
                "executed_at": datetime.now(timezone.utc).isoformat(),
            }
        elif action == "shutdown_device":
            updated = repository.update_status(device_id, "offline")
            row = db.get(Device, device_id)
            if row:
                metadata = dict(row.metadata_json or {})
                metadata["active_fault"] = None
                metadata["maintenance_mode"] = True
                row.metadata_json = metadata
            result = {
                "ok": True,
                "action": action,
                "device_id": device_id,
                "status": "shutdown_completed",
                "device_status": updated["status"] if updated else None,
                "executed_at": datetime.now(timezone.utc).isoformat(),
            }
        elif action == "factory_reset":
            updated = repository.update_status(device_id, "online")
            row = db.get(Device, device_id)
            if row:
                metadata = dict(row.metadata_json or {})
                metadata["active_fault"] = None
                metadata["maintenance_mode"] = False
                row.metadata_json = metadata
            result = {
                "ok": True,
                "action": action,
                "device_id": device_id,
                "status": "factory_reset_simulated",
                "device_status": updated["status"] if updated else None,
                "executed_at": datetime.now(timezone.utc).isoformat(),
            }
        else:
            return {"ok": False, "error": f"不支持的操作: {action}"}

        add_audit_log(
            db,
            event_type="sensitive_action_executed",
            actor=actor,
            device_id=device_id,
            details={"action": action, "arguments": arguments, "result": result},
        )
        return result
