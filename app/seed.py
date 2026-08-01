from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import Alert, Device, SensorReading
from app.seed_data import ALERT_SEEDS, DEVICE_SEEDS, build_readings


def seed_database(db: Session) -> bool:
    existing = db.scalar(select(func.count()).select_from(Device)) or 0
    now = datetime.now(timezone.utc)

    if not existing:
        for item in DEVICE_SEEDS:
            db.add(Device(**item, last_seen_at=now))
        db.flush()
    elif not simulation_data_is_stale(db, now):
        return False
    else:
        db.execute(delete(SensorReading))
        db.execute(delete(Alert))

    for row in build_readings(now):
        db.add(SensorReading(**row))

    for device_id, alerts in ALERT_SEEDS.items():
        for item in alerts:
            db.add(
                Alert(
                    device_id=device_id,
                    occurred_at=now - timedelta(minutes=item["minutes_ago"]),
                    level=item["level"],
                    error_code=item["error_code"],
                    message=item["message"],
                )
            )

    db.commit()
    return True


def simulation_data_is_stale(db: Session, now: datetime) -> bool:
    latest = db.scalar(select(func.max(SensorReading.recorded_at)))
    if latest is None:
        return True
    if latest.tzinfo is None:
        latest = latest.replace(tzinfo=timezone.utc)
    return latest < now - timedelta(minutes=20)
