from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app.db import session_scope
from app.main import app
from app.models import SensorReading
from app.seed import seed_database


def test_health_and_devices() -> None:
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["agent_mode"] == "rules"

        devices = client.get("/api/v1/devices")
        assert devices.status_code == 200
        assert len(devices.json()["items"]) == 5


def test_agent_diagnoses_fan_failure_with_rag() -> None:
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/diagnoses",
            json={"message": "device_002 温度一直升高，帮我分析原因"},
        )
        assert response.status_code == 200
        report = response.json()
        assert report["device_id"] == "device_002"
        assert report["severity"] == "critical"
        assert any(step["tool"] == "get_sensor_history" for step in report["tool_trace"])
        assert any(step["tool"] == "get_device_alerts" for step in report["tool_trace"])
        assert any("E102" in citation["heading"] for citation in report["citations"])


def test_sensitive_action_requires_and_resumes_approval() -> None:
    with TestClient(app) as client:
        diagnosis = client.post(
            "/api/v1/diagnoses",
            json={"message": "device_003 掉线了，请重启设备"},
        )
        assert diagnosis.status_code == 200
        approvals = diagnosis.json()["approval_requests"]
        assert len(approvals) == 1
        assert approvals[0]["status"] == "pending"

        approval_id = approvals[0]["id"]
        decision = client.post(
            f"/api/v1/approvals/{approval_id}/decision",
            json={"approved": True, "decided_by": "pytest", "comment": "测试批准"},
        )
        assert decision.status_code == 200
        assert decision.json()["status"] == "approved"
        assert decision.json()["execution_result"]["status"] == "restart_completed"

        status = client.get("/api/v1/devices/device_003/status")
        assert status.json()["status"] == "online"


def test_stale_simulation_history_is_refreshed() -> None:
    stale_time = datetime.now(timezone.utc) - timedelta(days=3)
    with TestClient(app):
        with session_scope() as db:
            db.execute(update(SensorReading).values(recorded_at=stale_time))
            db.commit()
            assert seed_database(db) is True
            latest = db.scalar(select(func.max(SensorReading.recorded_at)))

    assert latest is not None
    if latest.tzinfo is None:
        latest = latest.replace(tzinfo=timezone.utc)
    assert latest >= datetime.now(timezone.utc) - timedelta(minutes=2)


def test_event_driven_detection_remediation_and_escalation() -> None:
    scenarios = {
        "device_002": "E102",
        "device_003": "E103",
        "device_004": "E105",
        "device_005": "E106",
    }
    with TestClient(app) as client:
        reset = client.post("/api/v1/simulator/reset")
        assert reset.status_code == 200

        for device_id, error_code in scenarios.items():
            response = client.post(
                "/api/v1/simulator/faults",
                json={"device_id": device_id, "error_code": error_code},
            )
            assert response.status_code == 200

        for _ in range(3):
            cycle = client.post("/api/v1/monitoring/run-once")
            assert cycle.status_code == 200

        incidents = client.get("/api/v1/incidents").json()["items"]
        by_code = {item["error_code"]: item for item in incidents}
        assert {"E102", "E103", "E105", "E106"}.issubset(by_code)
        assert by_code["E102"]["status"] == "pending_approval"
        assert by_code["E103"]["status"] == "resolved"
        assert by_code["E105"]["status"] == "resolved"
        assert by_code["E106"]["status"] == "resolved"
        assert all(by_code[code]["diagnosis_correct"] for code in scenarios.values())

        metrics = client.get("/api/v1/operations/metrics").json()
        assert metrics["auto_remediation_attempts"] >= 4
        assert metrics["auto_remediation_success_rate"] == 0.75
        assert metrics["diagnosis_accuracy"] == 1.0

        approval_id = by_code["E102"]["approval_id"]
        decision = client.post(
            f"/api/v1/approvals/{approval_id}/decision",
            json={
                "approved": True,
                "decided_by": "pytest",
                "comment": "批准高温设备安全停机",
            },
        )
        assert decision.status_code == 200
        client.post("/api/v1/monitoring/run-once")

        incident = client.get(f"/api/v1/incidents/{by_code['E102']['id']}").json()
        assert incident["status"] == "resolved"
        assert incident["verification_json"]["passed"] is True

        notifications = client.get("/api/v1/notifications").json()["items"]
        assert any(item["incident_id"] == incident["id"] for item in notifications)
