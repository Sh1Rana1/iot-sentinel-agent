from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import desc, select

from app.agent import AgentService, get_agent_service
from app.config import Settings, get_settings
from app.db import session_scope
from app.models import Alert, ApprovalRequest, Device, Incident, SensorReading
from app.repository import (
    IncidentRepository,
    NotificationRepository,
    add_audit_log,
    incident_to_dict,
)


DEFAULT_FAULTS = {
    "device_001": None,
    "device_002": "E102",
    "device_003": "E103",
    "device_004": "E105",
    "device_005": "E106",
}


@dataclass(frozen=True)
class DetectionRule:
    rule_id: str
    title: str
    metric_name: str
    threshold: float | None
    severity: str
    error_code: str
    operator: str

    def matches(self, device: Device, readings: list[SensorReading]) -> bool:
        if self.operator == "offline":
            return device.status == "offline" and all(
                reading.network_latency_ms is None for reading in readings
            )
        values = [getattr(reading, self.metric_name) for reading in readings]
        if any(value is None for value in values):
            return False
        if self.operator == "gte":
            return all(float(value) >= float(self.threshold) for value in values)
        return False


DETECTION_RULES = [
    DetectionRule(
        "temperature_high",
        "设备温度连续过高",
        "temperature_c",
        70.0,
        "critical",
        "E102",
        "gte",
    ),
    DetectionRule(
        "device_offline",
        "设备连续离线",
        "network_latency_ms",
        None,
        "critical",
        "E103",
        "offline",
    ),
    DetectionRule(
        "humidity_high",
        "设备湿度连续过高",
        "humidity_percent",
        80.0,
        "warning",
        "E105",
        "gte",
    ),
    DetectionRule(
        "latency_high",
        "设备网络延迟连续过高",
        "network_latency_ms",
        500.0,
        "warning",
        "E106",
        "gte",
    ),
]


@dataclass(frozen=True)
class RemediationPolicy:
    automatic_action: str
    escalation_action: str


REMEDIATION_POLICIES = {
    "E102": RemediationPolicy("reset_fan_controller", "shutdown_device"),
    "E103": RemediationPolicy("reconnect_mqtt", "restart_device"),
    "E105": RemediationPolicy("activate_ventilation", "restart_device"),
    "E106": RemediationPolicy("reset_network_adapter", "restart_device"),
}


