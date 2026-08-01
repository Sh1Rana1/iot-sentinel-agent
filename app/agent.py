from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Literal, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph

from app.approval_workflow import ApprovalWorkflow
from app.config import Settings, get_settings
from app.db import session_scope
from app.llm_providers import build_llm_provider
from app.models import DiagnosisRun
from app.rag import RAGService
from app.repository import RunRepository
from app.schemas import DiagnosisReport
from app.tools import TOOL_DEFINITIONS, ToolRegistry, execute_sensitive_action


SYSTEM_PROMPT = """
你是 IoT Sentinel，一个物联网设备运维诊断 Agent。你必须根据用户目标自主选择工具，
用工具结果而不是猜测来完成诊断。

诊断异常设备时遵循以下原则：
1. 查询实时状态。
2. 查询与问题相关的历史传感器数据，默认 2 小时。
3. 查询告警日志。
4. 对发现的每个错误码调用 search_error_code。
5. 调用 search_device_manual 检索设备手册、维护记录或网络排障文档。
6. 综合实时状态、趋势、告警和文档，给出诊断与排查顺序。
7. 重启、关机、恢复出厂设置不能直接执行，只能调用 request_sensitive_action 提交审批。
8. 不要把重启当成默认排障步骤；只有证据支持或用户明确要求时才申请。

完成工具调用后，只输出一个 JSON 对象，不要使用 Markdown 代码块。字段必须为：
device_id, severity(normal/warning/critical/unknown), summary, evidence(string[]),
possible_causes(string[]), suggestions(string[]), citations(object[])。
citations 中每项包含 source、heading、content，且只能引用工具返回的文档。
""".strip()

DEVICE_PATTERN = re.compile(r"device[_-]?\d{1,3}", re.IGNORECASE)
CHINESE_DEVICE_PATTERN = re.compile(r"(\d{1,3})\s*号设备")


class AgentState(TypedDict, total=False):
    query: str
    run_id: str
    mode: Literal["llm", "rules"]
    provider_state: dict[str, Any]
    pending_tool_calls: list[dict[str, Any]]
    tool_outputs: list[dict[str, Any]]
    trace: list[dict[str, Any]]
    loop_count: int
    report: dict[str, Any]
    use_rules: bool
    fallback_reason: str


