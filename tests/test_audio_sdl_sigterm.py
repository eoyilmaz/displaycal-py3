"""SDL must leave SIGTERM to DisplayCAL (#1295)."""

from __future__ import annotations

import os
import signal
import subprocess as sp
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from DisplayCAL import audio

ROOT = Path(__file__).parent.parent


@pytest.mark.parametrize(("libname", "has_hint"), [("SDL2", True), ("SDL", False)])
def test_signal_handlers_are_disabled_before_sdl_init(
    monkeypatch: pytest.MonkeyPatch, libname: str, has_hint: bool
) -> None:
    """The hint only works before SDL_Init(), and SDL 1.2 has no hints."""
    for name in ("_SERVER", "_LIB", "_LIB_VERSION"):
        monkeypatch.setattr(audio, name, None)
    monkeypatch.setattr(audio, "_INITIALIZED", False)
    monkeypatch.setattr(audio, "dlopen", lambda *_, **__: MagicMock())
    sdl = MagicMock()

    audio._load_audio_dll(sdl, 22050, 2, 2048, f"{libname}_mixer", "mixer.so")

    calls = [call[0] for call in sdl.method_calls]
    assert calls == (["SDL_SetHint"] if has_hint else []) + ["SDL_Init"]
    if has_hint:
        sdl.SDL_SetHint.assert_called_once_with(b"SDL_NO_SIGNAL_HANDLERS", b"1")


@pytest.mark.skipif(sys.platform != "linux", reason="SDL is only used on Linux")
def test_sigterm_still_ends_the_process() -> None:
    """The real SDL2 must not swallow SIGTERM."""
    script = """
import os, signal, sys, time
from DisplayCAL import audio
audio.safe_init("SDL")
if (audio._LIB, audio._LIB_VERSION) != ("SDL", "2.0"):
    sys.exit(77)
os.kill(os.getpid(), signal.SIGTERM)
time.sleep(1)
"""
    env = {**os.environ, "PYTHONPATH": str(ROOT), "SDL_AUDIODRIVER": "dummy"}
    result = sp.run([sys.executable, "-c", script], env=env, timeout=60, check=False)
    if result.returncode == 77:
        pytest.skip("needs SDL2 and SDL2_mixer")
    assert result.returncode == -signal.SIGTERM