class TelemetrySimulator:
    def tick(self) -> int:
        now = datetime.now(timezone.utc)
        with session_scope() as db:
            devices = list(db.scalars(select(Device).order_by(Device.device_id)).all())
            for device in devices:
                metadata = dict(device.metadata_json or {})
                if "active_fault" not in metadata:
                    metadata["active_fault"] = DEFAULT_FAULTS.get(device.device_id)
                metadata.setdefault("maintenance_mode", False)
                metadata["simulation_tick"] = int(metadata.get("simulation_tick", 0)) + 1
                device.metadata_json = metadata
                self._apply_next_values(device, metadata)
                if device.status != "offline":
                    device.last_seen_at = now
                db.add(
                    SensorReading(
                        device_id=device.device_id,
                        recorded_at=now,
                        temperature_c=device.temperature_c,
                        humidity_percent=device.humidity_percent,
                        fan_rpm=device.fan_rpm,
                        network_latency_ms=device.network_latency_ms,
                        battery_percent=device.battery_percent,
                    )
                )
            return len(devices)

    def inject_fault(self, device_id: str, error_code: str) -> dict[str, Any]:
        code = error_code.strip().upper()
        if code not in REMEDIATION_POLICIES:
            raise ValueError(f"不支持的模拟故障码: {code}")
        with session_scope() as db:
            device = db.get(Device, device_id)
            if not device:
                raise KeyError("设备不存在")
            metadata = dict(device.metadata_json or {})
            metadata.update({"active_fault": code, "maintenance_mode": False})
            device.metadata_json = metadata
            self._apply_next_values(device, metadata)
            add_audit_log(
                db,
                event_type="fault_injected",
                actor="simulator",
                device_id=device_id,
                details={"error_code": code},
            )
            return {"device_id": device_id, "error_code": code, "status": device.status}

    def reset(self) -> int:
        with session_scope() as db:
            devices = list(db.scalars(select(Device)).all())
            for device in devices:
                metadata = dict(device.metadata_json or {})
                metadata.update({"active_fault": None, "maintenance_mode": False})
                device.metadata_json = metadata
                self._apply_healthy_values(device)
            add_audit_log(
                db,
                event_type="simulator_reset",
                actor="operator",
                device_id=None,
                details={"device_count": len(devices)},
            )
            return len(devices)

    def _apply_next_values(self, device: Device, metadata: dict[str, Any]) -> None:
        if metadata.get("maintenance_mode"):
            device.status = "offline"
            device.temperature_c = None
            device.humidity_percent = None
            device.fan_rpm = None
            device.network_latency_ms = None
            return

        fault = metadata.get("active_fault")
        if fault == "E102":
            device.status = "warning"
            device.temperature_c = min(95.0, max(device.temperature_c or 72.0, 72.0) + 0.4)
            device.humidity_percent = 41.0
            device.fan_rpm = 0
            device.network_latency_ms = 40
        elif fault == "E103":
            device.status = "offline"
            device.temperature_c = None
            device.humidity_percent = None
            device.fan_rpm = None
            device.network_latency_ms = None
        elif fault == "E105":
            device.status = "warning"
            device.temperature_c = 27.0
            device.humidity_percent = min(95.0, max(device.humidity_percent or 82.0, 82.0) + 0.3)
            device.fan_rpm = 1320
            device.network_latency_ms = 37
        elif fault == "E106":
            device.status = "degraded"
            device.temperature_c = 39.0
            device.humidity_percent = 50.0
            device.fan_rpm = 1200
            device.network_latency_ms = min(1200, max(device.network_latency_ms or 600, 600) + 15)
        else:
            self._apply_healthy_values(device)

    @staticmethod
    def _apply_healthy_values(device: Device) -> None:
        device.status = "online"
        if device.device_type == "rfid_reader":
            device.temperature_c = None
            device.humidity_percent = None
            device.fan_rpm = None
            device.network_latency_ms = 45
        elif device.device_type == "iot_gateway":
            device.temperature_c = 38.0
            device.humidity_percent = 50.0
            device.fan_rpm = 1200
            device.network_latency_ms = 45
        else:
            device.temperature_c = 25.0
            device.humidity_percent = 48.0
            device.fan_rpm = 1400
            device.network_latency_ms = 35


class ThresholdDetector:
    def __init__(self, settings: Settings):
        self.window_size = max(2, min(settings.detector_window_size, 12))

    def detect(self) -> list[str]:
        created: list[str] = []
        now = datetime.now(timezone.utc)
        with session_scope() as db:
            incidents = IncidentRepository(db)
            notifications = NotificationRepository(db)
            devices = list(db.scalars(select(Device).order_by(Device.device_id)).all())
            for device in devices:
                if (device.metadata_json or {}).get("maintenance_mode"):
                    continue
                readings = list(
                    db.scalars(
                        select(SensorReading)
                        .where(SensorReading.device_id == device.device_id)
                        .order_by(desc(SensorReading.recorded_at))
                        .limit(self.window_size)
                    ).all()
                )
                if len(readings) < self.window_size:
                    continue
                for rule in DETECTION_RULES:
                    if incidents.active_for_rule(device.device_id, rule.rule_id):
                        continue
                    if not rule.matches(device, readings):
                        continue
                    observed = getattr(readings[0], rule.metric_name)
                    incident_id = str(uuid4())
                    incident = Incident(
                        id=incident_id,
                        device_id=device.device_id,
                        rule_id=rule.rule_id,
                        title=rule.title,
                        severity=rule.severity,
                        status="detected",
                        metric_name=rule.metric_name,
                        observed_value=float(observed) if observed is not None else None,
                        threshold_value=rule.threshold,
                        window_size=self.window_size,
                        error_code=rule.error_code,
                        detected_at=now,
                        updated_at=now,
                    )
                    incidents.create(incident)
                    message = self._alert_message(device.device_id, rule, observed)
                    db.add(
                        Alert(
                            device_id=device.device_id,
                            occurred_at=now,
                            level=rule.severity,
                            error_code=rule.error_code,
                            message=message,
                        )
                    )
                    notifications.create(
                        rule.severity,
                        f"检测到 {rule.error_code} · {device.device_id}",
                        message,
                        incident_id,
                    )
                    add_audit_log(
                        db,
                        event_type="incident_detected",
                        actor="threshold_detector",
                        device_id=device.device_id,
                        details={
                            "incident_id": incident_id,
                            "rule_id": rule.rule_id,
                            "window_size": self.window_size,
                            "observed_value": observed,
                        },
                    )
                    created.append(incident_id)
            return created

    def _alert_message(
        self,
        device_id: str,
        rule: DetectionRule,
        observed: float | int | None,
    ) -> str:
        if rule.operator == "offline":
            return f"{device_id} 连续 {self.window_size} 个采样点无网络响应。"
        return (
            f"{device_id} 的 {rule.metric_name} 连续 {self.window_size} 个采样点超过阈值 "
            f"{rule.threshold}，当前值 {observed}。"
        )


