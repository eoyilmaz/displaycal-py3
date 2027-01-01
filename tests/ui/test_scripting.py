"""Tests for the Qt scripting host's handling of clients that disconnect early."""

import os
from unittest import mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

pytest.importorskip("qtpy")

from displaycal.ui import scripting  # noqa: E402
from displaycal.ui.scripting import ScriptingHostMixin, responseformats  # noqa: E402


class _Host(ScriptingHostMixin):
    def __init__(self, conn, fail=False):
        self.conn = conn
        self.fail = fail

    def get_app_state(self, file_format):
        # The client's message handler thread drops the connection here.
        responseformats.pop(self.conn, None)
        return "idle"

    def process_data(self, data):
        if self.fail:
            raise RuntimeError("boom")
        return "invalid"


@pytest.fixture
def conn():
    """Provide a mock client connection registered with the scripting host."""
    conn = mock.MagicMock()
    responseformats[conn] = "json"
    yield conn
    responseformats.pop(conn, None)


def test_send_response_ignores_client_that_disconnects_while_responding(conn):
    """A client disconnecting during send_response must not raise KeyError."""

    def disconnect(*args):
        responseformats.pop(conn, None)
        conn.sendall.side_effect = ConnectionResetError()
        return "invalid"

    with mock.patch.object(scripting.lang, "getstr", side_effect=disconnect):
        ScriptingHostMixin.send_response(None, "invalid", ["GET"], conn, "now")


@pytest.mark.parametrize("fail", [False, True])
def test_finish_processing_ignores_client_that_disconnects_mid_command(conn, fail):
    """A client disconnecting during finish_processing must not raise KeyError."""
    _Host(conn, fail).finish_processing(["GET", "/", "HTTP/1.1"], conn, "now")

    conn.sendall.assert_not_called()


def test_finish_processing_still_answers_connected_client():
    """A connected client still gets the response to its command."""
    conn = mock.MagicMock()
    responseformats[conn] = "plain"
    host = _Host(conn)
    host.get_app_state = lambda file_format: "idle"
    try:
        host.finish_processing(["GET", "/", "HTTP/1.1"], conn, "now")
    finally:
        responseformats.pop(conn, None)

    conn.sendall.assert_called_once_with(b"invalid\x04")


def test_finish_processing_uses_format_active_when_command_was_received():
    """A setresponseformat after a UI command doesn't change that command's reply."""
    conn = mock.MagicMock()
    # The connection switched to "json" after the command was queued as "plain"
    responseformats[conn] = "json"
    host = _Host(conn)
    host.get_app_state = lambda file_format: "idle"
    try:
        host.finish_processing(["GET", "/", "HTTP/1.1"], conn, "now", "plain")
    finally:
        responseformats.pop(conn, None)

    conn.sendall.assert_called_once_with(b"invalid\x04")


def test_message_handler_forgets_format_before_closing_connection():
    """The format is dropped before close so in-flight replies skip the socket."""
    conn = mock.MagicMock()
    conn.recv.return_value = b""
    host = _Host(conn)
    host.listening = True

    def close():
        assert conn not in responseformats

    conn.close.side_effect = close

    host.message_handler(conn, ("127.0.0.1", 1234))

    conn.close.assert_called_once()


def test_restore_defaults_resets_every_given_prefix(conn):
    """restore-defaults resets the options of every prefix, not just the first."""
    responseformats[conn] = "plain"
    host = _Host(conn)
    host.get_app_state = lambda file_format: "idle"
    defaults = {"gamap_a": 1, "measure_b": 2, "other_c": 3}

    with (
        mock.patch.object(scripting, "DEFAULTS", defaults),
        mock.patch.object(scripting, "setcfg") as setcfg,
    ):
        host.finish_processing(["restore-defaults", "gamap_", "measure_"], conn, "now")

    assert sorted(call.args for call in setcfg.call_args_list) == [
        ("gamap_a", None),
        ("measure_b", None),
    ]
    conn.sendall.assert_called_once_with(b"ok\x04")


def test_encode_json_is_compact_and_keeps_unicode():
    """The JSON responses are compact, unless the pretty format is chosen."""
    obj = {"a": "ü", "b": [1, 2]}
    assert scripting.encode_json(obj) == '{"a":"ü","b":[1,2]}'
    assert scripting.encode_json(obj, pretty=True) == (
        '{\n  "a": "ü",\n  "b": [\n    1,\n    2\n  ]\n}'
    )
