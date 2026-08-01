from __future__ import annotations

import os
from typing import Any
from uuid import uuid4

import requests
import streamlit as st


API_BASE_URL = os.getenv("API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
REQUEST_TIMEOUT = 90

st.set_page_config(page_title="IoT Sentinel", page_icon="I", layout="wide")
st.markdown(
    """
    <style>
    .block-container { padding-top: 1.4rem; max-width: 1480px; }
    [data-testid="stMetric"] {
        border: 1px solid #d7dde5;
        border-radius: 6px;
        padding: 12px 14px;
        background: #ffffff;
    }
    .status-online { color: #137a43; font-weight: 650; }
    .status-warning, .status-degraded { color: #a15c00; font-weight: 650; }
    .status-offline { color: #b42318; font-weight: 650; }
    .trace-label { font-family: monospace; color: #344054; }
    </style>
    """,
    unsafe_allow_html=True,
)


def api_request(method: str, path: str, **kwargs) -> Any:
    response = requests.request(
        method,
        f"{API_BASE_URL}{path}",
        timeout=REQUEST_TIMEOUT,
        **kwargs,
    )
    response.raise_for_status()
    return response.json()


def api_available() -> tuple[bool, dict[str, Any]]:
    try:
        return True, api_request("GET", "/health")
    except requests.RequestException as exc:
        return False, {"error": str(exc)}


def severity_label(value: str) -> str:
    return {
        "normal": "正常",
        "warning": "警告",
        "critical": "严重",
        "unknown": "未知",
    }.get(value, value)


def incident_status_label(value: str) -> str:
    return {
        "detected": "已发现",
        "diagnosing": "诊断中",
        "remediating": "修复中",
        "pending_approval": "等待审批",
        "resolved": "已恢复",
        "failed": "需人工处理",
    }.get(value, value)


def device_status_label(value: str) -> str:
    return {
        "online": "在线正常",
        "warning": "告警",
        "degraded": "性能降级",
        "offline": "离线",
    }.get(value, value)


def metric_seconds(value: float | None) -> str:
    return "暂无" if value is None else f"{value:.1f} 秒"


def metric_percent(value: float | None) -> str:
    return "暂无" if value is None else f"{value * 100:.1f}%"


if "session_id" not in st.session_state:
    st.session_state.session_id = str(uuid4())
if "messages" not in st.session_state:
    st.session_state.messages = []

available, health = api_available()
top_left, top_right = st.columns([4, 1])
with top_left:
    st.title("IoT Sentinel")
    st.caption("设备故障诊断与安全操作台")
with top_right:
    if available:
        mode = "LLM Agent" if health.get("agent_mode") == "llm" else "离线演示"
        provider = health.get("llm_provider", "openai").capitalize()
        model = health.get("model")
        model_label = f" · {provider} / {model}" if model else ""
        st.success(f"API 正常 · {mode}{model_label}")
    else:
        st.error("API 未连接")

if not available:
    st.warning(
        f"无法连接后端 {API_BASE_URL}。请先启动 FastAPI，再刷新页面。\n\n"
        f"错误：{health.get('error')}"
    )
    st.stop()

dashboard_tab, incident_tab, diagnosis_tab, approval_tab, knowledge_tab = st.tabs(
    ["设备总览", "事件中心", "Agent 诊断", "人工审批", "知识库"]
)

@st.fragment(run_every="5s")
def render_dashboard() -> None:
    device_payload = api_request("GET", "/api/v1/devices")
    devices = device_payload["items"]
    online_count = sum(item["status"] == "online" for item in devices)
    abnormal_count = sum(item["status"] != "online" for item in devices)
    offline_count = sum(item["status"] == "offline" for item in devices)

    metric_columns = st.columns(4)
    metric_columns[0].metric("设备总数", len(devices))
    metric_columns[1].metric("在线正常", online_count)
    metric_columns[2].metric("异常设备", abnormal_count)
    metric_columns[3].metric("离线设备", offline_count)

    st.subheader("设备状态")
    table_rows = []
    for device in devices:
        table_rows.append(
            {
                "设备": device["device_id"],
                "名称": device["name"],
                "位置": device["location"],
                "状态": device_status_label(device["status"]),
                "温度 °C": device["temperature_c"],
                "湿度 %RH": device["humidity_percent"],
                "风扇 RPM": device["fan_rpm"],
                "延迟 ms": device["network_latency_ms"],
                "网关": device["gateway_id"],
            }
        )
    st.dataframe(table_rows, width="stretch", hide_index=True)

    selected_device = st.selectbox(
        "查看设备趋势",
        options=[item["device_id"] for item in devices],
        format_func=lambda value: next(
            f"{item['device_id']} · {item['name']}" for item in devices if item["device_id"] == value
        ),
    )
    history = api_request(
        "GET",
        f"/api/v1/devices/{selected_device}/history",
        params={"hours": 2},
    )["items"]
    chart_columns = st.columns(2)
    with chart_columns[0]:
        st.caption("温度与湿度趋势")
        metric_fields = [
            ("温度 °C", "temperature_c"),
            ("湿度 %RH", "humidity_percent"),
        ]
        available_metrics = [
            label
            for label, field in metric_fields
            if any(row.get(field) is not None for row in history)
        ]
        chart_rows = [
            {
                "时间": row["recorded_at"],
                "温度 °C": row["temperature_c"],
                "湿度 %RH": row["humidity_percent"],
            }
            for row in history
        ]
        if chart_rows and available_metrics:
            st.line_chart(chart_rows, x="时间", y=available_metrics)
        else:
            st.info("该时段没有温度或湿度数据。")
    with chart_columns[1]:
        st.caption("网络延迟趋势")
        latency_rows = [
            {"时间": row["recorded_at"], "网络延迟 ms": row["network_latency_ms"]}
            for row in history
            if row["network_latency_ms"] is not None
        ]
        if latency_rows:
            st.line_chart(latency_rows, x="时间", y="网络延迟 ms")
        else:
            st.info("该时段没有网络延迟数据。")


with dashboard_tab:
    render_dashboard()


with incident_tab:
    @st.fragment(run_every="5s")
    def render_incident_center() -> None:
        metrics = api_request("GET", "/api/v1/operations/metrics")
        monitoring = api_request("GET", "/api/v1/monitoring/status")
        metric_columns = st.columns(6)
        metric_columns[0].metric("事件总数", metrics["total_incidents"])
        metric_columns[1].metric("活动事件", metrics["active_incidents"])
        metric_columns[2].metric("MTTA", metric_seconds(metrics["mtta_seconds"]))
        metric_columns[3].metric("MTTR", metric_seconds(metrics["mttr_seconds"]))
        metric_columns[4].metric(
            "诊断准确率",
            metric_percent(metrics["diagnosis_accuracy"]),
        )
        metric_columns[5].metric(
            "自动修复成功率",
            metric_percent(metrics["auto_remediation_success_rate"]),
        )

        status_text = "运行中" if monitoring["running"] else "已停止"
        llm_text = "LLM" if monitoring["monitoring_use_llm"] else "规则模式"
        st.caption(
            f"后台监控：{status_text} · 自动诊断：{llm_text} · "
            f"采样周期：{monitoring['telemetry_interval_seconds']} 秒 · "
            f"连续窗口：{monitoring['detector_window_size']}"
        )
        if monitoring.get("last_error"):
            st.error(f"后台任务异常：{monitoring['last_error']}")

        with st.expander("遥测模拟器控制"):
            control_columns = st.columns([2, 2, 1, 1, 1])
            device_id = control_columns[0].selectbox(
                "设备",
                ["device_002", "device_003", "device_004", "device_005"],
                key="simulator-device",
            )
            error_code = control_columns[1].selectbox(
                "故障",
                ["E102", "E103", "E105", "E106"],
                key="simulator-error",
            )
            if control_columns[2].button("注入故障", width="stretch"):
                api_request(
                    "POST",
                    "/api/v1/simulator/faults",
                    json={"device_id": device_id, "error_code": error_code},
                )
                st.success("故障已注入，连续窗口满足后将自动创建事件。")
            if control_columns[3].button("运行一轮", width="stretch"):
                api_request("POST", "/api/v1/monitoring/run-once")
                st.success("监控与自动处置已运行一轮。")
            if control_columns[4].button("重置演示", width="stretch"):
                api_request("POST", "/api/v1/simulator/reset")
                st.success("设备和未完成事件已重置。")

        notifications = api_request(
            "GET",
            "/api/v1/notifications",
            params={"limit": 20},
        )["items"]
        if "last_notification_id" not in st.session_state:
            st.session_state.last_notification_id = max(
                (item["id"] for item in notifications),
                default=0,
            )
        last_seen = st.session_state.last_notification_id
        new_notifications = sorted(
            (item for item in notifications if item["id"] > last_seen),
            key=lambda item: item["id"],
        )
        for notification in new_notifications[-5:]:
            st.toast(f"{notification['title']}\n\n{notification['message']}")
        if notifications:
            st.session_state.last_notification_id = max(item["id"] for item in notifications)

        filter_value = st.segmented_control(
            "事件状态",
            options=["all", "detected", "pending_approval", "resolved", "failed"],
            format_func=lambda value: {
                "all": "全部",
                "detected": "新事件",
                "pending_approval": "等待审批",
                "resolved": "已恢复",
                "failed": "需人工处理",
            }[value],
            default="all",
            key="incident-filter",
        )
        params = {"limit": 100}
        if filter_value != "all":
            params["status"] = filter_value
        incidents = api_request("GET", "/api/v1/incidents", params=params)["items"]
        if not incidents:
            st.info("当前没有符合条件的事件。")

        for incident in incidents:
            with st.container(border=True):
                left, right = st.columns([4, 1])
                with left:
                    st.markdown(
                        f"**{incident['error_code']} · {incident['device_id']} · "
                        f"{incident['title']}**"
                    )
                    st.caption(
                        f"状态：{incident_status_label(incident['status'])} · "
                        f"级别：{severity_label(incident['severity'])} · "
                        f"连续窗口：{incident['window_size']} · "
                        f"发现时间：{incident['detected_at']}"
                    )
                    if incident.get("diagnosis_summary"):
                        st.write(incident["diagnosis_summary"])
                    if incident.get("last_error"):
                        st.error(incident["last_error"])
                with right:
                    st.metric("当前状态", incident_status_label(incident["status"]))
                    if incident.get("auto_remediation_action"):
                        st.caption(f"自动动作：{incident['auto_remediation_action']}")
                    if incident.get("approval_id"):
                        st.caption(f"审批：{incident['approval_id']}")
                with st.popover("查看处置详情"):
                    st.json(
                        {
                            "diagnosis_run_id": incident.get("diagnosis_run_id"),
                            "diagnosis_correct": incident.get("diagnosis_correct"),
                            "remediation": incident.get("remediation_result_json"),
                            "verification": incident.get("verification_json"),
                        }
                    )

        with st.expander(f"最近通知（{len(notifications)}）"):
            for notification in notifications:
                st.markdown(f"**{notification['title']}**")
                st.caption(notification["created_at"])
                st.write(notification["message"])

    render_incident_center()

with diagnosis_tab:
    prompt_columns = st.columns(4)
    quick_prompts = [
        "device_002 温度一直升高，帮我分析原因",
        "3号设备最近总是掉线，怎么排查？",
        "device_004 湿度异常，检查一下",
        "device_005 延迟很高，是否需要重启？",
    ]
    for index, sample in enumerate(quick_prompts):
        if prompt_columns[index].button(sample, width="stretch"):
            st.session_state.pending_prompt = sample

    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            if message["role"] == "user":
                st.write(message["content"])
            else:
                report = message["content"]
                st.subheader(report["summary"])
                st.caption(
                    f"严重程度：{severity_label(report['severity'])} · "
                    f"模式：{report['mode']} · 运行 ID：{report['run_id']}"
                )
                if report.get("llm_provider"):
                    st.caption(f"模型：{report['llm_provider']} / {report['llm_model']}")
                if report.get("llm_fallback_reason"):
                    st.info(report["llm_fallback_reason"])

                evidence_col, causes_col = st.columns(2)
                with evidence_col:
                    st.markdown("**诊断证据**")
                    for item in report["evidence"]:
                        st.markdown(f"- {item}")
                with causes_col:
                    st.markdown("**可能原因**")
                    for index, item in enumerate(report["possible_causes"], 1):
                        st.markdown(f"{index}. {item}")

                st.markdown("**排查建议**")
                for index, item in enumerate(report["suggestions"], 1):
                    st.markdown(f"{index}. {item}")

                if report["approval_requests"]:
                    st.warning("Agent 已提交敏感操作申请，请到“人工审批”页处理。")

                with st.expander("工具调用轨迹"):
                    for step in report["tool_trace"]:
                        st.markdown(
                            f"<span class='trace-label'>#{step['step']} "
                            f"{step['tool']}</span>",
                            unsafe_allow_html=True,
                        )
                        st.json({"arguments": step["arguments"], "result": step["result"]})

                with st.expander(f"RAG 引用文档（{len(report['citations'])}）"):
                    for citation in report["citations"]:
                        st.markdown(f"**{citation['heading']}**")
                        st.caption(citation["source"])
                        st.write(citation["content"])

    prompt = st.chat_input("输入设备编号和问题，例如：device_002 温度为何持续升高？")
    if st.session_state.get("pending_prompt"):
        prompt = st.session_state.pop("pending_prompt")
    if prompt:
        st.session_state.messages.append({"role": "user", "content": prompt})
        with st.spinner("Agent 正在查询设备、分析告警并检索手册..."):
            try:
                report = api_request(
                    "POST",
                    "/api/v1/diagnoses",
                    json={"message": prompt, "session_id": st.session_state.session_id},
                )
                st.session_state.messages.append({"role": "assistant", "content": report})
            except requests.RequestException as exc:
                st.error(f"诊断请求失败：{exc}")
        st.rerun()

with approval_tab:
    approval_filter = st.segmented_control(
        "状态",
        options=["pending", "approved", "rejected", "all"],
        format_func=lambda value: {
            "pending": "待审批",
            "approved": "已批准",
            "rejected": "已拒绝",
            "all": "全部",
        }[value],
        default="pending",
    )
    params = {} if approval_filter == "all" else {"status": approval_filter}
    approvals = api_request("GET", "/api/v1/approvals", params=params)["items"]
    if not approvals:
        st.info("当前没有符合条件的审批记录。")

    for approval in approvals:
        with st.container(border=True):
            left, right = st.columns([3, 1])
            with left:
                st.markdown(f"**{approval['action']} · {approval['device_id']}**")
                st.write(approval["reason"])
                st.caption(
                    f"风险：{approval['risk_level']} · 状态：{approval['status']} · "
                    f"申请时间：{approval['requested_at']}"
                )
            with right:
                if approval["status"] == "pending":
                    operator = st.text_input(
                        "审批人",
                        value="operator",
                        key=f"operator-{approval['id']}",
                    )
                    comment = st.text_input(
                        "备注",
                        key=f"comment-{approval['id']}",
                    )
                    approve_col, reject_col = st.columns(2)
                    if approve_col.button(
                        "批准",
                        type="primary",
                        key=f"approve-{approval['id']}",
                        width="stretch",
                    ):
                        api_request(
                            "POST",
                            f"/api/v1/approvals/{approval['id']}/decision",
                            json={"approved": True, "decided_by": operator, "comment": comment},
                        )
                        st.rerun()
                    if reject_col.button(
                        "拒绝",
                        key=f"reject-{approval['id']}",
                        width="stretch",
                    ):
                        api_request(
                            "POST",
                            f"/api/v1/approvals/{approval['id']}/decision",
                            json={"approved": False, "decided_by": operator, "comment": comment},
                        )
                        st.rerun()
                elif approval.get("execution_result"):
                    st.json(approval["execution_result"])

with knowledge_tab:
    st.subheader("设备文档 RAG 检索")
    search_query = st.text_input(
        "检索问题",
        value="E102 温度升高 风扇转速为 0 怎么排查",
    )
    top_k = st.slider("返回片段数", 1, 8, 4)
    search_col, index_col = st.columns([1, 1])
    if search_col.button("检索知识库", type="primary"):
        results = api_request(
            "POST",
            "/api/v1/knowledge/search",
            json={"query": search_query, "top_k": top_k},
        )["items"]
        for item in results:
            with st.container(border=True):
                st.markdown(f"**{item['heading']}**")
                st.caption(f"{item['source']} · score {item['score']}")
                st.write(item["content"])
    if index_col.button("重新建立本地索引"):
        result = api_request(
            "POST",
            "/api/v1/knowledge/reindex",
            json={"use_embeddings": False},
        )
        st.success(f"已索引 {result['indexed_chunks']} 个文档片段。")
