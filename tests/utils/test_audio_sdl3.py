"""SDL3 audio backend (#1157)."""

from __future__ import annotations

import os
import signal
import subprocess as sp
import sys
import time
from typing import TYPE_CHECKING

import pytest

from displaycal.utils import audio
from displaycal.utils.os_util import dlopen
from tests import ROOT

if TYPE_CHECKING:
    from collections.abc import Callable

BEEP = str(ROOT / "src" / "displaycal" / "ui" / "resources" / "beep.wav")

# tests/conftest.py replaces audio.Sound with the silent DummySound, find the
# real class
Sound = next(
    cls
    for cls in object.__subclasses__()
    if cls.__module__ == audio.__name__ and cls.__qualname__ == "Sound"
)


class FakeFunction:
    """Stand-in for a ctypes function that records its calls."""

    def __init__(self, func: Callable, name: str, calls: list) -> None:
        self._func = func
        self._name = name
        self._calls = calls

    def __call__(self, *args) -> object:
        """Record the call and return the fake result."""
        self._calls.append((self._name, *args))
        return self._func(*args)


class FakeSDL3:
    """Both SDL3 and SDL3_mixer, with a single track."""

    def __init__(self, device: int | None = 1) -> None:
        self.calls = []
        self.device = device
        self.gain = 1.0
        self.loops = None
        self.playing = False

    def __getattr__(self, name: str) -> FakeFunction:
        """Return the fake function of the given name."""
        results = {
            "SDL_GetVersion": lambda: 3004022,
            "SDL_GetError": lambda: b"no device",
            "MIX_CreateMixerDevice": lambda *_: self.device,
            "MIX_LoadAudio": lambda *_: 2,
            "MIX_CreateTrack": lambda *_: 3,
            "MIX_PlayTrack": self._play,
            "MIX_SetTrackLoops": lambda _, n: self._set("loops", n),
            "MIX_StopTrack": lambda *_: self._set("playing", False),
            "MIX_TrackPlaying": lambda _: self.playing,
            "MIX_SetTrackGain": lambda _, gain: self._set("gain", gain),
            "MIX_GetTrackGain": lambda _: self.gain,
        }
        function = FakeFunction(results.get(name, lambda *_: True), name, self.calls)
        setattr(self, name, function)
        return function

    def _set(self, name: str, value: object) -> bool:
        setattr(self, name, value)
        return True

    def _play(self, _track: int, _options: int) -> bool:
        self.playing = True
        self.loops = 0  # like the real one
        return True


@pytest.fixture(autouse=True)
def clean_audio_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start uninitialized on Linux and restore the module state afterwards."""
    monkeypatch.setattr(audio.sys, "platform", "linux")
    for name in ("_LIB", "_LIB_VERSION", "_MIXER", "_SERVER", "sdl"):
        monkeypatch.setattr(audio, name, None)
    monkeypatch.setattr(audio, "_INITIALIZED", False)
    for name in ("_CH", "_SND", "_SOUNDS"):
        monkeypatch.setattr(audio, name, {})


def use_libraries(monkeypatch: pytest.MonkeyPatch, **libraries: object) -> list[str]:
    """Let dlopen() find only the given libraries, return the names it is asked for."""
    asked = []

    def fake_dlopen(name: str, handle: None | int = None) -> object:
        asked.append(name)
        return libraries.get(name.split(".so")[0].split("-")[0])

    monkeypatch.setattr(audio, "dlopen", fake_dlopen)
    return asked


def test_sdl3_is_preferred(monkeypatch: pytest.MonkeyPatch) -> None:
    """SDL3 is used without looking for SDL2 when both are installed."""
    fake = FakeSDL3()
    asked = use_libraries(monkeypatch, libSDL3=fake, libSDL3_mixer=fake)
    audio.init("SDL")
    assert (audio._LIB, audio._LIB_VERSION) == ("SDL3", "3.4.22")
    assert asked == ["libSDL3.so.0", "libSDL3_mixer.so.0"]
    assert ("SDL_SetHint", b"SDL_NO_SIGNAL_HANDLERS", b"1") in fake.calls


@pytest.mark.parametrize("case", ["missing", "no mixer", "no device"])
def test_falls_back_to_sdl2(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """SDL2 is tried if SDL3 is incomplete or can't open an audio device."""
    fake = FakeSDL3(device=None)
    libraries = {
        "missing": {},
        "no mixer": {"libSDL3": fake},
        "no device": {"libSDL3": fake, "libSDL3_mixer": fake},
    }[case]
    asked = use_libraries(monkeypatch, **libraries)
    with pytest.raises(RuntimeError):
        audio.init("SDL")
    assert "libSDL2-2.0.so.0" in asked
    assert audio._LIB is None
    assert (("MIX_Quit",) in fake.calls) is (case == "no device")