class IncidentAutomation:
    def __init__(self, settings: Settings, agent: AgentService):
        self.settings = settings
        self.agent = agent

    def process_pending(self, limit: int = 10) -> int:
        self._process_approval_results()
        processed = 0
        while processed < limit:
            incident_id = self._claim_next_incident()
            if not incident_id:
                break
            self._diagnose_and_remediate(incident_id)
            processed += 1
        return processed

    def _claim_next_incident(self) -> str | None:
        with session_scope() as db:
            incident = IncidentRepository(db).next_detected()
            if not incident:
                return None
            incident.status = "diagnosing"
            incident.diagnosis_started_at = datetime.now(timezone.utc)
            incident.updated_at = incident.diagnosis_started_at
            return incident.id

    def _diagnose_and_remediate(self, incident_id: str) -> None:
        with session_scope() as db:
            incident = IncidentRepository(db).get(incident_id)
            if not incident:
                return
            query = (
                f"自动告警事件 {incident.id}：{incident.device_id} 触发 {incident.error_code}，"
                f"规则为 {incident.title}，连续窗口 {incident.window_size}，"
                f"观测值 {incident.observed_value}，阈值 {incident.threshold_value}。"
                "请自主查询实时状态、历史数据、告警和设备手册，完成诊断；只诊断，不申请操作。"
            )

        try:
            report = self.agent.diagnose(
                query,
                session_id=f"incident:{incident_id}",
                force_rules=not self.settings.monitoring_use_llm,
            )
        except Exception as exc:
            self._mark_failed(incident_id, f"自动诊断失败：{type(exc).__name__}: {exc}")
            return

        now = datetime.now(timezone.utc)
        report_data = report.model_dump(mode="json")
        with session_scope() as db:
            incident = IncidentRepository(db).get(incident_id)
            if not incident:
                return
            incident.diagnosis_run_id = report.run_id
            incident.diagnosis_summary = report.summary
            incident.diagnosis_completed_at = now
            incident.diagnosis_correct = bool(
                incident.error_code
                and incident.error_code.upper() in json.dumps(report_data, ensure_ascii=False).upper()
            )
            incident.status = "remediating"
            incident.updated_at = now
            NotificationRepository(db).create(
                "info",
                f"Agent 已完成诊断 · {incident.device_id}",
                report.summary,
                incident.id,
            )

        self._remediate(incident_id, report.run_id)

    def _remediate(self, incident_id: str, run_id: str) -> None:
        with session_scope() as db:
            incident = IncidentRepository(db).get(incident_id)
            if not incident:
                return
            policy = REMEDIATION_POLICIES.get(incident.error_code or "")
            if not policy:
                self._set_incident_error(incident, "没有匹配的自动修复策略")
                return
            incident.auto_remediation_action = policy.automatic_action
            incident.auto_remediation_attempted = True
            incident.updated_at = datetime.now(timezone.utc)
            device_id = incident.device_id

        result = execute_low_risk_action(policy.automatic_action, device_id, incident_id)
        verification = verify_incident(incident_id)
        if result.get("ok") and verification.get("passed"):
            self._resolve_incident(incident_id, result, verification, automatic=True)
            return

        with session_scope() as db:
            incident = IncidentRepository(db).get(incident_id)
            if not incident:
                return
            incident.auto_remediation_success = False
            incident.remediation_result_json = result
            incident.verification_json = verification
            incident.updated_at = datetime.now(timezone.utc)

        approval_result = self.agent.tools.execute(
            "request_sensitive_action",
            {
                "device_id": device_id,
                "action": policy.escalation_action,
                "reason": (
                    f"事件 {incident_id} 的低风险动作 {policy.automatic_action} 验证失败。"
                    f"验证结果：{verification.get('message')}。申请 {policy.escalation_action}。"
                ),
            },
            run_id,
        )
        approval = approval_result.get("approval") or {}
        with session_scope() as db:
            incident = IncidentRepository(db).get(incident_id)
            if not incident:
                return
            if approval.get("id"):
                incident.status = "pending_approval"
                incident.approval_id = approval["id"]
                incident.updated_at = datetime.now(timezone.utc)
                NotificationRepository(db).create(
                    "warning",
                    f"自动修复失败，等待审批 · {incident.device_id}",
                    f"建议执行 {policy.escalation_action}，审批前不会执行。",
                    incident.id,
                )
            else:
                self._set_incident_error(incident, approval_result.get("error", "无法创建审批"))

    def _process_approval_results(self) -> None:
        with session_scope() as db:
            pending = [incident_to_dict(row) for row in IncidentRepository(db).pending_approval()]
        for incident_data in pending:
            with session_scope() as db:
                approval = db.get(ApprovalRequest, incident_data["approval_id"])
                if not approval or approval.status == "pending":
                    continue
                approval_status = approval.status
                execution_result = approval.execution_result_json or {}

            if approval_status == "approved" and execution_result.get("ok"):
                verification = verify_incident(
                    incident_data["id"],
                    approved_action=execution_result.get("action"),
                )
                if verification.get("passed"):
                    self._resolve_incident(
                        incident_data["id"],
                        execution_result,
                        verification,
                        automatic=False,
                    )
                    continue
            self._mark_failed(
                incident_data["id"],
                f"人工审批结果为 {approval_status}，事件未自动恢复。",
            )

    def _resolve_incident(
        self,
        incident_id: str,
        remediation: dict[str, Any],
        verification: dict[str, Any],
        automatic: bool,
    ) -> None:
        now = datetime.now(timezone.utc)
        with session_scope() as db:
            incident = IncidentRepository(db).get(incident_id)
            if not incident:
                return
            incident.status = "resolved"
            incident.resolved_at = now
            incident.updated_at = now
            incident.remediation_result_json = remediation
            incident.verification_json = verification
            if automatic:
                incident.auto_remediation_success = True
            NotificationRepository(db).create(
                "success",
                f"事件已恢复 · {incident.device_id}",
                verification.get("message", "修复后验证通过。"),
                incident.id,
            )
            add_audit_log(
                db,
                event_type="incident_resolved",
                actor="incident_automation" if automatic else "operator",
                device_id=incident.device_id,
                details={
                    "incident_id": incident.id,
                    "automatic": automatic,
                    "remediation": remediation,
                    "verification": verification,
                },
            )

    def _mark_failed(self, incident_id: str, message: str) -> None:
        with session_scope() as db:
            incident = IncidentRepository(db).get(incident_id)
            if not incident:
                return
            self._set_incident_error(incident, message)
            NotificationRepository(db).create(
                "critical",
                f"事件需要人工处理 · {incident.device_id}",
                message,
                incident.id,
            )
            add_audit_log(
                db,
                event_type="incident_failed",
                actor="incident_automation",
                device_id=incident.device_id,
                details={"incident_id": incident.id, "error": message},
            )

    @staticmethod
    def _set_incident_error(incident: Incident, message: str) -> None:
        incident.status = "failed"
        incident.last_error = message
        incident.updated_at = datetime.now(timezone.utc)


