from __future__ import annotations

import json
from pathlib import Path

from evals.models import EvalCase


CASES_DIR = Path(__file__).resolve().parent / "cases"


def load_cases(suite: str = "all", case_ids: set[str] | None = None) -> list[EvalCase]:
    cases: list[EvalCase] = []
    paths = sorted(CASES_DIR.glob("*.jsonl"))
    for path in paths:
        for line_number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                case = EvalCase.model_validate_json(line)
            except Exception as exc:
                raise ValueError(f"Invalid case at {path.name}:{line_number}: {exc}") from exc
            if suite != "all" and case.suite != suite:
                continue
            if case_ids and case.id not in case_ids:
                continue
            cases.append(case)

    duplicates = sorted({case.id for case in cases if sum(item.id == case.id for item in cases) > 1})
    if duplicates:
        raise ValueError(f"Duplicate evaluation case IDs: {', '.join(duplicates)}")
    return cases


def cases_as_json(cases: list[EvalCase]) -> str:
    return json.dumps([case.model_dump() for case in cases], ensure_ascii=False, indent=2)