@pytest.mark.parametrize(("loop", "loops"), [(False, 0), (True, -1)])
def test_play_and_stop(
    monkeypatch: pytest.MonkeyPatch, loop: bool, loops: int
) -> None:
    """The loop count survives starting the track, which resets it."""
    fake = FakeSDL3()
    use_libraries(monkeypatch, libSDL3=fake, libSDL3_mixer=fake)
    sound = Sound("ä.wav", loop=loop)
    assert ("MIX_LoadAudio", 1, "ä.wav".encode(), True) in fake.calls
    assert not sound.is_playing
    assert sound.play()
    assert sound.is_playing
    assert fake.loops == loops
    assert sound.play_count == 1
    assert sound.stop()
    assert not sound.is_playing


def test_unreadable_sound_is_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    """A sound SDL3_mixer can't load doesn't play."""
    fake = FakeSDL3()
    use_libraries(monkeypatch, libSDL3=fake, libSDL3_mixer=fake)
    monkeypatch.setattr(fake, "MIX_LoadAudio", lambda *_: None, raising=False)
    sound = Sound("missing.wav")
    assert sound.play() is False
    assert sound.is_playing is False
    assert sound.volume == 1


def test_fade_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fading in starts silent and ends at full volume."""
    fake = FakeSDL3()
    use_libraries(monkeypatch, libSDL3=fake, libSDL3_mixer=fake)
    sound = Sound("loop.wav", loop=True)
    sound.play(fade_ms=20)
    deadline = time.monotonic() + 10
    while sound.volume < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    gains = [call[2] for call in fake.calls if call[0] == "MIX_SetTrackGain"]
    assert gains[0] == 0
    assert gains[-1] == pytest.approx(1)


def test_reinit_forgets_the_freed_sounds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sounds of the old mixer are freed by MIX_Quit() and must not be used."""
    fake = FakeSDL3()
    use_libraries(monkeypatch, libSDL3=fake, libSDL3_mixer=fake)
    sound = Sound("a.wav")
    audio.init("SDL", reinit=True)
    assert ("MIX_Quit",) in fake.calls
    assert sound.play() is False
    assert Sound("a.wav").play()


@pytest.mark.skipif(
    sys.platform != "linux"
    or not dlopen("libSDL3.so.0")
    or not dlopen("libSDL3_mixer.so.0"),
    reason="needs SDL3 and SDL3_mixer",
)
def test_real_library(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real libraries play the measurement beep to the end."""
    monkeypatch.setenv("SDL_AUDIO_DRIVER", "dummy")
    audio.init("SDL")
    assert audio._LIB == "SDL3"
    sound = Sound(BEEP)
    assert sound.play()
    assert sound.is_playing
    deadline = time.monotonic() + 10
    while sound.is_playing and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not sound.is_playing


@pytest.mark.skipif(sys.platform != "linux", reason="SDL is only used on Linux")
@pytest.mark.parametrize("version", ["2", "3"])
def test_sigterm_still_ends_the_process(version: str) -> None:
    """SDL must not swallow SIGTERM."""
    script = f"""
import os, signal, sys, time
from displaycal.utils import audio
if {version} == 2:
    audio._init_sdl3 = lambda: False
audio.safe_init("SDL")
if audio._LIB != ("SDL3" if {version} == 3 else "SDL") or audio._LIB_VERSION == "1.2":
    sys.exit(77)
os.kill(os.getpid(), signal.SIGTERM)
time.sleep(1)
"""
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT / "src"),
        "SDL_AUDIODRIVER": "dummy",
        "SDL_AUDIO_DRIVER": "dummy",
    }
    result = sp.run([sys.executable, "-c", script], env=env, timeout=60, check=False)
    if result.returncode == 77:
        pytest.skip(f"needs SDL{version} and its mixer")
    assert result.returncode == -signal.SIGTERM
