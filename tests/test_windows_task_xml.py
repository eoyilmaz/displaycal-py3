"""Windows task XML and profile loader error handling tests."""

import codecs
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from defusedxml.ElementTree import fromstring


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows")
def test_task_writes_utf16_xml(tmp_path: Path) -> None:
    """Write a task with a Unicode name as valid UTF-16LE XML."""
    from DisplayCAL.taskscheduler import Task

    task = Task(name="Écran")
    path = tmp_path / "task.xml"

    task.write_xml(str(path))

    data = path.read_bytes()
    xml = str(task)
    assert xml.startswith('<?xml version="1.0" encoding="UTF-16"?>\r\n')
    assert data == codecs.BOM_UTF16_LE + xml.encode("UTF-16-LE")
    root = fromstring(data)
    ns = {"task": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    assert root.findtext("task:RegistrationInfo/task:URI", namespaces=ns) == "\\Écran"


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows")
@pytest.mark.parametrize("debug", [False, True])
def test_profile_loader_reports_task_creation_failure(
    debug: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Report the original scheduler error in either debug mode."""
    from DisplayCAL import profile_loader, taskscheduler

    scheduler = Mock(stdout=b"")
    scheduler.query_task.return_value = False
    scheduler.create_task.side_effect = RuntimeError("Task creation failed")
    monkeypatch.setattr(taskscheduler, "TaskScheduler", lambda: scheduler)
    monkeypatch.setattr(profile_loader, "DEBUG", debug)
    monkeypatch.setattr(profile_loader, "is_superuser", lambda: True)
    monkeypatch.setattr(profile_loader, "win_ver", lambda: ("Windows 11", "", ""))
    monkeypatch.setattr(sys, "argv", ["DisplayCAL-apply-profiles.exe"])

    profile_loader.setup_profile_loader_task("DisplayCAL-apply-profiles.exe", ".", ".")

    output = capsys.readouterr().out
    assert "Could not create task" in output
    assert "Task creation failed" in output
    assert ("Traceback (most recent call last):" in output) is debug
