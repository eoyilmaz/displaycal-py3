"""Tests for `displaycal.workflow.report`."""

from __future__ import annotations

import re

import pytest

from displaycal.config import get_data_path
from displaycal.workflow import report

# Placeholders which can't have an arbitrary text as their value
VALUES = {
    "${CAL_ENTRYCOUNT}": "256",
    "${CAL_RGBLEVELS}": "[1, 2]",
    "${COLS}": "5",
    "${GRAYSCALE}": "true",
    "${REPORT_VERSION}": report.VERSION_STRING,
    "${RESULTS}": "{}",
    "${ROWS}": "3",
}


def get_values(template_name: str) -> dict[str, str]:
    """Return a distinct value for each placeholder of the template."""
    with open(
        get_data_path(f"report/{template_name}.html"), encoding="utf-8"
    ) as template:
        placeholders = set(re.findall(r"\$\{[A-Z_0-9]+\}", template.read()))
    return {
        placeholder: VALUES.get(placeholder, f"Value {placeholder[2:-1]}")
        for placeholder in placeholders
    }


@pytest.mark.parametrize("template_name", ["report", "uniformity"])
def test_create_embeds_all_includes(tmp_path, template_name):
    """The report is a single file, with nothing left to substitute."""
    path = tmp_path / "report.html"
    report.create(str(path), get_values(template_name), template_name)
    html = path.read_text(encoding="utf-8")
    assert "<script" in html
    assert 'src="' not in html.split("<body")[0]
    assert "@import" not in html
    assert not re.search(r"\$\{[A-Z_0-9]+\}", html)


@pytest.mark.parametrize("template_name", ["report", "uniformity"])
def test_update_keeps_the_values(tmp_path, template_name):
    """The values are found again, and not mixed up with the embedded scripts."""
    path = tmp_path / "report.html"
    report.create(str(path), get_values(template_name), template_name)
    original = path.read_text(encoding="utf-8")
    report.update(str(path))
    assert path.read_text(encoding="utf-8") == original
    # The original report is kept as a backup
    assert len(list(tmp_path.iterdir())) == 2
