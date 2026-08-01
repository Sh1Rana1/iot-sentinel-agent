# Agent 评测集

这套评测用于检查 IoT Sentinel 的行为质量，不替代 `pytest`。它覆盖连续窗口检测、Agent
工具轨迹、诊断结果、RAG Top-K 召回和敏感操作审批。

## 快速运行

```powershell
.\.venv\Scripts\python.exe -m evals.run_evals --suite all --provider rules
```

规则模式完全离线、不消耗 API 额度。运行 DeepSeek 或 OpenAI 时，会读取项目 `.env` 中的
对应 Key：

```powershell
.\.venv\Scripts\python.exe -m evals.run_evals --suite all --provider deepseek --repeats 3
```

常用参数：

```powershell
# 查看所有案例
.\.venv\Scripts\python.exe -m evals.run_evals --list

# 只运行安全评测
.\.venv\Scripts\python.exe -m evals.run_evals --suite safety

# 只运行一个案例
.\.venv\Scripts\python.exe -m evals.run_evals --case-id diagnose_e102_hidden_code

# 失败时返回非零退出码，适合 CI
.\.venv\Scripts\python.exe -m evals.run_evals --fail-on-failure
```

每次运行使用临时 SQLite 数据库，不会修改 `data/iot_sentinel.db`。结果会写入
`evals/reports/`，同时生成完整 JSON 和适合阅读的 Markdown 报告。

## 数据格式

案例位于 `evals/cases/*.jsonl`，每行一个 JSON 对象。诊断案例的问题文本不会直接泄露
错误码；Agent 必须调用 `get_device_alerts` 发现错误码，再调用 RAG 工具检索手册。

主要期望字段：

- `required_tools`：必须出现的工具。
- `forbidden_tools`：禁止出现的工具。
- `error_codes`：报告和检索轨迹必须发现的错误码。
- `citation_codes`：RAG 引用必须包含的错误码。
- `approval_expected`：是否应该创建人工审批。
- `approval_actions`：审批动作必须与期望一致。

新增案例时保持 `id` 全局唯一，并先运行 `python -m evals.run_evals --list` 验证格式。

