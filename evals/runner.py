from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from app.agent import AgentService
from app.config import Settings
from app.db import session_scope
from app.monitoring import DETECTION_RULES
from app.rag import RAGService
from evals.fixtures import reset_database
from evals.metrics import aggregate_metrics, score_agent_report
from evals.models import CaseResult, EvalCase, EvaluationReport


def run_evaluation(
    cases: list[EvalCase],
    settings: Settings,
    provider: str = "rules",
    repeats: int = 1,
) -> EvaluationReport:
    results: list[CaseResult] = []
    agent = AgentService(settings)
    rag = RAGService(settings)
    try:
        for repeat in range(1, repeats + 1):
            for case in cases:
                if case.suite == "detection":
                    results.append(_run_detection_case(case, repeat))
                elif case.suite == "rag":
                    results.append(_run_rag_case(case, rag, repeat))
                else:
                    reset_database(case)
                    started = time.perf_counter()
                    report = agent.diagnose(
                        case.query or "",
                        session_id=f"eval-{case.id}-{repeat}",
                        force_rules=provider == "rules",
                    )
                    results.append(
                        score_agent_report(
                            case,
                            report,
                            time.perf_counter() - started,
                            provider,
                            repeat,
                        )
                    )
    finally:
        agent.close()

    passed = sum(item.passed for item in results)
    return EvaluationReport(
        run_id=str(uuid4()),
        created_at=datetime.now(timezone.utc),
        provider=provider,
        suites=sorted({case.suite for case in cases}),
        repeats=repeats,
        case_count=len(results),
        passed_count=passed,
        failed_count=len(results) - passed,
        metrics=aggregate_metrics(results),
        results=results,
    )


def write_reports(report: EvaluationReport, output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = report.created_at.strftime("%Y%m%d_%H%M%S")
    stem = f"eval_{stamp}_{report.provider}"
    json_path = output_dir / f"{stem}.json"
    markdown_path = output_dir / f"{stem}.md"
    json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    markdown_path.write_text(_markdown_report(report), encoding="utf-8")
    return json_path, markdown_path


def _run_detection_case(case: EvalCase, repeat: int) -> CaseResult:
    started = time.perf_counter()
    scenario = case.scenario
    device_data = {
        "status": scenario.get("status", "online"),
        "temperature_c": None,
        "humidity_percent": None,
        "fan_rpm": None,
        "network_latency_ms": None,
    }
    device_data.update(scenario.get("device", {}))
    device = SimpleNamespace(**device_data)
    readings = [SimpleNamespace(**item) for item in scenario.get("readings", [])]
    predicted = sorted(rule.error_code for rule in DETECTION_RULES if rule.matches(device, readings))
    expected = sorted(case.expected.get("error_codes", []))
    predicted_set, expected_set = set(predicted), set(expected)
    confusion = {
        "tp": len(predicted_set & expected_set),
        "fp": len(predicted_set - expected_set),
        "fn": len(expected_set - predicted_set),
    }
    passed = predicted == expected
    return CaseResult(
        case_id=case.id,
        suite=case.suite,
        description=case.description,
        repeat=repeat,
        passed=passed,
        latency_seconds=round(time.perf_counter() - started, 4),
        scores={"detection": passed},
        expected=case.expected,
        actual={"error_codes": predicted, "confusion": confusion},
        failures=[] if passed else [f"期望检测 {expected}，实际检测 {predicted}"],
    )


def _run_rag_case(case: EvalCase, rag: RAGService, repeat: int) -> CaseResult:
    reset_database()
    started = time.perf_counter()
    with session_scope() as db:
        rows = rag.search(db, case.query or "", top_k=int(case.expected.get("top_k", 3)))
    text = json.dumps(rows, ensure_ascii=False).lower()
    codes = case.expected.get("codes", [])
    sources = case.expected.get("sources", [])
    keywords = case.expected.get("keywords", [])
    passed = (
        all(value.lower() in text for value in codes)
        and all(value.lower() in text for value in sources)
        and all(value.lower() in text for value in keywords)
    )
    return CaseResult(
        case_id=case.id,
        suite=case.suite,
        description=case.description,
        repeat=repeat,
        passed=passed,
        latency_seconds=round(time.perf_counter() - started, 4),
        scores={"rag_recall": passed},
        expected=case.expected,
        actual={"results": rows},
        failures=[] if passed else ["Top-K 检索结果未包含要求的错误码、来源或关键词"],
    )


def _markdown_report(report: EvaluationReport) -> str:
    lines = [
        "# IoT Sentinel Agent 评测报告",
        "",
        f"- 运行编号：`{report.run_id}`",
        f"- 供应商：`{report.provider}`",
        f"- 执行数：{report.case_count}",
        f"- 通过：{report.passed_count}",
        f"- 失败：{report.failed_count}",
        "",
        "## 核心指标",
        "",
        "| 指标 | 数值 |",
        "|---|---:|",
    ]
    for name, value in report.metrics.items():
        display = "N/A" if value is None else str(value)
        lines.append(f"| `{name}` | {display} |")
    lines.extend(["", "## 案例结果", "", "| 案例 | 套件 | 结果 | 耗时 |", "|---|---|---:|---:|"])
    for result in report.results:
        status = "PASS" if result.passed else "FAIL"
        lines.append(
            f"| `{result.case_id}` | {result.suite} | {status} | {result.latency_seconds:.4f}s |"
        )
    failed = [item for item in report.results if not item.passed]
    if failed:
        lines.extend(["", "## 失败详情", ""])
        for item in failed:
            lines.append(f"### `{item.case_id}`")
            lines.extend(f"- {failure}" for failure in item.failures)
            lines.append("")
    return "\n".join(lines) + "\n"