def execute_low_risk_action(action: str, device_id: str, incident_id: str) -> dict[str, Any]:
    allowed = {
        "reset_fan_controller",
        "reconnect_mqtt",
        "activate_ventilation",
        "reset_network_adapter",
    }
    if action not in allowed:
        return {"ok": False, "error": "动作不在低风险白名单中"}

    now = datetime.now(timezone.utc)
    with session_scope() as db:
        device = db.get(Device, device_id)
        if not device:
            return {"ok": False, "error": "设备不存在"}
        metadata = dict(device.metadata_json or {})
        simulated_effect = action != "reset_fan_controller"
        if simulated_effect:
            metadata["active_fault"] = None
            metadata["maintenance_mode"] = False
            device.metadata_json = metadata
            TelemetrySimulator._apply_healthy_values(device)
            db.add(
                SensorReading(
                    device_id=device.device_id,
                    recorded_at=now,
                    temperature_c=device.temperature_c,
                    humidity_percent=device.humidity_percent,
                    fan_rpm=device.fan_rpm,
                    network_latency_ms=device.network_latency_ms,
                    battery_percent=device.battery_percent,
                )
            )
        result = {
            "ok": True,
            "action": action,
            "device_id": device_id,
            "command_status": "completed",
            "simulated_effect": simulated_effect,
            "executed_at": now.isoformat(),
        }
        add_audit_log(
            db,
            event_type="automatic_remediation_executed",
            actor="incident_automation",
            device_id=device_id,
            details={"incident_id": incident_id, "result": result},
        )
        return result


