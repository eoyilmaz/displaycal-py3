"""SDL 2 must leave SIGTERM to DisplayCAL (#1295).

The tests with the real libraries are in test_audio_sdl3.py.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from displaycal.utils import audio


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
