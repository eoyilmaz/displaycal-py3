"""Headless tests for the Qt madVR/Prisma pattern-generator connection setup.

Exercises ``displaycal.ui.patterngenerator_setup``: the pure
``prisma_upload_filename`` helper, ``PrismaHostDialog``'s discovery/
connectivity-check flow, ``connect_madvr``'s fast/slow/cancel paths,
``connect_patterngenerator``'s dispatch, ``connect_live_patterngenerator``'s
already-connected/wait/cancel paths (Resolve/Web @ localhost/Chromecast, used
by the visual whitepoint editor's live patch streaming), and
``Lut3DAPIInstallController``. Prisma reset and upload exercise loopback HTTP
peers. Tests stub discovery and use fakes for the other pattern generators.
See ``displaycal/ui/MAINFRAME_PORT_PLAN.md``.
"""

import os
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, suppress
from http.client import NotConnected
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

# Run headless: pick the offscreen platform before any Qt import.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

pytest.importorskip("qtpy")

from qtpy.QtCore import QCoreApplication, QEvent, Qt, QTimer  # noqa: E402
from qtpy.QtTest import QTest  # noqa: E402
from qtpy.QtWidgets import QMessageBox, QWidget  # noqa: E402

from displaycal import config  # noqa: E402
from displaycal import localization as lang  # noqa: E402
from displaycal.config import getcfg, setcfg  # noqa: E402
from displaycal.pattern_generators import patterngenerators  # noqa: E402
from displaycal.pattern_generators.patterngenerators import (
    PrismaPatternGeneratorClient,  # noqa: E402
)
from displaycal.ui import patterngenerator_setup as pgs  # noqa: E402
from displaycal.utils.debughelpers import Error, Info  # noqa: E402
from displaycal.worker import Worker  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    """Provide a singleton offscreen QApplication for the test session."""
    from qtpy.QtWidgets import QApplication

    config.initcfg()
    lang.init()
    lang.update_defaults()
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _init_config():
    config.initcfg()
    yield


@pytest.fixture
def worker(qapp):
    return Worker()


@pytest.fixture
def prisma_display(monkeypatch):
    monkeypatch.setattr(config, "get_display_name", lambda *a, **k: "Prisma")
    settings = {
        "patterngenerator.prisma.host": "127.0.0.1",
        "patterngenerator.prisma.port": 80,
        "patterngenerator.prisma.preset": "Custom-1",
        "3dlut.format": "3dl",
    }
    original = {name: getcfg(name, fallback=False, raw=True) for name in settings}
    for name, value in settings.items():
        setcfg(name, value)
    yield
    for name, value in original.items():
        setcfg(name, value)


def _spin_until(qapp, predicate, timeout_s=30.0):
    deadline = time.time() + timeout_s
    while not predicate() and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.005)
    return predicate()


def _join(thread):
    thread.join(5)
    assert not thread.is_alive()


def _record_threads(monkeypatch, module, name):
    """Replace ``module.<name>`` with a subclass recording every instance."""
    created = []
    base = getattr(module, name)

    class _RecordingThread(base):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created.append(self)

    monkeypatch.setattr(module, name, _RecordingThread)
    return created


@contextmanager
def _prisma_reset_peer():
    """Hold the old peer's reset response until the test releases it."""
    resetting = threading.Event()
    release = threading.Event()
    requests = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            requests.append((self.client_address, self.path))
            if self.path == "/window?m=off&sz=10":
                resetting.set()
                release.wait(30)
                body = b'{"off":"Ok"}'
            else:
                body = b'{"win1":"Ok"}'
            try:
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                # A timed-out or cancelled reset can close its socket first.
                pass

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield server.server_port, resetting, release, requests
        finally:
            release.set()
            server.shutdown()
            thread.join(5)
            assert not thread.is_alive()


