from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any


DEVICE_SEEDS: list[dict[str, Any]] = [
    {
        "device_id": "device_001",
        "name": "实验室温湿度传感器 A",
        "device_type": "temperature_humidity_sensor",
        "location": "研发实验室",
        "status": "online",
        "firmware_version": "2.3.1",
        "gateway_id": "gateway_a",
        "temperature_c": 24.8,
        "humidity_percent": 45.0,
        "fan_rpm": 1450,
        "network_latency_ms": 32,
        "battery_percent": 88,
        "metadata_json": {
            "model": "THS-200",
            "ip": "10.10.1.21",
            "active_fault": None,
            "maintenance_mode": False,
        },
    },
    {
        "device_id": "device_002",
        "name": "工厂控制柜传感器 B",
        "device_type": "temperature_humidity_sensor",
        "location": "一号车间控制柜",
        "status": "warning",
        "firmware_version": "2.3.1",
        "gateway_id": "gateway_a",
        "temperature_c": 82.4,
        "humidity_percent": 41.0,
        "fan_rpm": 0,
        "network_latency_ms": 41,
        "battery_percent": 76,
        "metadata_json": {
            "model": "THS-200",
            "ip": "10.10.1.22",
            "active_fault": "E102",
            "maintenance_mode": False,
        },
    },
    {
        "device_id": "device_003",
        "name": "RFID 读写器 C",
        "device_type": "rfid_reader",
        "location": "仓库入口",
        "status": "offline",
        "firmware_version": "4.8.0",
        "gateway_id": "gateway_b",
        "temperature_c": None,
        "humidity_percent": None,
        "fan_rpm": None,
        "network_latency_ms": None,
        "battery_percent": 64,
        "metadata_json": {
            "model": "RFID-X4",
            "ip": "10.10.2.31",
            "active_fault": "E103",
            "maintenance_mode": False,
        },
    },
    {
        "device_id": "device_004",
        "name": "仓库湿度传感器 D",
        "device_type": "temperature_humidity_sensor",
        "location": "原料仓库",
        "status": "warning",
        "firmware_version": "2.2.7",
        "gateway_id": "gateway_b",
        "temperature_c": 27.2,
        "humidity_percent": 88.5,
        "fan_rpm": 1320,
        "network_latency_ms": 37,
        "battery_percent": 91,
        "metadata_json": {
            "model": "THS-200",
            "ip": "10.10.2.24",
            "active_fault": "E105",
            "maintenance_mode": False,
        },
    },
    {
        "device_id": "device_005",
        "name": "边缘网关 E",
        "device_type": "iot_gateway",
        "location": "弱电机房",
        "status": "degraded",
        "firmware_version": "6.1.2",
        "gateway_id": "gateway_c",
        "temperature_c": 39.1,
        "humidity_percent": 50.0,
        "fan_rpm": 1200,
        "network_latency_ms": 780,
        "battery_percent": None,
        "metadata_json": {
            "model": "EDGE-GW8",
            "ip": "10.10.3.1",
            "active_fault": "E106",
            "maintenance_mode": False,
        },
    },
]


ALERT_SEEDS: dict[str, list[dict[str, Any]]] = {
    "device_001": [],
    "device_002": [
        {
            "minutes_ago": 42,
            "level": "warning",
            "error_code": "E102",
            "message": "温度超过 70°C，但散热风扇转速为 0 RPM。",
        },
        {
            "minutes_ago": 18,
            "level": "critical",
            "error_code": "E102",
            "message": "温度持续上升，散热风扇无转速反馈。",
        },
    ],
    "device_003": [
        {
            "minutes_ago": 35,
            "level": "critical",
            "error_code": "E103",
            "message": "最近 30 分钟 MQTT 连接超时 12 次，设备已离线。",
        }
    ],
    "device_004": [
        {
            "minutes_ago": 28,
            "level": "warning",
            "error_code": "E105",
            "message": "环境湿度超过 80% 安全阈值。",
        }
    ],
    "device_005": [
        {
            "minutes_ago": 22,
            "level": "warning",
            "error_code": "E106",
            "message": "上行网络延迟连续 15 分钟高于 500 ms。",
        }
    ],
}


def build_readings(now: datetime | None = None, hours: int = 6) -> list[dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    points = hours * 6 + 1
    rows: list[dict[str, Any]] = []

    for device in DEVICE_SEEDS:
        device_id = device["device_id"]
        for index in range(points):
            recorded_at = now - timedelta(minutes=(points - index - 1) * 10)
            if device_id == "device_002":
                temperature = 52.0 + index * 0.85
                humidity = 41.0
                fan_rpm = 0
                latency = 38 + index % 5
            elif device_id == "device_003":
                temperature = None
                humidity = None
                fan_rpm = None
                latency = None if index > points - 5 else 240 + index * 8
            elif device_id == "device_004":
                temperature = 26.8 + (index % 4) * 0.2
                humidity = 68.0 + index * 0.57
                fan_rpm = 1320
                latency = 35 + index % 4
            elif device_id == "device_005":
                temperature = 38.0 + (index % 4) * 0.4
                humidity = 50.0
                fan_rpm = 1200
                latency = 280 + index * 14
            else:
                temperature = 24.1 + (index % 5) * 0.15
                humidity = 44.5 + (index % 4) * 0.2
                fan_rpm = 1450 + (index % 3) * 10
                latency = 29 + index % 5

            rows.append(
                {
                    "device_id": device_id,
                    "recorded_at": recorded_at,
                    "temperature_c": round(temperature, 1) if temperature is not None else None,
                    "humidity_percent": round(humidity, 1) if humidity is not None else None,
                    "fan_rpm": fan_rpm,
                    "network_latency_ms": latency,
                    "battery_percent": device["battery_percent"],
                }
            )
    return rows
