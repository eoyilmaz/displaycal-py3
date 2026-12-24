"""The measurement area opens on the display chosen for measuring.

With two displays, the chosen one (the one picked in the main window) isn't
where Qt opens a new window. Run in a process of its own: Qt's offscreen
platform gets two screens there, laid out like a laptop with an external
display on its right. The external one is a 3840x2160 display at 150 %
scaling, which Qt sees as 2560x1440 while Argyll lists it at full size.
"""

import json
import os
import subprocess
import sys
import textwrap

import pytest

pytest.importorskip("qtpy")

SCREENS = {
    "screens": [
        {
            "name": "Built-in Retina Display",
            "x": 0,
            "y": 0,
            "width": 1680,
            "height": 1050,
            "logicalDpi": 96,
            "dpr": 1,
        },
        {
            "name": "TYPE-C",
            "x": 1680,
            "y": 0,
            "width": 3840,
            "height": 2160,
            "logicalDpi": 144,
            "dpr": 1,
        },
    ]
}

CHILD = textwrap.dedent(
    """
    import sys

    from qtpy.QtWidgets import QApplication

    app = QApplication([])

    from DisplayCAL import config
    from DisplayCAL import localization as lang
    from DisplayCAL.config import getcfg, setcfg
    from DisplayCAL.ui import main_window as mw
    from DisplayCAL.worker import Worker

    DISPLAYS = [
        "MacBookPro17,1 @ 0, 0, 1680x1050 [PRIMARY]",
        "TYPE-C @ 1680, 0, 3840x2160",
        "Web @ localhost",
    ]

    def enumerate_displays(self, *args, **kwargs):
        self.displays = list(DISPLAYS)
        self.instruments = []

    Worker.enumerate_displays_and_ports = enumerate_displays
    config.get_display_profile = lambda *a, **k: None
    lang.init()
    window = mw.MainWindow()
    window.worker.displays = list(DISPLAYS)
    setcfg("displays", DISPLAYS)
    setcfg("dimensions.measureframe", "0.5,0.5,1.0")
    setcfg("display.number", int(sys.argv[1]))

    if "--standalone" in sys.argv:
        from DisplayCAL.ui import measure_frame

        frames = []

        class Frame(measure_frame.MeasureFrame):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                frames.append(self)

        measure_frame.MeasureFrame = Frame
        measure_frame.config.initcfg = lambda *a, **k: None

        class App:  # Return from main() with the window still open
            get_or_create = classmethod(lambda cls: cls())
            exec = staticmethod(app.processEvents)

        measure_frame.Application = App
        measure_frame.main()
        frame = frames[0]
    else:
        window._present_measureframe()
        app.processEvents()
        frame = window.measureframe

    if "--drag" in sys.argv:
        # Drag it onto the other display, as the user would
        other = next(
            s
            for s in QApplication.screens()
            if s != QApplication.screenAt(frame.frameGeometry().center())
        )
        target = other.geometry().center()
        frame.move(target.x() - frame.width() // 2, target.y() - frame.height() // 2)
        app.processEvents()
    centre = frame.frameGeometry().center()
    print(QApplication.screenAt(centre).name(), getcfg("display.number"))
    """
)


def _present(tmp_path, display_number, *flags):
    """Show the measurement area for a display, return its screen and display."""
    screens = tmp_path / "screens.json"
    screens.write_text(json.dumps(SCREENS))
    home = tmp_path / "home"
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(
        os.environ,
        # Relative to the child's working directory: Qt splits the platform
        # options at ":", which a Windows drive letter would break
        QT_QPA_PLATFORM=f"offscreen:configfile={screens.name}",
        # Qt's messages, a fatal one included, to stderr (on Windows they
        # otherwise go to the debugger only)
        QT_FORCE_STDERR_LOGGING="1",
        # The same DisplayCAL as the tests, from the other working directory
        PYTHONPATH=os.pathsep.join(
            p for p in (repo, os.environ.get("PYTHONPATH")) if p
        ),
        # Settings in a folder of its own, not the user's
        HOME=str(home),
        USERPROFILE=str(home),
        APPDATA=str(home / "AppData" / "Roaming"),
        LOCALAPPDATA=str(home / "AppData" / "Local"),
        XDG_CACHE_HOME=str(home / ".cache"),
        XDG_CONFIG_HOME=str(home / ".config"),
        XDG_DATA_HOME=str(home / ".local" / "share"),
    )
    for key in (
        "HOME",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
    ):
        os.makedirs(env[key], exist_ok=True)
    result = subprocess.run(
        [sys.executable, "-c", CHILD, str(display_number), *flags],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, (result.returncode, result.stderr[-3000:])
    screen, number = result.stdout.strip().splitlines()[-1].rsplit(" ", 1)
    return screen, int(number)


def test_measurement_area_opens_on_the_chosen_display(tmp_path):
    assert _present(tmp_path, 2) == ("TYPE-C", 2)


def test_measurement_area_on_the_first_display(tmp_path):
    assert _present(tmp_path, 1) == ("Built-in Retina Display", 1)


def test_dragging_onto_a_scaled_display_chooses_it(tmp_path):
    """Its Qt geometry isn't Argyll's, its top-left corner is."""
    assert _present(tmp_path, 1, "--drag") == ("TYPE-C", 2)


def test_dragging_off_a_scaled_display_chooses_the_other(tmp_path):
    assert _present(tmp_path, 2, "--drag") == ("Built-in Retina Display", 1)


@pytest.mark.parametrize(
    "display_number, screen", [(1, "Built-in Retina Display"), (2, "TYPE-C")]
)
def test_standalone_window_opens_on_the_chosen_display(
    tmp_path, display_number, screen
):
    """The window run as a subprocess (Linux) goes there too (#1223)."""
    assert _present(tmp_path, display_number, "--standalone") == (
        screen,
        display_number,
    )