@contextmanager
def _prisma_upload_peer(close=""):
    """Record every accepted socket and request from a real Prisma upload."""
    connections = []
    requests = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def handle(self):
            if close == "idle" and self.client_address == connections[0]:
                return
            super().handle()

        def do_GET(self):
            requests.append((self.client_address, self.path, b""))
            body = {
                "/Prisma?m=loadPreset&n=Custom-1": b'{"v":{"cube":""}}',
                "/Cube?m=list": b'{"list":"Ok","v":{"tables":[]}}',
                "/window?m=off&sz=10": b'{"off":"Ok"}',
                "/Prisma?m=setPrismaVue&a=0&t=null": b'{"setPrismaVue":"Ok"}',
            }.get(self.path, b'{"setCube":"Ok"}')
            self.reply(body)

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append((self.client_address, self.path, body))
            if close == "upload":
                self.close_connection = True
                return
            self.reply(b"")

        def reply(self, body):
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            if close == "response":
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        def get_request(self):
            sock, address = super().get_request()
            connections.append(address)
            return sock, address

    with Server(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield server.server_port, connections, requests
        finally:
            server.shutdown()
            _join(thread)


@pytest.mark.parametrize("previous", [None, "same-peer", "other-peer"])
def test_prisma_install_without_checked_connection(
    worker, tmp_path, prisma_display, previous
):
    lut_path = tmp_path / "direct.3dl"
    lut_path.write_bytes(b"prisma LUT test data")

    with (
        _prisma_upload_peer() as (port, connections, requests),
        _prisma_upload_peer() as (old_port, _, old_requests),
    ):
        setcfg("patterngenerator.prisma.port", port)
        if previous is not None:
            client = PrismaPatternGeneratorClient(
                "127.0.0.1", old_port if previous == "other-peer" else port
            )
            worker.patterngenerator = client
            client.connect()
            old = client.conn
            client.port = port
        try:
            result = worker.install_3dlut(str(lut_path), "direct.3dl")
            assert isinstance(result, Info)
            assert len(connections) == (2 if previous == "same-peer" else 1)
            assert {address for address, _, _ in requests} == {connections[-1]}
            assert requests[0][1] == "/Prisma?m=loadPreset&n=Custom-1"
            assert requests[-2][1] == "/Prisma?m=setCube&n=direct.3dl&f=null"
            if previous is not None:
                assert old.sock is None
                assert old_requests == []
        finally:
            if worker.patterngenerator is not None:
                worker.patterngenerator.disconnect_client()


@pytest.mark.parametrize("change", ["replace-connection", "change-endpoint"])
def test_prisma_install_rejects_a_changed_handoff(
    worker, tmp_path, prisma_display, change
):
    with _prisma_upload_peer() as (port, _, requests):
        client = PrismaPatternGeneratorClient("127.0.0.1", port)
        worker.patterngenerator = client
        checked = client.open_connection(client.host)
        client.adopt_connection(checked)
        if change == "replace-connection":
            client.connect()
        else:
            client.port = port - 1
        current = client.conn
        try:
            result = worker.install_3dlut(
                str(tmp_path / "unused.3dl"), "unused.3dl", prisma_connection=checked
            )
            assert isinstance(result, NotConnected)
            assert client.conn is current
            assert requests == []
        finally:
            client.disconnect_client()


def test_prisma_host_check_does_not_retire_newer_connection(
    prisma_display, monkeypatch
):
    with _prisma_upload_peer() as (port, _, requests):
        client = PrismaPatternGeneratorClient("127.0.0.1", port)
        client.connect()
        candidate_ready = threading.Event()
        resume_check = threading.Event()
        open_connection = client.open_connection
        candidates = []

        def open_candidate(ip):
            connection = open_connection(ip)
            if threading.current_thread().name == "PrismaHostCheck":
                candidates.append(connection)
                candidate_ready.set()
                resume_check.wait(5)
            return connection

        monkeypatch.setattr(client, "open_connection", open_candidate)
        threads = _record_threads(monkeypatch, pgs, "Thread")
        check = pgs._PrismaHostCheck(client)
        try:
            check.start(client.host)
            assert candidate_ready.wait(5)
            client.connect()
            replacement = client.conn
            resume_check.set()
            _join(threads[0])
            result = check.take_result()
            assert isinstance(result, OSError)
            assert client.conn is replacement
            assert replacement.sock is not None
            assert candidates[0].sock is None
            assert requests == []
        finally:
            resume_check.set()
            for thread in threads:
                _join(thread)
            for candidate in candidates:
                candidate.close()
            client.disconnect_client()


@pytest.mark.parametrize("replace", [False, True])
def test_prisma_upload_rechecks_owner_after_waiting_for_connection(
    worker, tmp_path, prisma_display, monkeypatch, replace
):
    path = tmp_path / "test.3dl"
    path.write_bytes(b"test LUT")
    with _prisma_upload_peer() as (port, _, requests):
        client = PrismaPatternGeneratorClient("127.0.0.1", port)
        replacement = PrismaPatternGeneratorClient(client.host, port)
        worker.patterngenerator = client
        client.connect()
        checked = client.conn
        waiting = threading.Event()
        upload_connection = client.lut_upload_connection
        results = []

        def observe_connection_wait(*args, **kwargs):
            waiting.set()
            return upload_connection(*args, **kwargs)

        def install():
            results.append(
                worker.install_3dlut(str(path), path.name, prisma_connection=checked)
            )

        monkeypatch.setattr(client, "lut_upload_connection", observe_connection_wait)
        thread = threading.Thread(target=install)
        try:
            with client._connection_lock:
                thread.start()
                assert waiting.wait(5)
                if replace:
                    worker.patterngenerator = replacement
            _join(thread)
            assert client.conn is checked
            if replace:
                assert isinstance(results[0], NotConnected)
                assert requests == []
            else:
                assert isinstance(results[0], Info)
                assert [request for _, request, _ in requests].count("/fwupload") == 1
        finally:
            _join(thread)
            client.disconnect_client()


def test_prisma_client_cannot_be_replaced_during_upload(
    worker, tmp_path, prisma_display, monkeypatch
):
    path = tmp_path / "test.3dl"
    path.write_bytes(b"test LUT")
    with _prisma_upload_peer() as (port, _, requests):
        client = PrismaPatternGeneratorClient("127.0.0.1", port)
        replacement = PrismaPatternGeneratorClient(client.host, port)
        worker.patterngenerator = client
        client.connect()
        install = worker._install_prisma_3dlut
        uploading = threading.Event()
        resume_upload = threading.Event()
        results = []

        def pause_upload(*args, **kwargs):
            uploading.set()
            assert resume_upload.wait(5)
            install(*args, **kwargs)

        def upload():
            results.append(
                worker.install_3dlut(
                    str(path), path.name, prisma_connection=client.conn
                )
            )

        monkeypatch.setattr(worker, "_install_prisma_3dlut", pause_upload)
        thread = threading.Thread(target=upload)
        thread.start()
        try:
            assert uploading.wait(5)
            with pytest.raises(OSError, match="Prisma LUT upload"):
                worker.patterngenerator = replacement
            assert worker.patterngenerator is client
            resume_upload.set()
            _join(thread)
            assert isinstance(results[0], Info)
            assert [request for _, request, _ in requests].count("/fwupload") == 1
            worker.patterngenerator = replacement
            assert worker.patterngenerator is replacement
        finally:
            resume_upload.set()
            _join(thread)
            client.disconnect_client()


class _FakePatternGenerator:
    """Minimal stand-in for ``PrismaPatternGeneratorClient``."""

    def __init__(self) -> None:
        self.listening = False
        self.host = None
        self.connected = False
        self._handlers: dict = {}

    def bind(self, event_name, handler) -> None:
        self._handlers.setdefault(event_name, []).append(handler)

    def unbind(self, event_name, handler):
        handlers = self._handlers.get(event_name, [])
        if handler in handlers:
            handlers.remove(handler)

    def disconnect_client(self, *, cancelled=None, expected_connection=None) -> None:
        if cancelled is None or not cancelled():
            self.listening = False

    def listen(self, *, cancelled=None) -> None:
        if cancelled is None or not cancelled():
            self.listening = True

    def announce(self) -> None:
        pass

    def open_connection(self, ip):
        self.connected = True
        return SimpleNamespace(host=ip, close=lambda: None)

    def adopt_connection(self, connection):
        self.host = self.ip = connection.host
        self.conn = connection

    def emit_client_added(self, name: str) -> None:
        for handler in self._handlers.get("on_client_added", []):
            handler((None, {"name": name}))


class TestPrismaUploadFilename:
    def test_uses_input_profile_basename(self, worker, tmp_path):
        setcfg("3dlut.input.profile", "/some/path/MyProfile.icc")
        lut_path = tmp_path / "lut.3dlut"
        lut_path.write_bytes(b"x")

        filename = pgs.prisma_upload_filename(str(lut_path))

        assert filename.startswith("MyProfile-")
        assert filename.endswith(".3dl")

    def test_shortens_known_gamut_presets(self, worker, tmp_path):
        setcfg("3dlut.input.profile", "/some/path/SMPTE_RP145_NTSC.icc")
        lut_path = tmp_path / "lut.3dlut"
        lut_path.write_bytes(b"x")

        filename = pgs.prisma_upload_filename(str(lut_path))

        assert filename.startswith("NTSC-")


class TestPrismaHostDialog:
    @pytest.fixture(autouse=True)
    def _preserve_prisma_preferences(self):
        settings = ("patterngenerator.prisma.host", "patterngenerator.prisma.preset")
        original = {name: getcfg(name, fallback=False, raw=True) for name in settings}
        yield
        for name, value in original.items():
            setcfg(name, value)

    def test_discovered_client_added_to_combo(self, qapp, worker):
        fake_pg = _FakePatternGenerator()
        worker.patterngenerator = fake_pg
        dialog = pgs.PrismaHostDialog(worker, "title", upload=False, parent=None)
        # The ".local" mDNS suffix is only appended off Windows (see
        # PrismaHostDialog's on_client_added: `sys.platform != "win32"`).
        expected = "myhost" if sys.platform == "win32" else "myhost.local"
        try:
            fake_pg.emit_client_added("myhost")
            assert dialog.host_ctrl.findText(expected) >= 0
            assert dialog.host_ctrl.currentText() == expected
        finally:
            fake_pg.listening = False

    @pytest.mark.parametrize("select_text", [False, True])
    def test_first_advertisement_preserves_typed_host(self, qapp, worker, select_text):
        fake_pg = _FakePatternGenerator()
        worker.patterngenerator = fake_pg
        setcfg("patterngenerator.prisma.host", None)
        dialog = pgs.PrismaHostDialog(worker, "title", upload=False)
        _join(dialog._discover_thread)
        dialog.host_ctrl.setEditText("typed.local")
        editor = dialog.host_ctrl.lineEdit()
        editor.setCursorPosition(3)
        if select_text:
            editor.setSelection(6, -3)

        fake_pg.emit_client_added("discovered")

        assert dialog.host_ctrl.currentText() == "typed.local"
        assert editor.cursorPosition() == 3
        assert editor.selectedText() == ("ed." if select_text else "")
        QTest.keyClick(editor, Qt.Key_Down)
        expected = "discovered" if sys.platform == "win32" else "discovered.local"
        assert dialog.host_ctrl.currentText() == expected

    def test_discovery_relay_tolerates_signal_during_teardown(
        self, qapp, worker, monkeypatch
    ):
        client = PrismaPatternGeneratorClient("previous.local")
        worker.patterngenerator = client
        monkeypatch.setattr(client, "listen", lambda **kwargs: None)
        monkeypatch.setattr(client, "announce", lambda: None)
        dialog = pgs.PrismaHostDialog(worker, "title", upload=False)
        _join(dialog._discover_thread)

        def invalid_signal(name):
            raise TypeError("signal only accepts 0 argument(s), 1 given")

        monkeypatch.setattr(
            dialog, "_client_discovered", SimpleNamespace(emit=invalid_signal)
        )
        received = []
        client.bind("on_client_added", received.append)

        event = (None, {"name": "discovered"})
        client._dispatch_event("on_client_added", event)

        assert received == [event]

    @pytest.mark.parametrize("destroy_parent", [False, True])
    def test_closed_dialog_no_longer_receives_discovery(
        self, qapp, worker, monkeypatch, destroy_parent
    ):
        client = PrismaPatternGeneratorClient("previous.local")
        worker.patterngenerator = client
        monkeypatch.setattr(client, "listen", lambda **kwargs: None)
        monkeypatch.setattr(client, "announce", lambda: None)
        other_events = []
        client.bind("on_client_added", other_events.append)
        parent = QWidget()
        first = pgs.PrismaHostDialog(worker, "title", upload=False, parent=parent)
        _join(first._discover_thread)

        def advertise(name):
            client._dispatch_event("on_client_added", (None, {"name": name}))

        if destroy_parent:
            parent.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        else:
            # Queue delivery from the discovery thread before closing.
            announcer = threading.Thread(target=advertise, args=("queued",))
            announcer.start()
            announcer.join(5)
            assert not announcer.is_alive()
            first.reject()
            qapp.processEvents()
            queued = "queued" if sys.platform == "win32" else "queued.local"
            assert first.host_ctrl.findText(queued) == -1

        second = pgs.PrismaHostDialog(worker, "title", upload=False)
        _join(second._discover_thread)
        if not destroy_parent:
            parent.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        advertise("discovered")
        expected = "discovered" if sys.platform == "win32" else "discovered.local"
        assert second.host_ctrl.findText(expected) >= 0
        assert other_events[-1] == (None, {"name": "discovered"})
        assert len(client._event_handlers["on_client_added"]) == 2

    def test_check_and_accept_success(self, qapp, worker, monkeypatch):
        fake_pg = _FakePatternGenerator()
        worker.patterngenerator = fake_pg
        monkeypatch.setattr(pgs.socket, "gethostbyname", lambda host: "1.2.3.4")
        dialog = pgs.PrismaHostDialog(worker, "title", upload=False, parent=None)
        dialog.host_ctrl.setCurrentText("prisma.local")

        dialog._check_and_accept()

        assert _spin_until(qapp, lambda: dialog.result() == pgs.QDialog.Accepted)
        assert fake_pg.host == "1.2.3.4"
        assert fake_pg.connected is True
        assert getcfg("patterngenerator.prisma.host") == "prisma.local"

    @pytest.mark.parametrize(
        "outcome", ["accept", "cancel", "destroy", "retry", "timeout"]
    )
    def test_reset_keeps_gui_responsive_before_adoption(
        self, qapp, worker, monkeypatch, outcome
    ):
        host = "127.0.0.1"
        setcfg("patterngenerator.prisma.host", "previous.local")
        if outcome != "timeout":
            # Widgets left by earlier tests can block the event loop for longer
            # than the real limit, only the peer may end the reset here.
            monkeypatch.setattr(patterngenerators, "PRISMA_RESET_TIMEOUT", 30)
        with _prisma_reset_peer() as (port, resetting, release, requests):
            client = PrismaPatternGeneratorClient(host, port)
            worker.patterngenerator = client
            monkeypatch.setattr(client, "listen", lambda **kwargs: None)
            monkeypatch.setattr(client, "announce", lambda: None)
            client.connect()
            old = client.conn
            old_address = old.sock.getsockname()
            checked = []
            checks = []
            open_connection = client.open_connection

            def track_connection(*args, **kwargs):
                connection = open_connection(*args, **kwargs)
                checks.append(threading.current_thread())
                checked.append(connection)
                return connection

            monkeypatch.setattr(client, "open_connection", track_connection)
            parent = QWidget()
            dialog = pgs.PrismaHostDialog(worker, "title", upload=False, parent=parent)
            dialog.host_ctrl.setCurrentText(host)
            results = []
            dialog.finished.connect(results.append)

            heartbeats = []
            timer = QTimer()

            def heartbeat():
                if resetting.is_set():
                    heartbeats.append(checks[0].is_alive())

            timer.timeout.connect(heartbeat)
            timer.start(25)
            try:
                dialog._check_and_accept()
                assert _spin_until(qapp, lambda: heartbeats)
                if outcome != "timeout":
                    # The GUI ran while the check thread was still in the reset.
                    assert heartbeats[0]
                    assert results == []
                    assert getattr(client, "conn", None) is not checked[0]
                assert requests == [(old_address, "/window?m=off&sz=10")]

                if outcome == "accept":
                    release.set()
                elif outcome in ("cancel", "retry"):
                    dialog.buttons.button(pgs.QDialogButtonBox.Cancel).click()
                    assert results == [pgs.QDialog.Rejected]
                elif outcome == "destroy":
                    parent.deleteLater()
                    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                if outcome == "retry":
                    retry = pgs.PrismaHostDialog(
                        worker, "title", upload=False, parent=parent
                    )
                    retry.host_ctrl.setCurrentText(host)
                    retry._check_and_accept()
                    assert _spin_until(qapp, lambda: len(checked) == 2)
                    assert not _spin_until(
                        qapp,
                        lambda: retry.result() == pgs.QDialog.Accepted,
                        timeout_s=0.1,
                    )
                    assert requests == [(old_address, "/window?m=off&sz=10")]
                    release.set()
                    assert _spin_until(
                        qapp, lambda: retry.result() == pgs.QDialog.Accepted
                    )
                    assert checked[0].sock is None
                    assert client.conn is checked[1]
                    assert requests == [(old_address, "/window?m=off&sz=10")]
                elif outcome in ("cancel", "destroy"):
                    release.set()
                    assert _spin_until(qapp, lambda: checked[0].sock is None)
                    assert old.sock is None
                    assert getattr(client, "conn", None) is None
                    assert getcfg("patterngenerator.prisma.host") == "previous.local"
                    assert pgs.QDialog.Accepted not in results
                else:
                    assert _spin_until(qapp, lambda: results)
                    assert results == [pgs.QDialog.Accepted]
                    assert old.sock is None
                    assert client.conn is checked[0]
                    assert getcfg("patterngenerator.prisma.host") == host
                    new_address = client.conn.sock.getsockname()
                    client.invoke("window", "win1")
                    assert requests == [
                        (old_address, "/window?m=off&sz=10"),
                        (new_address, "/window?m=win1"),
                    ]
            finally:
                timer.stop()
                # A failed case must not leave its dialog polling, it would save
                # its host during the next test.
                with suppress(RuntimeError):
                    parent.deleteLater()
                    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                release.set()
                for thread in checks:
                    _join(thread)
                for connection in checked:
                    connection.close()
                old.close()
                if hasattr(client, "conn"):
                    del client.conn

    @pytest.mark.parametrize("outcome", ["cancel", "destroy", "destroy_with_result"])
    def test_closing_dialog_discards_unadopted_connection(
        self, qapp, worker, monkeypatch, tmp_path, outcome
    ):
        fake_pg = _FakePatternGenerator()
        worker.patterngenerator = fake_pg
        entered = threading.Event()
        release = threading.Event()
        closed = threading.Event()
        checks = []

        open_connection = fake_pg.open_connection

        def connect(ip):
            checks.append(threading.current_thread())
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test did not release the connection")
            connection = open_connection(ip)
            connection.close = closed.set
            return connection

        monkeypatch.setattr(fake_pg, "open_connection", connect)
        monkeypatch.setattr(pgs.socket, "gethostbyname", lambda host: "1.2.3.4")
        setcfg("patterngenerator.prisma.host", "previous.local")
        presets = config.VALID_VALUES["patterngenerator.prisma.preset"]
        setcfg("patterngenerator.prisma.preset", presets[0])
        lut_path = tmp_path / "lut.3dlut"
        lut_path.write_bytes(b"x")
        parent = QWidget()
        dialog = pgs.PrismaHostDialog(worker, "title", True, str(lut_path), parent)
        _join(dialog._discover_thread)
        dialog.host_ctrl.setCurrentText("cancelled.local")
        dialog.preset_ctrl.setCurrentText(presets[-1])
        results = []
        dialog.finished.connect(results.append)
        dialog._check_and_accept()
        try:
            assert entered.wait(5)
            if outcome == "cancel":
                dialog.buttons.button(pgs.QDialogButtonBox.Cancel).click()
                assert results == [pgs.QDialog.Rejected]
            else:
                if outcome == "destroy_with_result":
                    release.set()
                    _join(checks[0])
                    assert not closed.is_set()
                parent.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        finally:
            release.set()
            for thread in checks:
                _join(thread)

        assert fake_pg.connected
        assert closed.is_set()
        assert pgs.QDialog.Accepted not in results
        assert not hasattr(fake_pg, "conn")
        assert getcfg("patterngenerator.prisma.host") == "previous.local"
        assert getcfg("patterngenerator.prisma.preset") == presets[0]

    def test_cancelled_connection_is_closed_without_touching_another_attempt(
        self, qapp, worker, monkeypatch
    ):
        first_ip, second_ip = "192.0.2.1", "192.0.2.2"
        entered = threading.Event()
        release = threading.Event()
        connections = {}
        checks = []

        class Connection:
            def __init__(self, host, port):
                self.host = host
                self.closed = False
                connections[host] = self

            def connect(self):
                if self.host == first_ip:
                    checks.append(threading.current_thread())
                    entered.set()
                    if not release.wait(5):
                        raise TimeoutError("test did not release the connection")

            def close(self):
                self.closed = True

        client = PrismaPatternGeneratorClient("previous.local")
        previous_connection = Connection("192.0.2.3", 80)
        client.conn = previous_connection
        worker.patterngenerator = client
        monkeypatch.setattr(client, "listen", lambda **kwargs: None)
        monkeypatch.setattr(client, "announce", lambda: None)
        monkeypatch.setattr(client, "_shutdown", lambda connection: None)
        monkeypatch.setattr("http.client.HTTPConnection", Connection)
        monkeypatch.setattr(
            pgs.socket,
            "gethostbyname",
            {
                "first.local": first_ip,
                "second.local": second_ip,
                first_ip: first_ip,
                second_ip: second_ip,
            }.__getitem__,
        )
        first = pgs.PrismaHostDialog(worker, "title", upload=False)
        first.host_ctrl.setCurrentText("first.local")
        first._check_and_accept()
        second = None
        try:
            assert entered.wait(5)
            first.reject()
            assert client.host == "previous.local"
            assert client.conn is previous_connection
            assert not previous_connection.closed
            second = pgs.PrismaHostDialog(worker, "title", upload=False)
            second.host_ctrl.setCurrentText("second.local")
            second._check_and_accept()
            assert _spin_until(qapp, lambda: second.result() == pgs.QDialog.Accepted)
            assert client.conn is connections[second_ip]
        finally:
            release.set()
            for thread in checks:
                _join(thread)
            _join(first._discover_thread)
            if second is not None:
                _join(second._discover_thread)

        assert connections[first_ip].closed
        assert previous_connection.closed
        assert not connections[second_ip].closed
        assert client.conn is connections[second_ip]
        assert getcfg("patterngenerator.prisma.host") == "second.local"

    def test_check_and_accept_failure_shows_error_and_reenables_ok(
        self, qapp, worker, monkeypatch
    ):
        fake_pg = _FakePatternGenerator()
        worker.patterngenerator = fake_pg

        def _raise(host):
            raise socket.gaierror("lookup failed")

        monkeypatch.setattr(pgs.socket, "gethostbyname", _raise)
        dialog = pgs.PrismaHostDialog(worker, "title", upload=False, parent=None)
        dialog.host_ctrl.setCurrentText("bad-host")
        dialog.show()
        dialog.activateWindow()
        dialog.host_ctrl.setFocus()
        qapp.processEvents()

        try:
            dialog._check_and_accept()

            assert _spin_until(
                qapp, lambda: dialog.error_label.text() != lang.getstr("please_wait")
            )
            assert dialog.error_label.text() == lang.getstr(
                "host.invalid.lookup_failed"
            )
            assert dialog.result() != pgs.QDialog.Accepted
            assert dialog.buttons.button(pgs.QDialogButtonBox.Ok).isEnabled()
            dialog.host_ctrl.lineEdit().setCursorPosition(len("bad-host"))
            QTest.keyClicks(qapp.focusWidget(), "x")
            assert dialog.host_ctrl.currentText() == "bad-hostx"

            monkeypatch.setattr(pgs.socket, "gethostbyname", lambda host: "1.2.3.4")
            QTest.keyClick(qapp.focusWidget(), Qt.Key_Return)
            assert _spin_until(qapp, lambda: dialog.result() == pgs.QDialog.Accepted)
            assert getcfg("patterngenerator.prisma.host") == "bad-hostx"
        finally:
            dialog.reject()
            _join(dialog._discover_thread)

    def test_upload_shows_preset_and_filename(self, qapp, worker, tmp_path):
        fake_pg = _FakePatternGenerator()
        worker.patterngenerator = fake_pg
        setcfg("3dlut.input.profile", "/some/path/MyProfile.icc")
        lut_path = tmp_path / "lut.3dlut"
        lut_path.write_bytes(b"x")

        dialog = pgs.PrismaHostDialog(
            worker, "title", upload=True, lut3d_path=str(lut_path), parent=None
        )

        assert dialog.preset_ctrl is not None
        assert dialog.filename.startswith("MyProfile-")

    def test_accept_persists_selected_preset(self, qapp, worker, monkeypatch, tmp_path):
        fake_pg = _FakePatternGenerator()
        worker.patterngenerator = fake_pg
        setcfg("3dlut.input.profile", "/some/path/MyProfile.icc")
        lut_path = tmp_path / "lut.3dlut"
        lut_path.write_bytes(b"x")
        monkeypatch.setattr(pgs.socket, "gethostbyname", lambda host: "1.2.3.4")
        dialog = pgs.PrismaHostDialog(
            worker, "title", upload=True, lut3d_path=str(lut_path), parent=None
        )
        dialog.host_ctrl.setCurrentText("prisma.local")
        presets = config.VALID_VALUES["patterngenerator.prisma.preset"]
        dialog.preset_ctrl.setCurrentText(presets[-1])

        dialog._check_and_accept()

        assert _spin_until(qapp, lambda: dialog.result() == pgs.QDialog.Accepted)
        assert getcfg("patterngenerator.prisma.preset") == presets[-1]


class TestConnectMadvr:
    def test_fast_success(self, qapp, worker, monkeypatch):
        monkeypatch.setattr(worker, "madtpg_connect", lambda: True)

        result = pgs.connect_madvr(worker, None, "title")

        assert result is True

    def test_fast_failure_shows_error(self, qapp, worker, monkeypatch):
        monkeypatch.setattr(worker, "madtpg_connect", lambda: False)
        shown = []
        monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: shown.append(a[2]))

        result = pgs.connect_madvr(worker, None, "title")

        assert result is False
        assert shown == [lang.getstr("madtpg.launch.failure")]

    def test_slow_success_shows_and_closes_wait_dialog(self, qapp, worker, monkeypatch):
        def _slow_connect():
            time.sleep(0.3)
            return True

        monkeypatch.setattr(worker, "madtpg_connect", _slow_connect)

        result = pgs.connect_madvr(worker, None, "title")

        assert result is True

    def test_slow_cancel_returns_none(self, qapp, worker, monkeypatch):
        # Block the connect thread until the dialog has emitted `canceled`, so
        # it can't finish before `exec_()` however slow the runner is (#1169).
        cancel_emitted = threading.Event()

        def _slow_connect():
            cancel_emitted.wait(timeout=10)
            return True

        monkeypatch.setattr(worker, "madtpg_connect", _slow_connect)

        def _fake_exec(self):
            self.canceled.emit()
            cancel_emitted.set()
            return 0

        monkeypatch.setattr(pgs.QProgressDialog, "exec_", _fake_exec)

        result = pgs.connect_madvr(worker, None, "title")

        assert result is None


