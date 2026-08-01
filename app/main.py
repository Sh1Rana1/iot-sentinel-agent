from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.agent import get_agent_service
from app.config import get_settings
from app.db import get_db, init_db, session_scope
from app.monitoring import calculate_operations_metrics, get_monitoring_runtime
from app.rag import RAGService
from app.repository import (
    ApprovalRepository,
    DeviceRepository,
    IncidentRepository,
    NotificationRepository,
    incident_to_dict,
    notification_to_dict,
)
from app.schemas import (
    ApprovalDecision,
    DiagnoseRequest,
    DiagnosisReport,
    FaultInjectionRequest,
    KnowledgeSearchRequest,
    ReindexRequest,
)
from app.seed import seed_database
from app.tools import approval_to_dict


settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    with session_scope() as db:
        seed_database(db)
        RAGService(settings).ensure_index(db)
    get_agent_service()
    monitoring = get_monitoring_runtime()
    await monitoring.start()
    try:
        yield
    finally:
        await monitoring.stop()


app = FastAPI(
    title=settings.app_name,
    description="IoT 设备状态查询、告警分析、RAG 手册检索、多步诊断与人工审批 API。",
    version=settings.app_version,
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
def root() -> dict[str, Any]:
    return {
        "name": settings.app_name,
        "version": settings.app_version,
        "docs": "/docs",
        "health": "/health",
        "api_prefix": "/api/v1",
    }


@app.get("/health")
def health(db: Session = Depends(get_db)) -> dict[str, Any]:
    db.execute(text("SELECT 1"))
    return {
        "status": "ok",
        "database": "connected",
        "agent_mode": "llm" if settings.llm_enabled else "rules",
        "llm_provider": settings.llm_provider,
        "model": settings.active_model if settings.llm_enabled else None,
        "rag_provider": settings.rag_provider,
        "monitoring": get_monitoring_runtime().status(),
    }


@app.get("/api/v1/devices")
def list_devices(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"items": DeviceRepository(db).list_devices()}


@app.get("/api/v1/devices/{device_id}/status")
def device_status(device_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    device = DeviceRepository(db).get_status(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="设备不存在")
    return device


@app.get("/api/v1/devices/{device_id}/history")
def sensor_history(
    device_id: str,
    hours: int = Query(default=2, ge=1, le=24),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    repository = DeviceRepository(db)
    if not repository.get_status(device_id):
        raise HTTPException(status_code=404, detail="设备不存在")
    return {"device_id": device_id, "hours": hours, "items": repository.get_history(device_id, hours)}


@app.get("/api/v1/devices/{device_id}/alerts")
def device_alerts(
    device_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    repository = DeviceRepository(db)
    if not repository.get_status(device_id):
        raise HTTPException(status_code=404, detail="设备不存在")
    return {"device_id": device_id, "items": repository.get_alerts(device_id, limit)}


@app.post("/api/v1/diagnoses", response_model=DiagnosisReport)
def diagnose_device(request: DiagnoseRequest) -> DiagnosisReport:
    return get_agent_service().diagnose(request.message, request.session_id)


@app.get("/api/v1/diagnoses/{run_id}")
def get_diagnosis(run_id: str) -> dict[str, Any]:
    result = get_agent_service().get_run(run_id)
    if not result:
        raise HTTPException(status_code=404, detail="诊断记录不存在")
    return result


@app.get("/api/v1/approvals")
def list_approvals(
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    rows = ApprovalRepository(db).list(status=status, limit=limit)
    return {"items": [approval_to_dict(row) for row in rows]}


@app.post("/api/v1/approvals/{approval_id}/decision")
def decide_approval(approval_id: str, decision: ApprovalDecision) -> dict[str, Any]:
    try:
        return get_agent_service().approvals.decide(
            approval_id=approval_id,
            approved=decision.approved,
            decided_by=decision.decided_by,
            comment=decision.comment,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=409, detail=f"审批工作流无法恢复：{exc}") from exc


@app.get("/api/v1/incidents")
def list_incidents(
    status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    rows = IncidentRepository(db).list(status=status, limit=limit)
    return {"items": [incident_to_dict(row) for row in rows]}


@app.get("/api/v1/incidents/{incident_id}")
def get_incident(incident_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    row = IncidentRepository(db).get(incident_id)
    if not row:
        raise HTTPException(status_code=404, detail="事件不存在")
    return incident_to_dict(row)


@app.get("/api/v1/notifications")
def list_notifications(
    after_id: int | None = Query(default=None, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    rows = NotificationRepository(db).list(after_id=after_id, limit=limit)
    return {"items": [notification_to_dict(row) for row in rows]}


@app.post("/api/v1/notifications/{notification_id}/read")
def mark_notification_read(
    notification_id: int,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    row = NotificationRepository(db).mark_read(notification_id)
    if not row:
        raise HTTPException(status_code=404, detail="通知不存在")
    db.commit()
    return notification_to_dict(row)


@app.get("/api/v1/operations/metrics")
def operations_metrics() -> dict[str, Any]:
    return calculate_operations_metrics()


@app.get("/api/v1/monitoring/status")
def monitoring_status() -> dict[str, Any]:
    return get_monitoring_runtime().status()


@app.post("/api/v1/monitoring/run-once")
def run_monitoring_once() -> dict[str, Any]:
    return get_monitoring_runtime().run_once()


@app.post("/api/v1/simulator/faults")
def inject_simulator_fault(request: FaultInjectionRequest) -> dict[str, Any]:
    runtime = get_monitoring_runtime()
    try:
        result = runtime.simulator.inject_fault(request.device_id, request.error_code)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    cycle = runtime.run_detection_cycle()
    return {"fault": result, "detection": cycle}


@app.post("/api/v1/simulator/reset")
def reset_simulator() -> dict[str, Any]:
    return get_monitoring_runtime().reset_demo()


@app.post("/api/v1/knowledge/search")
def search_knowledge(
    request: KnowledgeSearchRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return {
        "query": request.query,
        "items": RAGService(settings).search(db, request.query, request.top_k),
    }


@app.post("/api/v1/knowledge/reindex")
def reindex_knowledge(
    request: ReindexRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if request.use_embeddings and not settings.openai_api_key.strip():
        raise HTTPException(status_code=400, detail="使用 OpenAI Embeddings 前需配置 OPENAI_API_KEY")
    return RAGService(settings).index_documents(db, use_embeddings=request.use_embeddings)


# Short aliases retained for users of the original MVP.
@app.post("/diagnose", response_model=DiagnosisReport, include_in_schema=False)
def diagnose_alias(request: DiagnoseRequest) -> DiagnosisReport:
    return diagnose_device(request)
