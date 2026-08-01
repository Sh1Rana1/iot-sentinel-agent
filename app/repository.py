from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.models import (
    Alert,
    ApprovalRequest,
    AuditLog,
    Device,
    DiagnosisRun,
    Incident,
    Notification,
    SensorReading,
)


ACTIVE_INCIDENT_STATUSES = {
    "detected",
    "diagnosing",
    "remediating",
    "pending_approval",
    "failed",
}


def model_to_dict(model: Any, fields: list[str]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for field in fields:
        value = getattr(model, field)
        result[field] = value.isoformat() if isinstance(value, datetime) else value
    return result


class DeviceRepository:
    device_fields = [
        "device_id",
        "name",
        "device_type",
        "location",
        "status",
        "firmware_version",
        "gateway_id",
        "temperature_c",
        "humidity_percent",
        "fan_rpm",
        "network_latency_ms",
        "battery_percent",
        "last_seen_at",
        "metadata_json",
    ]

    def __init__(self, db: Session):
        self.db = db

    def list_devices(self) -> list[dict[str, Any]]:
        rows = self.db.scalars(select(Device).order_by(Device.device_id)).all()
        return [model_to_dict(row, self.device_fields) for row in rows]

    def get_status(self, device_id: str) -> dict[str, Any] | None:
        row = self.db.get(Device, device_id)
        return model_to_dict(row, self.device_fields) if row else None

    def get_history(self, device_id: str, hours: int) -> list[dict[str, Any]]:
        since = datetime.now(timezone.utc) - timedelta(hours=max(1, min(hours, 24)))
        statement = (
            select(SensorReading)
            .where(SensorReading.device_id == device_id, SensorReading.recorded_at >= since)
            .order_by(SensorReading.recorded_at)
        )
        fields = [
            "recorded_at",
            "temperature_c",
            "humidity_percent",
            "fan_rpm",
            "network_latency_ms",
            "battery_percent",
        ]
        return [model_to_dict(row, fields) for row in self.db.scalars(statement).all()]

    def get_alerts(self, device_id: str, limit: int = 50) -> list[dict[str, Any]]:
        statement = (
            select(Alert)
            .where(Alert.device_id == device_id)
            .order_by(desc(Alert.occurred_at))
            .limit(max(1, min(limit, 100)))
        )
        fields = ["id", "device_id", "occurred_at", "level", "error_code", "message", "acknowledged"]
        return [model_to_dict(row, fields) for row in self.db.scalars(statement).all()]

    def update_status(self, device_id: str, status: str) -> dict[str, Any] | None:
        row = self.db.get(Device, device_id)
        if not row:
            return None
        row.status = status
        row.last_seen_at = datetime.now(timezone.utc)
        self.db.flush()
        return model_to_dict(row, self.device_fields)


class RunRepository:
    def __init__(self, db: Session):
        self.db = db

    def create(self, run: DiagnosisRun) -> None:
        self.db.add(run)
        self.db.flush()

    def get(self, run_id: str) -> DiagnosisRun | None:
        return self.db.get(DiagnosisRun, run_id)

    def recent(self, limit: int = 20) -> list[DiagnosisRun]:
        statement = select(DiagnosisRun).order_by(desc(DiagnosisRun.created_at)).limit(limit)
        return list(self.db.scalars(statement).all())


class ApprovalRepository:
    def __init__(self, db: Session):
        self.db = db

    def create(self, approval: ApprovalRequest) -> None:
        self.db.add(approval)
        self.db.flush()

    def get(self, approval_id: str) -> ApprovalRequest | None:
        return self.db.get(ApprovalRequest, approval_id)

    def list(self, status: str | None = None, limit: int = 50) -> list[ApprovalRequest]:
        statement = select(ApprovalRequest)
        if status:
            statement = statement.where(ApprovalRequest.status == status)
        statement = statement.order_by(desc(ApprovalRequest.requested_at)).limit(limit)
        return list(self.db.scalars(statement).all())


class IncidentRepository:
    def __init__(self, db: Session):
        self.db = db

    def create(self, incident: Incident) -> None:
        self.db.add(incident)
        self.db.flush()

    def get(self, incident_id: str) -> Incident | None:
        return self.db.get(Incident, incident_id)

    def active_for_rule(self, device_id: str, rule_id: str) -> Incident | None:
        statement = select(Incident).where(
            Incident.device_id == device_id,
            Incident.rule_id == rule_id,
            Incident.status.in_(ACTIVE_INCIDENT_STATUSES),
        )
        return self.db.scalar(statement)

    def next_detected(self) -> Incident | None:
        statement = (
            select(Incident)
            .where(Incident.status == "detected")
            .order_by(Incident.detected_at)
            .limit(1)
        )
        return self.db.scalar(statement)

    def pending_approval(self) -> list[Incident]:
        statement = (
            select(Incident)
            .where(Incident.status == "pending_approval")
            .order_by(Incident.detected_at)
        )
        return list(self.db.scalars(statement).all())

    def list(self, status: str | None = None, limit: int = 100) -> list[Incident]:
        statement = select(Incident)
        if status:
            statement = statement.where(Incident.status == status)
        statement = statement.order_by(desc(Incident.detected_at)).limit(limit)
        return list(self.db.scalars(statement).all())


class NotificationRepository:
    def __init__(self, db: Session):
        self.db = db

    def create(
        self,
        level: str,
        title: str,
        message: str,
        incident_id: str | None = None,
    ) -> Notification:
        row = Notification(
            incident_id=incident_id,
            level=level,
            title=title,
            message=message,
        )
        self.db.add(row)
        self.db.flush()
        return row

    def list(self, after_id: int | None = None, limit: int = 50) -> list[Notification]:
        statement = select(Notification)
        if after_id is not None:
            statement = statement.where(Notification.id > after_id)
        statement = statement.order_by(desc(Notification.id)).limit(limit)
        return list(self.db.scalars(statement).all())

    def mark_read(self, notification_id: int) -> Notification | None:
        row = self.db.get(Notification, notification_id)
        if row:
            row.is_read = True
            self.db.flush()
        return row


def add_audit_log(
    db: Session,
    event_type: str,
    actor: str,
    device_id: str | None,
    details: dict[str, Any],
) -> None:
    db.add(
        AuditLog(
            event_type=event_type,
            actor=actor,
            device_id=device_id,
            details_json=details,
        )
    )


def incident_to_dict(row: Incident) -> dict[str, Any]:
    fields = [
        "id",
        "device_id",
        "rule_id",
        "title",
        "severity",
        "status",
        "metric_name",
        "observed_value",
        "threshold_value",
        "window_size",
        "error_code",
        "detected_at",
        "diagnosis_started_at",
        "diagnosis_completed_at",
        "resolved_at",
        "updated_at",
        "diagnosis_run_id",
        "diagnosis_summary",
        "diagnosis_correct",
        "auto_remediation_action",
        "auto_remediation_attempted",
        "auto_remediation_success",
        "remediation_result_json",
        "verification_json",
        "approval_id",
        "last_error",
    ]
    return model_to_dict(row, fields)


def notification_to_dict(row: Notification) -> dict[str, Any]:
    return model_to_dict(
        row,
        ["id", "incident_id", "level", "title", "message", "is_read", "created_at"],
    )