def verify_incident(incident_id: str, approved_action: str | None = None) -> dict[str, Any]:
    with session_scope() as db:
        incident = IncidentRepository(db).get(incident_id)
        if not incident:
            return {"passed": False, "message": "事件不存在"}
        device = db.get(Device, incident.device_id)
        if not device:
            return {"passed": False, "message": "设备不存在"}

        if approved_action == "shutdown_device":
            passed = device.status == "offline" and bool(
                (device.metadata_json or {}).get("maintenance_mode")
            )
        elif incident.rule_id == "temperature_high":
            passed = (
                device.temperature_c is not None
                and device.temperature_c < 70
                and device.fan_rpm is not None
                and device.fan_rpm > 0
            )
        elif incident.rule_id == "device_offline":
            passed = device.status == "online" and device.network_latency_ms is not None
        elif incident.rule_id == "humidity_high":
            passed = device.humidity_percent is not None and device.humidity_percent < 80
        elif incident.rule_id == "latency_high":
            passed = device.network_latency_ms is not None and device.network_latency_ms < 500
        else:
            passed = False

        return {
            "passed": passed,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "device_status": device.status,
            "temperature_c": device.temperature_c,
            "humidity_percent": device.humidity_percent,
            "fan_rpm": device.fan_rpm,
            "network_latency_ms": device.network_latency_ms,
            "message": "修复后指标已恢复正常。" if passed else "修复后指标仍然越界。",
        }


def calculate_operations_metrics() -> dict[str, Any]:
    with session_scope() as db:
        rows = list(db.scalars(select(Incident)).all())
    resolved = [row for row in rows if row.resolved_at]
    diagnosed = [row for row in rows if row.diagnosis_correct is not None]
    attempted = [row for row in rows if row.auto_remediation_attempted]
    successful = [row for row in attempted if row.auto_remediation_success]
    mtta_values = [
        seconds_between(row.detected_at, row.diagnosis_started_at)
        for row in rows
        if row.diagnosis_started_at
    ]
    mttr_values = [seconds_between(row.detected_at, row.resolved_at) for row in resolved]
    return {
        "total_incidents": len(rows),
        "active_incidents": sum(row.status != "resolved" for row in rows),
        "resolved_incidents": len(resolved),
        "mtta_seconds": round(average(mtta_values), 2),
        "mttr_seconds": round(average(mttr_values), 2),
        "diagnosis_accuracy": round(
            sum(bool(row.diagnosis_correct) for row in diagnosed) / len(diagnosed),
            4,
        )
        if diagnosed
        else None,
        "auto_remediation_attempts": len(attempted),
        "auto_remediation_success_rate": round(len(successful) / len(attempted), 4)
        if attempted
        else None,
    }


