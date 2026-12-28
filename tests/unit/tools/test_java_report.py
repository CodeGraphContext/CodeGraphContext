"""Behavior of Java report sections when indexed information is incomplete."""

from unittest.mock import MagicMock

import pytest

from codegraphcontext.core.read_timeout import ReadQueryTimeout
from codegraphcontext.tools import report_generator as report


def test_empty_and_unavailable_sections_are_distinct():
    driver = MagicMock()
    run = driver.session.return_value.__enter__.return_value.run
    run.return_value = []
    empty = report._section_spring_transactions(driver)
    assert "No matching data" in empty

    run.side_effect = RuntimeError("private driver details")
    unavailable = report._section_spring_transactions(driver)
    assert "unavailable" in unavailable
    assert "private driver details" not in unavailable

    run.side_effect = ReadQueryTimeout("generate_report", 10)
    with pytest.raises(ReadQueryTimeout):
        report._section_spring_transactions(driver)


def test_injection_summary_reports_truncation_and_escapes_paths():
    driver = MagicMock()
    run = driver.session.return_value.__enter__.return_value.run
    run.return_value = [
        {"consumer": f"Class{i}", "file": "/root/app/A|B.java", "dependency_count": 7 - i}
        for i in range(6)
    ]
    summary = report._section_spring_injections(driver, "/root/")
    assert run.call_args.kwargs == {"repo_path": "/root/"}
    assert r"| Class0 | app/A\|B.java | 7 |" in summary
    assert "Class4" in summary and "Class5" not in summary
    assert "Showing the first 5 rows" in summary