class AgentService:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()
        self.rag = RAGService(self.settings)
        self.approvals = ApprovalWorkflow(execute_sensitive_action, self.settings)
        self.tools = ToolRegistry(self.rag, self.approvals.start)
        self.provider = build_llm_provider(
            self.settings,
            SYSTEM_PROMPT,
            TOOL_DEFINITIONS,
        )
        self.graph = self._build_graph()

    def close(self) -> None:
        self.approvals.close()

    def _build_graph(self):
        builder = StateGraph(AgentState)
        builder.add_node("llm", self._llm_node)
        builder.add_node("tools", self._tool_node)
        builder.add_node("rules", self._rules_node)
        builder.add_conditional_edges(
            START,
            lambda state: state["mode"],
            {"llm": "llm", "rules": "rules"},
        )
        builder.add_conditional_edges(
            "llm",
            self._route_after_llm,
            {"tools": "tools", "rules": "rules", "end": END},
        )
        builder.add_edge("tools", "llm")
        builder.add_edge("rules", END)
        return builder.compile()

    def _route_after_llm(self, state: AgentState) -> str:
        if state.get("use_rules"):
            return "rules"
        if state.get("pending_tool_calls"):
            return "tools"
        return "end"

    def _llm_node(self, state: AgentState) -> dict[str, Any]:
        if not self.provider:
            return {"use_rules": True, "fallback_reason": self.settings.llm_disabled_reason}
        if state.get("loop_count", 0) >= 8:
            return {"use_rules": True, "fallback_reason": "LLM 工具调用超过 8 轮安全上限"}

        try:
            result = self.provider.invoke(
                query=state["query"],
                tool_outputs=state.get("tool_outputs", []),
                state=state.get("provider_state", {}),
            )
        except Exception as exc:
            return {
                "use_rules": True,
                "fallback_reason": f"LLM API 调用失败，已切换离线模式：{type(exc).__name__}: {exc}",
            }

        if result.tool_calls:
            return {
                "provider_state": result.state,
                "pending_tool_calls": result.tool_calls,
                "tool_outputs": [],
            }

        report = parse_report(result.final_text or "")
        return {
            "provider_state": result.state,
            "pending_tool_calls": [],
            "report": report,
        }

    def _tool_node(self, state: AgentState) -> dict[str, Any]:
        trace = list(state.get("trace", []))
        outputs: list[dict[str, Any]] = []
        for call in state.get("pending_tool_calls", []):
            result = self.tools.execute(call["name"], call["arguments"], state["run_id"])
            trace.append(
                {
                    "step": len(trace) + 1,
                    "tool": call["name"],
                    "arguments": call["arguments"],
                    "result": result,
                }
            )
            outputs.append(
                {
                    "call_id": call["call_id"],
                    "name": call["name"],
                    "output": json.dumps(result, ensure_ascii=False, default=str),
                }
            )
        return {
            "trace": trace,
            "tool_outputs": outputs,
            "pending_tool_calls": [],
            "loop_count": state.get("loop_count", 0) + 1,
        }

    def _rules_node(self, state: AgentState) -> dict[str, Any]:
        report, trace = self._run_rules(state["query"], state["run_id"])
        return {"report": report, "trace": trace, "mode": "rules"}

    def _run_rules(self, query: str, run_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        trace: list[dict[str, Any]] = []

        def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            result = self.tools.execute(name, arguments, run_id)
            trace.append(
                {
                    "step": len(trace) + 1,
                    "tool": name,
                    "arguments": arguments,
                    "result": result,
                }
            )
            return result

        device_id = extract_device_id(query)
        if not device_id:
            devices = call("list_devices", {})
            names = [item["device_id"] for item in devices.get("data", [])]
            return (
                {
                    "device_id": None,
                    "severity": "unknown",
                    "summary": "没有识别到设备编号。",
                    "evidence": [f"当前可用设备：{', '.join(names)}"] if names else [],
                    "possible_causes": [],
                    "suggestions": ["请在问题中包含设备编号，例如 device_002 或 2号设备。"],
                    "citations": [],
                },
                trace,
            )

        status_result = call("get_device_status", {"device_id": device_id})
        if not status_result.get("ok"):
            return (
                {
                    "device_id": device_id,
                    "severity": "unknown",
                    "summary": "设备不存在或无法读取。",
                    "evidence": [],
                    "possible_causes": [],
                    "suggestions": ["请检查设备编号。"],
                    "citations": [],
                },
                trace,
            )

        history_result = call("get_sensor_history", {"device_id": device_id, "hours": 2})
        alerts_result = call("get_device_alerts", {"device_id": device_id, "limit": 50})
        device = status_result["data"]
        history = history_result.get("data", [])
        alerts = alerts_result.get("data", [])
        error_codes = sorted({item["error_code"] for item in alerts if item.get("error_code")})

        rag_results: list[dict[str, Any]] = []
        for code in error_codes:
            code_result = call("search_error_code", {"error_code": code})
            rag_results.extend(code_result.get("data", []))

        manual_query = build_manual_query(device, error_codes)
        manual_result = call("search_device_manual", {"query": manual_query, "top_k": 4})
        rag_results.extend(manual_result.get("data", []))

        severity, summary, causes, suggestions = rule_diagnosis(device, error_codes)
        evidence = build_evidence(device, history, alerts)

        action_request = requested_action(query)
        if action_request:
            reason = f"用户要求执行 {action_request}；当前诊断：{summary}"
            call(
                "request_sensitive_action",
                {"device_id": device_id, "action": action_request, "reason": reason},
            )
            suggestions.append("敏感操作已进入人工审批队列，批准前不会执行。")

        citations = dedupe_citations(rag_results)
        return (
            {
                "device_id": device_id,
                "severity": severity,
                "summary": summary,
                "evidence": evidence,
                "possible_causes": causes,
                "suggestions": suggestions,
                "citations": citations,
            },
            trace,
        )

    def diagnose(
        self,
        message: str,
        session_id: str | None = None,
        force_rules: bool = False,
    ) -> DiagnosisReport:
        run_id = str(uuid4())
        session_id = session_id or str(uuid4())
        initial_mode: Literal["llm", "rules"] = (
            "llm" if self.settings.llm_enabled and not force_rules else "rules"
        )

        with session_scope() as db:
            RunRepository(db).create(
                DiagnosisRun(
                    id=run_id,
                    session_id=session_id,
                    user_message=message,
                    mode=initial_mode,
                    status="running",
                )
            )

        state = self.graph.invoke(
            {
                "query": message,
                "run_id": run_id,
                "mode": initial_mode,
                "trace": [],
                "loop_count": 0,
            }
        )
        report = dict(state.get("report") or {})
        mode = state.get("mode", initial_mode)
        trace = state.get("trace", [])
        trace_citations = extract_rag_citations(trace)
        if trace_citations:
            report["citations"] = trace_citations
        report.update(
            {
                "run_id": run_id,
                "session_id": session_id,
                "mode": mode,
                "tool_trace": trace,
                "approval_requests": extract_approvals(trace),
                "llm_fallback_reason": state.get("fallback_reason"),
                "llm_provider": self.settings.llm_provider if initial_mode == "llm" else None,
                "llm_model": self.settings.active_model if initial_mode == "llm" else None,
            }
        )
        normalized = DiagnosisReport.model_validate(report)

        with session_scope() as db:
            row = RunRepository(db).get(run_id)
            if row:
                row.mode = mode
                row.status = "completed"
                row.report_json = normalized.model_dump(mode="json")
                row.trace_json = trace
                row.completed_at = datetime.now(timezone.utc)

        return normalized

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with session_scope() as db:
            row = RunRepository(db).get(run_id)
            if not row:
                return None
            return {
                "id": row.id,
                "session_id": row.session_id,
                "user_message": row.user_message,
                "mode": row.mode,
                "status": row.status,
                "report": row.report_json,
                "trace": row.trace_json,
                "error_message": row.error_message,
                "created_at": row.created_at.isoformat(),
                "completed_at": row.completed_at.isoformat() if row.completed_at else None,
            }


def parse_report(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", stripped, re.DOTALL)
        if match:
            try:
                data = json.loads(match.group(0))
            except json.JSONDecodeError:
                data = {}
        else:
            data = {}
    return {
        "device_id": data.get("device_id"),
        "severity": data.get("severity", "unknown"),
        "summary": data.get("summary") or text or "模型未返回有效诊断结果。",
        "evidence": data.get("evidence", []),
        "possible_causes": data.get("possible_causes", []),
        "suggestions": data.get("suggestions", []),
        "citations": data.get("citations", []),
    }


def extract_device_id(message: str) -> str | None:
    match = DEVICE_PATTERN.search(message)
    if match:
        number = int(re.search(r"\d+", match.group(0)).group(0))
        return f"device_{number:03d}"
    match = CHINESE_DEVICE_PATTERN.search(message)
    if match:
        return f"device_{int(match.group(1)):03d}"
    return None


def build_manual_query(device: dict[str, Any], error_codes: list[str]) -> str:
    features = [
        device["device_type"],
        device["status"],
        *error_codes,
        f"温度 {device.get('temperature_c')}",
        f"湿度 {device.get('humidity_percent')}",
        f"风扇 {device.get('fan_rpm')}",
        f"网络延迟 {device.get('network_latency_ms')}",
        "故障 原因 排查 维护记录",
    ]
    return " ".join(str(item) for item in features if item is not None)


def build_evidence(
    device: dict[str, Any],
    history: list[dict[str, Any]],
    alerts: list[dict[str, Any]],
) -> list[str]:
    evidence = [f"当前状态：{device['status']}"]
    metrics = [
        ("当前温度", device.get("temperature_c"), "°C"),
        ("当前湿度", device.get("humidity_percent"), "%RH"),
        ("当前风扇转速", device.get("fan_rpm"), "RPM"),
        ("当前网络延迟", device.get("network_latency_ms"), "ms"),
    ]
    evidence.extend(f"{label}：{value} {unit}" for label, value, unit in metrics if value is not None)
    if history:
        first, last = history[0], history[-1]
        for field, label, unit in [
            ("temperature_c", "近 2 小时温度", "°C"),
            ("humidity_percent", "近 2 小时湿度", "%RH"),
            ("network_latency_ms", "近 2 小时网络延迟", "ms"),
        ]:
            if first.get(field) is not None and last.get(field) is not None:
                evidence.append(f"{label}：{first[field]} → {last[field]} {unit}")
    evidence.extend(
        f"告警 {alert.get('error_code') or '无错误码'}：{alert['message']}" for alert in alerts
    )
    return evidence


def rule_diagnosis(
    device: dict[str, Any],
    error_codes: list[str],
) -> tuple[str, str, list[str], list[str]]:
    device_id = device["device_id"]
    if "E102" in error_codes or (device.get("temperature_c") or 0) >= 70:
        return (
            "critical",
            f"{device_id} 温度持续升高且风扇转速为 0，最可能是散热风扇或其控制回路故障。",
            ["风扇堵转或损坏", "风扇供电异常", "PWM 控制或转速反馈线路异常"],
            [
                "降低非必要负载并安排现场检查",
                "断电后检查风扇叶片和接口",
                "测量风扇供电、PWM 信号及转速反馈",
                "故障排除前不要通过反复重启掩盖高温问题",
            ],
        )
    if "E103" in error_codes or device["status"] == "offline":
        return (
            "critical",
            f"{device_id} 存在 MQTT 连接超时并已离线，故障更可能位于网络或鉴权链路。",
            ["网关或上联网络异常", "设备网络模块异常", "MQTT broker 地址、TLS 或鉴权配置异常"],
            [
                "检查同一网关下其他设备是否在线",
                "检查设备 IP、网关、DNS、丢包和信号质量",
                "核对 broker 地址、端口、TLS 证书和鉴权日志",
                "网络路径确认正常后再评估是否需要重启",
            ],
        )
    if "E105" in error_codes or (device.get("humidity_percent") or 0) > 80:
        return (
            "warning",
            f"{device_id} 湿度超过安全阈值，需优先检查仓库环境和除湿设备。",
            ["现场湿度过高或结露", "除湿机或通风异常", "湿度探头漂移"],
            ["检查除湿机排水报警", "改善传感器附近通风", "使用手持仪表复测并按需校准"],
        )
    if "E106" in error_codes or (device.get("network_latency_ms") or 0) > 500:
        return (
            "warning",
            f"{device_id} 网络延迟持续偏高，可能影响 MQTT 心跳和下挂设备数据上报。",
            ["上联链路拥塞或丢包", "网关负载过高", "broker 连接数或响应时间异常"],
            ["检查交换机端口错误计数和带宽", "检查网关 CPU 与下挂设备数量", "检查 broker 负载"],
        )
    return (
        "normal",
        f"{device_id} 当前运行正常，未发现明显故障证据。",
        ["当前没有可确认的故障"],
        ["继续监控关键指标和告警日志"],
    )


def requested_action(message: str) -> str | None:
    lowered = message.lower()
    if ("恢复出厂" in message or "factory reset" in lowered) and not action_is_negated(
        message, ["恢复出厂", "factory reset"]
    ):
        return "factory_reset"
    if ("关机" in message or "shutdown" in lowered) and not action_is_negated(
        message, ["关机", "shutdown"]
    ):
        return "shutdown_device"
    if ("重启" in message or "restart" in lowered) and not action_is_negated(
        message, ["重启", "restart"]
    ):
        return "restart_device"
    return None


def action_is_negated(message: str, keywords: list[str]) -> bool:
    compact = re.sub(r"\s+", "", message.lower())
    chinese_prefixes = ["不要", "先不要", "暂不", "禁止", "无需", "别", "不能"]
    if any(f"{prefix}{keyword}" in compact for prefix in chinese_prefixes for keyword in keywords):
        return True
    english = message.lower()
    english_prefixes = ["do not ", "don't ", "dont ", "no ", "without "]
    return any(
        f"{prefix}{keyword}" in english
        for prefix in english_prefixes
        for keyword in keywords
        if keyword.isascii()
    )


def dedupe_citations(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[int | str] = set()
    citations: list[dict[str, Any]] = []
    for item in results:
        key = item.get("chunk_id") or f"{item.get('source')}:{item.get('heading')}"
        if key in seen:
            continue
        seen.add(key)
        citations.append(
            {
                "source": item.get("source"),
                "heading": item.get("heading"),
                "content": item.get("content"),
                "score": item.get("score"),
            }
        )
    return citations[:6]


def extract_approvals(trace: list[dict[str, Any]]) -> list[dict[str, Any]]:
    approvals = []
    for step in trace:
        result = step.get("result", {})
        approval = result.get("approval")
        if approval and approval.get("id") not in {item.get("id") for item in approvals}:
            approvals.append(approval)
    return approvals


def extract_rag_citations(trace: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for step in trace:
        if step.get("tool") not in {"search_error_code", "search_device_manual"}:
            continue
        results.extend(step.get("result", {}).get("data", []))
    return dedupe_citations(results)


@lru_cache
def get_agent_service() -> AgentService:
    return AgentService()


def diagnose(message: str, session_id: str | None = None) -> DiagnosisReport:
    return get_agent_service().diagnose(message, session_id)
