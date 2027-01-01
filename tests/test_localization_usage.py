"""Tests for the ``--debug-localization`` option."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests import ROOT

CODE = """
import sys
sys.argv = ["DisplayCAL", "--debug-localization"]
from displaycal import config
from displaycal import localization as lang
lang.init()
lang.getstr("cancel")
print("usage:", lang.usage_path)
"""


@pytest.mark.skipif(
    sys.platform == "win32", reason="the config folder can't be redirected"
)
@pytest.mark.parametrize("runs", [1, 2])
def test_usage_is_written_and_accumulated(tmp_path: Path, runs: int) -> None:
    """Starting with the option works and the counts are kept between runs."""
    env = dict(os.environ)
    root = str(ROOT / "src")
    env["PYTHONPATH"] = os.pathsep.join([root, env.get("PYTHONPATH", "")])
    for key in ("HOME", "XDG_CONFIG_HOME"):
        env[key] = str(tmp_path)

    for _ in range(runs):
        result = subprocess.run(
            [sys.executable, "-c", CODE],
            capture_output=True,
            check=False,
            encoding="utf-8",
            env=env,
        )
        assert result.returncode == 0, result.stderr
        assert "Error" not in result.stderr

    usage_path = result.stdout.rsplit("usage: ", 1)[1].strip()
    assert usage_path.startswith(str(tmp_path))
    usage = json.loads(Path(usage_path).read_text(encoding="utf-8"))
    assert usage["cancel"] == runs
