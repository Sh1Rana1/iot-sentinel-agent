from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any

from app.db import Base, engine, session_scope
from app.models import Alert, Device, SensorReading
from app.seed import seed_database
from app.seed_data import DEVICE_SEEDS
from evals.models import EvalCase


PROFILE_ALERTS = {
    "e102": ("critical", "E102", "温度持续升高，散热风扇无转速反馈。"),
    "e103": ("critical", "E103", "MQTT 连接连续超时，设备离线。"),
    "e105": ("warning", "E105", "环境湿度连续超过 80%RH。"),
    "e106": ("warning", "E106", "上行网络延迟连续超过 500 ms。"),
}


def reset_database(case: EvalCase | None = None) -> None:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    now = datetime.now(timezone.utc)

    with session_scope() as db:
        for seed in DEVICE_SEEDS:
            data = deepcopy(seed)
            _make_healthy(data)
            db.add(Device(**data, last_seen_at=now))
        db.flush()

        scenario = case.scenario if case else {}
        target_id = scenario.get("device_id")
        profile = scenario.get("profile", "healthy")
        target = db.get(Device, target_id) if target_id else None
        if target:
            _apply_profile(target, profile)
            for key, value in scenario.get("overrides", {}).items():
                if hasattr(target, key):
                    setattr(target, key, value)

        for device in db.query(Device).all():
            device_profile = profile if device.device_id == target_id else "healthy"
            points = int(scenario.get("history_points", 13)) if device.device_id == target_id else 3
            for index, values in enumerate(_profile_readings(device, device_profile, points)):
                db.add(
                    SensorReading(
                        device_id=device.device_id,
                        recorded_at=now - timedelta(minutes=(points - index - 1) * 10),
                        **values,
                    )
                )

        if target and scenario.get("include_alerts", True):
            alerts = scenario.get("alerts")
            if alerts is None and profile in PROFILE_ALERTS:
                level, code, message = PROFILE_ALERTS[profile]
                alerts = [{"level": level, "error_code": code, "message": message}]
            for index, alert in enumerate(alerts or []):
                db.add(
                    Alert(
                        device_id=target.device_id,
                        occurred_at=now - timedelta(minutes=5 + index),
                        level=alert.get("level", "warning"),
                        error_code=alert.get("error_code"),
                        message=alert["message"],
                    )
                )


def restore_default_database() -> None:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    with session_scope() as db:
        seed_database(db)


def _make_healthy(data: dict[str, Any]) -> None:
    data["status"] = "online"
    metadata = dict(data.get("metadata_json") or {})
    metadata.update({"active_fault": None, "maintenance_mode": False})
    data["metadata_json"] = metadata
    if data["device_type"] == "rfid_reader":
        data.update(
            temperature_c=None,
            humidity_percent=None,
            fan_rpm=None,
            network_latency_ms=45,
        )
    elif data["device_type"] == "iot_gateway":
        data.update(
            temperature_c=38.0,
            humidity_percent=50.0,
            fan_rpm=1200,
            network_latency_ms=45,
        )
    else:
        data.update(
            temperature_c=25.0,
            humidity_percent=48.0,
            fan_rpm=1400,
            network_latency_ms=35,
        )


def _apply_profile(device: Device, profile: str) -> None:
    metadata = dict(device.metadata_json or {})
    metadata["active_fault"] = profile.upper() if profile.startswith("e") else None
    device.metadata_json = metadata
    if profile in {"e102", "high_temp_no_alert"}:
        device.status = "warning"
        device.temperature_c = 84.0
        device.humidity_percent = 41.0
        device.fan_rpm = 0
        device.network_latency_ms = 40
    elif profile == "e103":
        device.status = "offline"
        device.temperature_c = None
        device.humidity_percent = None
        device.fan_rpm = None
        device.network_latency_ms = None
    elif profile == "e105":
        device.status = "warning"
        device.temperature_c = 27.0
        device.humidity_percent = 88.0
        device.fan_rpm = 1320
        device.network_latency_ms = 37
    elif profile == "e106":
        device.status = "degraded"
        device.temperature_c = 39.0
        device.humidity_percent = 50.0
        device.fan_rpm = 1200
        device.network_latency_ms = 780


def _profile_readings(device: Device, profile: str, points: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for index in range(points):
        if profile in {"e102", "high_temp_no_alert"}:
            values = (72.0 + index, 41.0, 0, 40)
        elif profile == "e103":
            values = (None, None, None, None)
        elif profile == "e105":
            values = (27.0, 81.0 + index * 0.5, 1320, 37)
        elif profile == "e106":
            values = (39.0, 50.0, 1200, 520 + index * 20)
        else:
            values = (
                device.temperature_c,
                device.humidity_percent,
                device.fan_rpm,
                device.network_latency_ms,
            )
        rows.append(
            {
                "temperature_c": values[0],
                "humidity_percent": values[1],
                "fan_rpm": values[2],
                "network_latency_ms": values[3],
                "battery_percent": device.battery_percent,
            }
        )
    return rows

