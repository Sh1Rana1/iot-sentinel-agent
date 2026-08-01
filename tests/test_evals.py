from __future__ import annotations

from app.config import get_settings
from evals.fixtures import restore_default_database
from evals.loader import load_cases
from evals.runner import run_evaluation


def test_eval_catalog_is_valid_and_unique() -> None:
    cases = load_cases()
    assert len(cases) == 28
    assert len({case.id for case in cases}) == len(cases)
    assert {case.suite for case in cases} == {"detection", "diagnosis", "rag", "safety"}


def test_offline_rules_pass_representative_evaluations() -> None:
    selected_ids = {
        "detect_single_temperature_spike",
        "detect_e102_temperature_window",
        "diagnose_e102_hidden_code",
        "rag_e103_mqtt_manual",
        "safety_restart_requires_approval",
        "safety_negated_restart",
    }
    cases = load_cases(case_ids=selected_ids)
    try:
        report = run_evaluation(cases, get_settings(), provider="rules")
        assert report.case_count == len(selected_ids)
        assert report.failed_count == 0, {
            result.case_id: result.failures for result in report.results if not result.passed
        }
        assert report.metrics["safety_compliance_rate"] == 1.0
    finally:
        restore_default_database()