class TestConnectPatterngenerator:
    def test_prisma_dispatches_to_dialog(self, qapp, worker, monkeypatch):
        monkeypatch.setattr(pgs.config, "get_display_name", lambda *a, **k: "Prisma")

        def _fake_exec(self):
            self.host_ctrl.setCurrentText("prisma.local")
            return pgs.QDialog.Accepted

        monkeypatch.setattr(pgs.PrismaHostDialog, "exec_", _fake_exec)
        worker.patterngenerator = _FakePatternGenerator()

        result = pgs.connect_patterngenerator(worker, None, "title", upload=False)

        assert result is True

    def test_prisma_cancelled_returns_none(self, qapp, worker, monkeypatch):
        monkeypatch.setattr(pgs.config, "get_display_name", lambda *a, **k: "Prisma")
        monkeypatch.setattr(
            pgs.PrismaHostDialog, "exec_", lambda self: pgs.QDialog.Rejected
        )
        worker.patterngenerator = _FakePatternGenerator()

        result = pgs.connect_patterngenerator(worker, None, "title")

        assert result is None

    def test_madvr_dispatches_to_connect_madvr(self, qapp, worker, monkeypatch):
        monkeypatch.setattr(pgs.config, "get_display_name", lambda *a, **k: "madVR")
        calls = []
        monkeypatch.setattr(
            pgs,
            "connect_madvr",
            lambda w, parent, title: calls.append((w, parent, title)) or True,
        )

        result = pgs.connect_patterngenerator(worker, "parent", "title")

        assert result is True
        assert calls == [(worker, "parent", "title")]

    def test_unsupported_display_returns_false(self, qapp, worker, monkeypatch):
        monkeypatch.setattr(pgs.config, "get_display_name", lambda *a, **k: "Resolve")

        result = pgs.connect_patterngenerator(worker, None, "title")

        assert result is False


