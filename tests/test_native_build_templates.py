"""Tests for the templates used by the build scripts."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from _native_build import meta
from _native_build.templates import get_build_time, replace_placeholders


def test_get_build_time_uses_source_date_epoch(monkeypatch: pytest.MonkeyPatch) -> None:
    """SOURCE_DATE_EPOCH makes the build reproducible (#1258)."""
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1577934245")
    assert get_build_time() == 1577934245


@pytest.mark.parametrize("value", [None, ""])
def test_get_build_time_falls_back_to_the_current_time(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    """The current time is used if SOURCE_DATE_EPOCH is unset or empty."""
    if value is None:
        monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    else:
        monkeypatch.setenv("SOURCE_DATE_EPOCH", value)
    before = int(time.time())
    assert before <= get_build_time() <= int(time.time())


def test_generated_dates_follow_source_date_epoch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The dates in the generated files come from SOURCE_DATE_EPOCH, in UTC."""
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1577934245")
    meta.load()
    template = tmp_path / "template.xml"
    template.write_text("${YEAR} ${ISODATE} ${ISOTIME}", encoding="utf-8")
    out = tmp_path / "out.xml"
    replace_placeholders(template, out, get_build_time())
    assert out.read_text(encoding="utf-8") == "2020 2020-01-02 03:04"
