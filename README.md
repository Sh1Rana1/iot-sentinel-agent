# IoT Sentinel Agent

IoT Sentinel 是一套可运行的物联网设备故障诊断 Agent。它能自主查询设备实时状态、历史
传感器数据和告警日志，发现错误码后检索设备手册，再生成带证据的故障诊断。重启、关机、
恢复出厂设置等敏感操作必须经过人工审批。

本项目支持 OpenAI 与 DeepSeek 双供应商 Tool Calling，也提供不需要 API Key 的离线演示模式。

## 已实现能力

- 模拟 5 台设备和 6 小时传感器数据，数据存入 SQLite 或 PostgreSQL
- 后台遥测模拟器持续生成采样点，连续窗口检测自动发现异常并创建事件
- FastAPI 后端与自动生成的 Swagger API 页面
- OpenAI Responses API / DeepSeek Chat Completions Tool Calling，多轮自主工具选择
- LangGraph 诊断工作流和独立的 Human-in-the-loop 审批工作流
- 基于 Markdown 文档的 RAG，支持本地词法检索和可选 OpenAI Embeddings
- 白名单低风险自动修复、修复后验证，以及失败升级人工审批
- 事件中心实时通知与 MTTA、MTTR、诊断准确率、自动修复成功率指标
- Streamlit 运维页面：设备总览、事件中心、Agent 对话、RAG 引用、人工审批
- Docker Compose 一键启动 API、Streamlit 和 PostgreSQL
- GitHub Actions 自动编译与测试

## 系统流程

```mermaid
flowchart LR
    T["后台遥测"] --> M["连续窗口检测"]
    M --> E["自动创建事件"]
    E --> A["LangGraph Agent"]
    U["人工问题"] --> A
    A --> S["实时状态工具"]
    A --> H["历史数据工具"]
    A --> L["告警日志工具"]
    A --> R["RAG 手册检索"]
    S --> A
    H --> A
    L --> A
    R --> A
    A --> D["诊断报告"]
    D --> X["低风险自动修复"]
    X --> V{"恢复验证"}
    V -->|通过| C["关闭事件并统计 MTTR"]
    V -->|失败| P["LangGraph 人工审批"]
    P -->|批准| H["高风险操作并再次验证"]
    P -->|拒绝| N["标记需人工处理"]
```

## 运行环境

项目要求 Python 3.11 或更高版本。你电脑当前若只有 Python 3.9，建议安装 Python 3.12，
或者直接使用 Docker Desktop。

### 方法一：本地运行

在项目目录打开 PowerShell：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

初始化和命令行演示：

```powershell
python -m app.cli "device_002 温度一直升高，帮我分析原因"
```

启动后端：

```powershell
uvicorn app.main:app --reload
```

再开一个 PowerShell 窗口，激活同一个虚拟环境并启动前端：

```powershell
.\.venv\Scripts\Activate.ps1
streamlit run frontend/streamlit_app.py
```

浏览器地址：

- Streamlit 页面：`http://127.0.0.1:8501`
- FastAPI 接口文档：`http://127.0.0.1:8000/docs`
- 健康检查：`http://127.0.0.1:8000/health`

### 方法二：Docker Compose

安装并启动 Docker Desktop 后运行：

```powershell
docker compose up --build
```

Docker 版本默认使用 PostgreSQL。页面仍为 `http://127.0.0.1:8501`，API 文档仍为
`http://127.0.0.1:8000/docs`。

## 启用真实 LLM Agent

项目通过 `LLM_PROVIDER` 选择供应商。两个供应商共用同一套 LangGraph、工具、RAG 和人工
审批流程，不需要同时配置两个 Key。

### 使用 OpenAI

复制 `.env.example` 为 `.env` 后填写：

```dotenv
LLM_PROVIDER=openai
OPENAI_API_KEY=你的_API_Key
OPENAI_MODEL=gpt-5.6-terra
OPENAI_REASONING_EFFORT=low
```

### 使用 DeepSeek V4

```dotenv
LLM_PROVIDER=deepseek
DEEPSEEK_API_KEY=你的_DeepSeek_API_Key
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-v4-flash
DEEPSEEK_THINKING=false
DEEPSEEK_REASONING_EFFORT=high
```

`deepseek-v4-flash` 适合日常开发和演示；需要更强模型时可以把模型改成
`deepseek-v4-pro`。首次运行建议关闭思考模式，确认 Tool Calling 流程正常后再设置
`DEEPSEEK_THINKING=true`。修改 `.env` 后必须重启 FastAPI 进程。

重新启动 API。访问 `/health`，当 `agent_mode` 为 `llm` 时，模型会自主决定调用哪些工具。
没有 Key 或 API 请求失败时，系统会自动切换到可演示全部核心流程的规则模式，并在报告中
写明回退原因。

若希望 RAG 使用 OpenAI Embeddings：

```dotenv
RAG_PROVIDER=openai
OPENAI_EMBEDDING_MODEL=text-embedding-3-small
```

默认 `RAG_PROVIDER=lexical` 完全离线，不产生 Embeddings 费用。
DeepSeek 作为 Agent 供应商时仍可使用本地词法 RAG；如果同时选择 `RAG_PROVIDER=openai`，
还需要额外配置 `OPENAI_API_KEY`，因为两项配置相互独立。