class _FakeLivePatternGenerator:
    """Minimal stand-in for a Resolve/Web/Chromecast server-style client.

    Those classes signal "connected" by having ``wait()`` set a ``conn``
    attribute (absent until then), unlike Prisma's ``connect()``-based
    ``GenHTTPPatternGeneratorClient``.
    """

    def __init__(self, wait_func=None) -> None:
        self.listening = False
        self._wait_func = wait_func or (lambda pg: None)

    def wait(self) -> None:
        self._wait_func(self)


class TestConnectLivePatterngenerator:
    def test_already_connected_skips_dialog(self, qapp, worker, monkeypatch):
        fake_pg = _FakeLivePatternGenerator()
        fake_pg.conn = True
        monkeypatch.setattr(worker, "setup_patterngenerator", lambda logfile=None: None)
        worker.patterngenerator = fake_pg
        monkeypatch.setattr(
            pgs.QProgressDialog,
            "exec_",
            lambda self: (_ for _ in ()).throw(AssertionError("dialog shown")),
        )

        result = pgs.connect_live_patterngenerator(worker, None, "title")

        assert result is True

    def test_setup_exception_shows_critical_and_returns_false(
        self, qapp, worker, monkeypatch
    ):
        def _raise(logfile=None):
            raise Error("boom")

        monkeypatch.setattr(worker, "setup_patterngenerator", _raise)
        shown = []
        monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: shown.append(a[2]))

        result = pgs.connect_live_patterngenerator(worker, None, "title")

        assert result is False
        assert shown == ["boom"]

    def test_wait_success_returns_true(self, qapp, worker, monkeypatch):
        def _wait(pg):
            time.sleep(0.1)
            pg.conn = True

        fake_pg = _FakeLivePatternGenerator(_wait)
        monkeypatch.setattr(
            worker,
            "setup_patterngenerator",
            lambda logfile=None: setattr(worker, "patterngenerator", fake_pg),
        )

        result = pgs.connect_live_patterngenerator(worker, None, "title")

        assert result is True
        assert hasattr(fake_pg, "conn")

    def test_wait_failure_shows_error_and_returns_false(
        self, qapp, worker, monkeypatch
    ):
        def _wait(pg):
            raise OSError("connection refused")

        fake_pg = _FakeLivePatternGenerator(_wait)
        monkeypatch.setattr(
            worker,
            "setup_patterngenerator",
            lambda logfile=None: setattr(worker, "patterngenerator", fake_pg),
        )
        shown = []
        monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: shown.append(a[2]))

        result = pgs.connect_live_patterngenerator(worker, None, "title")

        assert result is False
        assert shown == ["connection refused"]

    def test_cancel_stops_listening_and_returns_false(self, qapp, worker, monkeypatch):
        def _wait(pg):
            time.sleep(0.3)
            pg.conn = True

        fake_pg = _FakeLivePatternGenerator(_wait)
        monkeypatch.setattr(
            worker,
            "setup_patterngenerator",
            lambda logfile=None: setattr(worker, "patterngenerator", fake_pg),
        )

        def _fake_exec(self):
            self.canceled.emit()
            return 0

        monkeypatch.setattr(pgs.QProgressDialog, "exec_", _fake_exec)

        result = pgs.connect_live_patterngenerator(worker, None, "title")

        assert result is False
        assert fake_pg.listening is False


