import codecs
import sys
from pathlib import Path
from unittest import mock

import pytest
from defusedxml.ElementTree import fromstring


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows")
def test_execaction_filters_none_values_in_args_and_will_not_raise_errors():
    """ExecAction will filter any None values in the args list and will not raise any errors."""
    from displaycal.system.windows.taskscheduler import ExecAction

    ea = ExecAction(cmd="", args=[None])  # This should not raise any errors.


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows")
def test_task_write_xml_writes_utf16_xml(tmp_path: Path) -> None:
    """Task.write_xml() writes a task with a Unicode name as valid UTF-16LE XML."""
    from displaycal.system.windows.taskscheduler import Task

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
def test_setup_profile_loader_task_reports_task_creation_failure(
    debug: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """setup_profile_loader_task() reports the scheduler error with and without DEBUG."""
    from displaycal.system.windows import taskscheduler

    scheduler = mock.Mock(stdout=b"")
    scheduler.query_task.return_value = False
    scheduler.create_task.side_effect = RuntimeError("Task creation failed")
    monkeypatch.setattr(taskscheduler, "TaskScheduler", lambda: scheduler)
    monkeypatch.setattr(taskscheduler, "DEBUG", debug)
    monkeypatch.setattr(taskscheduler, "is_superuser", lambda: True)
    monkeypatch.setattr(taskscheduler, "win_ver", lambda: ("Windows 11", "", ""))
    monkeypatch.setattr(sys, "argv", ["DisplayCAL-apply-profiles.exe"])

    taskscheduler.setup_profile_loader_task("DisplayCAL-apply-profiles.exe", ".", ".")

    output = capsys.readouterr().out
    assert "Could not create task" in output
    assert "Task creation failed" in output
    assert ("Traceback (most recent call last):" in output) is debug