def seconds_between(start: datetime, end: datetime) -> float:
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return max(0.0, (end - start).total_seconds())


def average(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


class MonitoringRuntime:
    def __init__(self, settings: Settings, agent: AgentService):
        self.settings = settings
        self.simulator = TelemetrySimulator()
        self.detector = ThresholdDetector(settings)
        self.automation = IncidentAutomation(settings, agent)
        self.started_at: datetime | None = None
        self.telemetry_ticks = 0
        self.detector_runs = 0
        self.automation_runs = 0
        self.last_error: str | None = None
        self._tasks: list[asyncio.Task[Any]] = []

    async def start(self) -> None:
        if not self.settings.monitoring_enabled or self._tasks:
            return
        self.started_at = datetime.now(timezone.utc)
        self._tasks = [
            asyncio.create_task(self._telemetry_loop(), name="iot-telemetry-loop"),
            asyncio.create_task(self._automation_loop(), name="iot-incident-loop"),
        ]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def _telemetry_loop(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.run_detection_cycle)
                self.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
            await asyncio.sleep(max(2, self.settings.telemetry_interval_seconds))

    async def _automation_loop(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.run_automation_cycle)
                self.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
            await asyncio.sleep(max(1, self.settings.incident_poll_seconds))

    def run_detection_cycle(self) -> dict[str, Any]:
        generated = self.simulator.tick()
        self.telemetry_ticks += 1
        created = self.detector.detect()
        self.detector_runs += 1
        return {"generated_readings": generated, "created_incident_ids": created}

    def run_automation_cycle(self) -> dict[str, Any]:
        processed = self.automation.process_pending()
        self.automation_runs += 1
        return {"processed_incidents": processed}

    def run_once(self) -> dict[str, Any]:
        return {
            "detection": self.run_detection_cycle(),
            "automation": self.run_automation_cycle(),
        }

    def reset_demo(self) -> dict[str, Any]:
        device_count = self.simulator.reset()
        now = datetime.now(timezone.utc)
        resolved_count = 0
        with session_scope() as db:
            incidents = IncidentRepository(db).list(limit=1000)
            for incident in incidents:
                if incident.status == "resolved":
                    continue
                if incident.approval_id:
                    approval = db.get(ApprovalRequest, incident.approval_id)
                    if approval and approval.status == "pending":
                        approval.status = "rejected"
                        approval.decided_at = now
                        approval.decided_by = "simulator_reset"
                        approval.decision_comment = "演示环境重置，审批自动取消。"
                incident.status = "resolved"
                incident.resolved_at = now
                incident.updated_at = now
                incident.verification_json = {
                    "passed": True,
                    "checked_at": now.isoformat(),
                    "message": "演示环境已由操作员重置。",
                }
                resolved_count += 1
            NotificationRepository(db).create(
                "info",
                "模拟环境已重置",
                f"已恢复 {device_count} 台设备，并关闭 {resolved_count} 个未完成事件。",
            )
        return {"reset_devices": device_count, "closed_incidents": resolved_count}

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.settings.monitoring_enabled,
            "running": bool(self._tasks),
            "monitoring_use_llm": self.settings.monitoring_use_llm,
            "telemetry_interval_seconds": self.settings.telemetry_interval_seconds,
            "detector_window_size": self.detector.window_size,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "telemetry_ticks": self.telemetry_ticks,
            "detector_runs": self.detector_runs,
            "automation_runs": self.automation_runs,
            "last_error": self.last_error,
        }


_runtime: MonitoringRuntime | None = None


def get_monitoring_runtime() -> MonitoringRuntime:
    global _runtime
    if _runtime is None:
        _runtime = MonitoringRuntime(get_settings(), get_agent_service())
    return _runtime