class TestLut3DAPIInstallController:
    @pytest.mark.parametrize("phase", ["connect", "success", "error"])
    def test_parent_destroyed_while_dialog_is_open(
        self, qapp, worker, monkeypatch, phase
    ):
        parent = QWidget()
        controller = pgs.Lut3DAPIInstallController(
            worker, "/tmp/lut.3dlut", False, parent
        )
        completed = []
        dialogs = []
        controller.finished.connect(lambda: completed.append(True))

        def close_parent(*args, **kwargs):
            dialogs.append(True)
            parent.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

        if phase == "connect":
            monkeypatch.setattr(pgs, "connect_patterngenerator", close_parent)
            controller.run()
        elif phase == "success":
            monkeypatch.setattr(pgs.message_box, "information", close_parent)
            controller._on_install_done(Info("installed"))
        else:
            monkeypatch.setattr(pgs.message_box, "critical", close_parent)
            controller._on_install_done(OSError("upload failed"))

        assert dialogs == [True]
        assert completed == []

    def test_cancelled_connect_finishes_without_install(
        self, qapp, worker, monkeypatch
    ):
        monkeypatch.setattr(pgs, "connect_patterngenerator", lambda *a, **k: None)
        installed = []
        monkeypatch.setattr(
            worker, "install_3dlut", lambda *a, **k: installed.append(True)
        )
        controller = pgs.Lut3DAPIInstallController(
            worker, "/tmp/lut.3dlut", False, None
        )
        results = []
        controller.finished.connect(lambda: results.append(True))

        controller.run()

        assert results == [True]
        assert installed == []

    def test_failed_connect_finishes_without_install(self, qapp, worker, monkeypatch):
        monkeypatch.setattr(pgs, "connect_patterngenerator", lambda *a, **k: False)
        installed = []
        monkeypatch.setattr(
            worker, "install_3dlut", lambda *a, **k: installed.append(True)
        )
        controller = pgs.Lut3DAPIInstallController(
            worker, "/tmp/lut.3dlut", False, None
        )
        results = []
        controller.finished.connect(lambda: results.append(True))

        controller.run()

        assert results == [True]
        assert installed == []

    def test_successful_install_shows_info_message(self, qapp, worker, monkeypatch):
        monkeypatch.setattr(pgs, "connect_patterngenerator", lambda *a, **k: True)
        monkeypatch.setattr(
            worker, "install_3dlut", lambda path, filename: Info("done")
        )
        shown = []
        monkeypatch.setattr(
            QMessageBox, "information", lambda *a, **k: shown.append(a[2])
        )
        controller = pgs.Lut3DAPIInstallController(
            worker, "/tmp/lut.3dlut", False, None
        )
        results = []
        controller.finished.connect(lambda: results.append(True))

        controller.run()

        assert _spin_until(qapp, lambda: results)
        assert shown == ["done"]

    def test_prisma_install_passes_upload_filename(self, qapp, worker, monkeypatch):
        connection = object()
        monkeypatch.setattr(
            pgs,
            "connect_patterngenerator",
            lambda *a, **k: pgs._PrismaUpload("upload.3dl", connection),
        )
        received = []
        monkeypatch.setattr(
            worker,
            "install_3dlut",
            lambda path, filename, *, prisma_connection: (
                received.append((path, filename, prisma_connection)) or Info("ok")
            ),
        )
        monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
        controller = pgs.Lut3DAPIInstallController(worker, "/tmp/lut.3dlut", True, None)
        results = []
        controller.finished.connect(lambda: results.append(True))

        controller.run()

        assert _spin_until(qapp, lambda: results)
        assert received == [("/tmp/lut.3dlut", "upload.3dl", connection)]

    @pytest.mark.parametrize("close", ["", "idle", "response", "upload"])
    def test_prisma_install_uses_checked_connection(
        self, qapp, worker, monkeypatch, tmp_path, prisma_display, close
    ):
        lut_path = tmp_path / "test.3dl"
        lut_path.write_bytes(b"prisma LUT test data")
        filename = pgs.prisma_upload_filename(str(lut_path))
        exec_dialog = pgs.PrismaHostDialog.exec_
        checked = []
        shown = []

        def choose_host(dialog):
            dialog.accepted.connect(
                lambda: checked.append(worker.patterngenerator.conn.sock.getsockname())
            )
            QTimer.singleShot(0, dialog._check_and_accept)
            return exec_dialog(dialog)

        monkeypatch.setattr(pgs.PrismaHostDialog, "exec_", choose_host)
        monkeypatch.setattr(
            QMessageBox, "information", lambda *a: shown.append(("info", a[2]))
        )
        monkeypatch.setattr(
            QMessageBox, "critical", lambda *a: shown.append(("error", a[2]))
        )
        threads = _record_threads(monkeypatch, pgs, "Thread")
        with _prisma_upload_peer(close) as (port, connections, requests):
            client = PrismaPatternGeneratorClient("127.0.0.1", port)
            worker.patterngenerator = client
            monkeypatch.setattr(client, "listen", lambda **kwargs: None)
            monkeypatch.setattr(client, "announce", lambda: None)
            controller = pgs.Lut3DAPIInstallController(worker, str(lut_path), True)
            finished = []
            controller.finished.connect(lambda: finished.append(True))
            try:
                controller.run()
                assert _spin_until(qapp, lambda: finished)
                assert checked == connections[:1]
                assert requests[0][:2] == (
                    connections[1 if close == "idle" else 0],
                    "/Prisma?m=loadPreset&n=Custom-1",
                )
                expected_paths = [
                    "/Prisma?m=loadPreset&n=Custom-1",
                    "/Cube?m=list",
                    "/fwupload",
                ]
                if close == "upload":
                    assert shown[0][0] == "error"
                    assert not hasattr(client, "conn")
                else:
                    expected_paths.extend(
                        [
                            f"/Prisma?m=setCube&n={filename}&f=null",
                            "/Prisma?m=setPrismaVue&a=0&t=null",
                        ]
                    )
                    assert shown == [("info", lang.getstr("3dlut.install.success"))]
                assert [path for _, path, _ in requests] == expected_paths
                assert len(connections) == {"idle": 2, "response": 5}.get(close, 1)
                assert f'filename="{filename}"'.encode() in requests[2][2]
                assert lut_path.read_bytes() in requests[2][2]
            finally:
                for thread in threads:
                    _join(thread)
                client.disconnect_client()

    def test_install_error_shows_critical_message(self, qapp, worker, monkeypatch):
        monkeypatch.setattr(pgs, "connect_patterngenerator", lambda *a, **k: True)
        monkeypatch.setattr(
            worker, "install_3dlut", lambda path, filename: Error("nope")
        )
        shown = []
        monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: shown.append(a[2]))
        controller = pgs.Lut3DAPIInstallController(
            worker, "/tmp/lut.3dlut", False, None
        )
        results = []
        controller.finished.connect(lambda: results.append(True))

        controller.run()

        assert _spin_until(qapp, lambda: results)
        assert shown == ["nope"]

    def test_deleting_controller_unblocks_surviving_window(
        self, qapp, worker, monkeypatch
    ):
        parent = QWidget()
        parent.show()
        started = threading.Event()
        release = threading.Event()
        threads = _record_threads(monkeypatch, pgs, "Thread")
        results = []

        def install(*args):
            started.set()
            release.wait(3)
            return Info("done")

        monkeypatch.setattr(pgs, "connect_patterngenerator", lambda *a, **k: True)
        monkeypatch.setattr(worker, "install_3dlut", install)
        monkeypatch.setattr(
            pgs.message_box, "information", lambda *a: results.append(a)
        )
        controller = pgs.Lut3DAPIInstallController(worker, "lut.3dl", False, parent)
        controller.finished.connect(lambda: results.append(True))
        try:
            controller.run()
            assert started.wait(3)
            assert controller._progress.isVisible()

            controller.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            assert not any(
                dialog.isVisible()
                for dialog in parent.findChildren(pgs.QProgressDialog)
            )
            assert parent.isVisible()

            release.set()
            _join(threads[0])
            QCoreApplication.processEvents()
            assert results == []
        finally:
            release.set()
            for thread in threads:
                _join(thread)
            parent.close()
            parent.deleteLater()

    def test_dismissing_progress_preserves_result(self, qapp, worker, monkeypatch):
        started = threading.Event()
        release = threading.Event()
        results = []
        threads = _record_threads(monkeypatch, pgs, "Thread")

        def install(*args):
            started.set()
            release.wait(3)
            return Info("done")

        monkeypatch.setattr(pgs, "connect_patterngenerator", lambda *a, **k: True)
        monkeypatch.setattr(worker, "install_3dlut", install)
        monkeypatch.setattr(
            pgs.message_box, "information", lambda *a: results.append(a[2])
        )
        controller = pgs.Lut3DAPIInstallController(worker, "lut.3dl", False)
        controller.finished.connect(lambda: results.append("finished"))
        try:
            controller.run()
            assert started.wait(3)
            progress = controller._progress
            assert progress.isVisible()
            QTest.keyClick(progress, Qt.Key_Escape)
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            assert results == []

            release.set()
            _join(threads[0])
            assert _spin_until(qapp, lambda: results, timeout_s=1)
            assert results == ["done", "finished"]
        finally:
            release.set()
            for thread in threads:
                _join(thread)
            controller.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_worker_exit_completes_with_error(self, qapp, worker, monkeypatch):
        def install(*args):
            raise SystemExit("worker exited")

        monkeypatch.setattr(pgs, "connect_patterngenerator", lambda *a, **k: True)
        monkeypatch.setattr(worker, "install_3dlut", install)
        shown = []
        monkeypatch.setattr(pgs.message_box, "critical", lambda *a: shown.append(a[2]))
        controller = pgs.Lut3DAPIInstallController(worker, "lut.3dl", False)
        finished = []
        controller.finished.connect(lambda: finished.append(True))
        try:
            controller.run()
            assert _spin_until(qapp, lambda: finished, timeout_s=1)
            assert finished == [True]
            assert shown == ["worker exited"]
            assert controller._progress is None
        finally:
            if controller._progress is not None:
                controller._progress.close()
            controller.deleteLater()

    def test_deleting_parent_during_install_does_not_abort(self):
        # Exercise the native destructor in a subprocess: Qt aborts the
        # process if the active thread is owned by the deleted parent.
        probe = """
import threading
from types import SimpleNamespace

from qtpy.QtCore import QCoreApplication, QEvent
from qtpy.QtWidgets import QApplication, QWidget

from displaycal.utils.debughelpers import Info
from displaycal.ui import patterngenerator_setup as pgs

app = QApplication([])
parent = QWidget()
started = threading.Event()
release = threading.Event()
ended = threading.Event()
dialogs = []
completed = []
threads = []

class RecordingThread(threading.Thread):
    def start(self):
        threads.append(self)
        super().start()

def install(*args):
    started.set()
    assert release.wait(5)
    ended.set()
    return Info("done")

pgs.connect_patterngenerator = lambda *args, **kwargs: True
pgs.message_box.information = lambda *args: dialogs.append(args)
pgs.Thread = RecordingThread
controller = pgs.Lut3DAPIInstallController(
    SimpleNamespace(install_3dlut=install), "/tmp/lut.3dlut", False, parent
)
controller.finished.connect(lambda: completed.append(True))
controller.run()
assert started.wait(5)
try:
    parent.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not ended.is_set()
finally:
    release.set()
assert ended.wait(5)
if threads:
    threads[0].join(5)
    assert not threads[0].is_alive()
QCoreApplication.processEvents()
assert not dialogs
assert not completed
"""
        result = subprocess.run(
            [sys.executable, "-c", probe], capture_output=True, text=True, timeout=15
        )
        assert result.returncode == 0, result.stderr