## 前端使用

1. “设备总览”查看 5 台设备状态和过去 2 小时趋势。
2. “事件中心”每 5 秒自动刷新事件、通知和运维指标。
3. 在模拟器控制区注入 E102/E103/E105/E106，连续三个异常采样后会自动诊断。
4. E103、E105、E106 会执行低风险修复并验证；E102 复位失败后进入人工审批。
5. 到“人工审批”批准安全停机，后台会验证状态并关闭 E102 事件。
6. “Agent 诊断”仍可用于人工追问和临时调查，并显示工具轨迹与 RAG 引用。
7. “知识库”页可以直接测试错误码与设备手册检索。

## 主要 API

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/health` | 检查数据库、Agent 模式和 RAG 配置 |
| GET | `/api/v1/devices` | 列出设备 |
| GET | `/api/v1/devices/{id}/status` | 查询实时状态 |
| GET | `/api/v1/devices/{id}/history?hours=2` | 查询历史传感器数据 |
| GET | `/api/v1/devices/{id}/alerts` | 查询告警日志 |
| GET | `/api/v1/incidents` | 查询自动检测产生的故障事件 |
| GET | `/api/v1/notifications` | 查询实时事件通知 |
| GET | `/api/v1/operations/metrics` | 查询 MTTA、MTTR 和准确率指标 |
| GET | `/api/v1/monitoring/status` | 查询后台监控运行状态 |
| POST | `/api/v1/monitoring/run-once` | 立即运行一轮检测和自动处置 |
| POST | `/api/v1/simulator/faults` | 向指定设备注入模拟故障 |
| POST | `/api/v1/simulator/reset` | 恢复设备并关闭未完成演示事件 |
| POST | `/api/v1/diagnoses` | 启动完整 Agent 诊断 |
| GET | `/api/v1/diagnoses/{run_id}` | 查询诊断运行记录 |
| GET | `/api/v1/approvals?status=pending` | 查询审批 |
| POST | `/api/v1/approvals/{id}/decision` | 批准或拒绝敏感操作 |
| POST | `/api/v1/knowledge/search` | 测试 RAG 检索 |
| POST | `/api/v1/knowledge/reindex` | 重建文档索引 |

诊断请求：

```json
{
  "message": "device_002 温度一直升高，帮我分析原因",
  "session_id": "demo-session"
}
```

审批请求：

```json
{
  "approved": true,
  "decided_by": "operator_01",
  "comment": "已确认当前不在生产时段"
}
```

## 模拟设备

| 设备 | 场景 | 主要证据 |
|---|---|---|
| `device_001` | 正常设备 | 指标稳定，无告警 |
| `device_002` | 散热故障 | 温度上升、风扇 0 RPM、E102 |
| `device_003` | RFID 掉线 | offline、MQTT 超时、E103 |
| `device_004` | 湿度异常 | 湿度上升到 88.5%RH、E105 |
| `device_005` | 网关高延迟 | 延迟 780 ms、E106 |

模拟手册位于 [docs/device_docs](docs/device_docs)，包括设备手册、错误码、网络排障、安全
规范和维护记录。

## 项目结构

```text
app/
  agent.py               LangGraph 诊断 Agent 与 LLM Tool Calling
  llm_providers.py       OpenAI / DeepSeek 双供应商适配
  monitoring.py          遥测、异常检测、事件、自动修复、验证与指标
  approval_workflow.py   Human-in-the-loop 中断、恢复和执行
  config.py              环境变量与配置
  db.py / models.py      SQLite/PostgreSQL 数据库层
  seed_data.py / seed.py 模拟设备、历史数据和告警
  repository.py          数据查询与更新
  rag.py                 Markdown 分块、索引和检索
  tools.py               Agent 工具与敏感操作边界
  main.py                FastAPI 路由
frontend/
  streamlit_app.py       运维前端
docs/device_docs/        模拟设备文档
tests/                   API、RAG、诊断和审批测试
evals/                   检测、工具轨迹、诊断、RAG 与安全评测集
```

## 测试与 GitHub

```powershell
python -m pytest
python -m compileall app frontend
python -m evals.run_evals --suite all --provider rules
```

`.github/workflows/ci.yml` 会在 push 和 pull request 时自动安装依赖、编译代码并运行测试。

## Agent 评测集

`evals/cases/` 内置 28 条固定案例，覆盖连续窗口异常检测、工具选择与参数、故障诊断、
RAG Top-K 召回和敏感操作人工审批。评测默认使用临时 SQLite 数据库，不会修改正在运行的
设备和事件数据。

```powershell
# 完全离线的规则基线
.\.venv\Scripts\python.exe -m evals.run_evals --suite all --provider rules

# 使用 DeepSeek 重复三轮，观察大模型输出稳定性
.\.venv\Scripts\python.exe -m evals.run_evals --suite all --provider deepseek --repeats 3
```

JSON 与 Markdown 报告生成在 `evals/reports/`。详细参数和案例格式见
[evals/README.md](evals/README.md)。
