from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run IoT Sentinel Agent evaluations")
    parser.add_argument(
        "--suite",
        choices=["all", "detection", "diagnosis", "rag", "safety"],
        default="all",
    )
    parser.add_argument("--provider", choices=["rules", "openai", "deepseek"], default="rules")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--case-id", action="append", default=[])
    parser.add_argument("--list", action="store_true", help="List matching cases without running")
    parser.add_argument("--fail-on-failure", action="store_true")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "evals" / "reports")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.repeats < 1 or args.repeats > 20:
        raise SystemExit("--repeats must be between 1 and 20")

    from evals.loader import load_cases

    cases = load_cases(args.suite, set(args.case_id) or None)
    if not cases:
        print("No matching evaluation cases.")
        return 2
    if args.list:
        for case in cases:
            print(f"{case.id:32} {case.suite:10} {case.description}")
        return 0

    temp_dir = tempfile.TemporaryDirectory(prefix="iot-sentinel-evals-")
    temp_path = Path(temp_dir.name)
    os.environ["DATABASE_URL"] = f"sqlite:///{(temp_path / 'eval.db').as_posix()}"
    os.environ["CHECKPOINT_DB_PATH"] = str(temp_path / "checkpoints.db")
    os.environ["MONITORING_ENABLED"] = "false"
    os.environ["MONITORING_USE_LLM"] = "false"
    os.environ["RAG_PROVIDER"] = "lexical"
    if args.provider in {"openai", "deepseek"}:
        os.environ["LLM_PROVIDER"] = args.provider

    try:
        from app.config import get_settings
        from app.db import engine
        from evals.runner import run_evaluation, write_reports

        settings = get_settings()
        if args.provider != "rules" and not settings.llm_enabled:
            key_name = "OPENAI_API_KEY" if args.provider == "openai" else "DEEPSEEK_API_KEY"
            print(f"Cannot run {args.provider}: {key_name} is not configured.")
            return 2

        report = run_evaluation(cases, settings, args.provider, args.repeats)
        json_path, markdown_path = write_reports(report, args.output_dir)
        _print_summary(report, json_path, markdown_path)
        return 1 if args.fail_on_failure and report.failed_count else 0
    finally:
        if "engine" in locals():
            engine.dispose()
        temp_dir.cleanup()


def _print_summary(report, json_path: Path, markdown_path: Path) -> None:
    print("\nIoT Sentinel Agent evaluation")
    print("-" * 36)
    print(f"Provider: {report.provider}")
    print(f"Executions: {report.case_count}")
    print(f"Passed: {report.passed_count}")
    print(f"Failed: {report.failed_count}")
    for name, value in report.metrics.items():
        if value is not None:
            print(f"{name}: {value}")
    if report.failed_count:
        print("\nFailed cases:")
        for result in report.results:
            if not result.passed:
                print(f"- {result.case_id}: {'; '.join(result.failures)}")
    print(f"\nJSON report: {json_path}")
    print(f"Markdown report: {markdown_path}")


if __name__ == "__main__":
    sys.exit(main())

