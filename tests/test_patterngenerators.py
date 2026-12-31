import errno
import http.client
import socket
import subprocess
import sys
import threading
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from time import sleep
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from displaycal.pattern_generators import patterngenerators


def test_prisma_subprocess_exit_sends_reset_to_silent_peer():
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        script = f"""
from displaycal.pattern_generators.patterngenerators import PrismaPatternGeneratorClient

client = PrismaPatternGeneratorClient("127.0.0.1", port={port})
client.conn = client.open_connection("127.0.0.1")
"""
        subprocess.run([sys.executable, "-c", script], check=True, timeout=5)
        listener.settimeout(2)
        peer, _ = listener.accept()
        with peer:
            peer.settimeout(2)
            with peer.makefile("rb") as stream:
                assert stream.readline() == b"GET /window?m=off&sz=10 HTTP/1.1\r\n"


@pytest.mark.skipif(sys.implementation.name != "cpython", reason="CPython thread lock")
def test_prisma_cyclic_collection_sends_reset_while_thread_registry_is_locked():
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(3)
        script = f"""
import gc, sys, threading, weakref
from displaycal.pattern_generators.patterngenerators import PrismaPatternGeneratorClient

gc.disable()
client = PrismaPatternGeneratorClient("127.0.0.1", port={listener.getsockname()[1]})
client.connect()
client.cycle = client
ref = weakref.ref(client)
del client

# threading.enumerate() holds this lock while allocating its result list.
with threading._active_limbo_lock:
    assert not sys.is_finalizing()
    gc.collect()
assert ref() is None
"""
        with subprocess.Popen([sys.executable, "-c", script]) as process:
            try:
                peer, _ = listener.accept()
                with peer:
                    peer.settimeout(2)
                    with peer.makefile("rb") as stream:
                        assert (
                            stream.readline() == b"GET /window?m=off&sz=10 HTTP/1.1\r\n"
                        )
                        while stream.readline() not in (b"\r\n", b""):
                            pass
                    with suppress(OSError):
                        peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
                assert process.wait(timeout=3) == 0
            finally:
                if process.poll() is None:
                    process.kill()


def test_prisma_disconnect_limits_trickling_response(monkeypatch):
    monkeypatch.setattr(patterngenerators, "PRISMA_RESET_TIMEOUT", 0.25)
    client = patterngenerators.PrismaPatternGeneratorClient("127.0.0.1")
    connection = client.conn = http.client.HTTPConnection(client.host)
    request = []
    reset_seen = Event()
    stop = Event()
    local, peer = socket.socketpair()
    with local, peer:
        connection.sock = local

        def respond():
            peer.settimeout(2)
            try:
                with peer.makefile("rb") as stream:
                    request.append(stream.readline())
                    while stream.readline() not in (b"\r\n", b""):
                        pass
                reset_seen.set()
                # HTTPConnection hands a closing response's socket to the
                # response object. The reset deadline must still interrupt it.
                peer.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 1000\r\n\r\n")
                while not stop.wait(0.02):
                    peer.sendall(b"x")
            except OSError:
                pass

        server = Thread(target=respond)
        disconnect = Thread(target=client.disconnect_client)
        server.start()
        disconnect.start()
        try:
            assert reset_seen.wait(2)
            disconnect.join(1)
            assert not disconnect.is_alive()
            assert connection.sock is None
            assert not hasattr(client, "conn")
        finally:
            stop.set()
            with suppress(OSError):
                peer.shutdown(socket.SHUT_RDWR)
            server.join(3)
            disconnect.join(3)
            assert not server.is_alive()
            assert not disconnect.is_alive()

    assert request == [b"GET /window?m=off&sz=10 HTTP/1.1\r\n"]


@pytest.mark.parametrize("slow", [False, True], ids=["prompt", "slow"])
def test_prisma_stream_and_reset_reconnect_after_http10_response(slow):
    requests = []
    patch_started = Event()

    class Peer(BaseHTTPRequestHandler):
        def do_GET(self):
            method = self.path.split("?m=", 1)[1].split("&", 1)[0]
            requests.append(method)
            if method == "color":
                patch_started.set()
            if slow and method != "off":
                sleep(0.6)
            body = f'{{"{method}":"Ok"}}'.encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Peer) as peer:
        server = Thread(target=peer.serve_forever, args=(0.01,))
        server.start()
        try:
            client = patterngenerators.PrismaPatternGeneratorClient(
                "127.0.0.1", peer.server_port
            )
            client.connect()
            old = client.conn
            rgb = (0.0, 0.0, 0.0)
            if slow:
                stream = Thread(
                    target=client.send_on_connection,
                    args=(old, rgb, rgb),
                    kwargs={"w": 0.2, "h": 0.2},
                )
                stream.start()
                try:
                    assert patch_started.wait(2)
                    client.disconnect_client()
                finally:
                    stream.join(4)
                    assert not stream.is_alive()
                assert requests == ["color", "win1", "off"]
            else:
                client.send_on_connection(old, rgb, rgb, w=0.2, h=0.2)
                assert client.conn is old and old.sock is None
                client.send_on_connection(old, rgb, rgb, w=0.2, h=0.2)
                client.disconnect_client()
                client.send_on_connection(old, rgb, rgb)
                assert requests == ["color", "win1", "color", "off"]
            assert not hasattr(client, "conn")
        finally:
            peer.shutdown()
            server.join(3)
            assert not server.is_alive()


@pytest.mark.parametrize(
    ("body", "valid"), [(b"null", False), (b"[]", False), (b'{"color":"Ok"}', True)]
)
def test_prisma_stream_retires_response_with_invalid_json_shape(body, valid, capsys):
    client = patterngenerators.PrismaPatternGeneratorClient("127.0.0.1")
    connection = client.conn = http.client.HTTPConnection(client.host)
    local, peer = socket.socketpair()
    with local, peer:
        connection.sock = local
        peer.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Length: "
            + str(len(body)).encode()
            + b"\r\n\r\n"
            + body
        )
        rgb = (0.0, 0.0, 0.0)
        client.send_on_connection(connection, rgb, rgb, w=0.1, h=0.1)
        assert hasattr(client, "conn") is valid
        assert (connection.sock is local) is valid
        assert (client.stream_error is None) is valid
        assert ("Sending patch failed" in capsys.readouterr().out) is not valid
        if valid:
            del client.conn


def test_disconnect_skips_reset_without_a_prisma_connection(monkeypatch):
    prisma = patterngenerators.PrismaPatternGeneratorClient("127.0.0.1")
    reset = Mock()
    monkeypatch.setattr(prisma, "_shutdown", reset)
    prisma.disconnect_client()
    reset.assert_not_called()

    generic = patterngenerators.GenHTTPPatternGeneratorClient("127.0.0.1", 80, 8)
    connection = generic.conn = http.client.HTTPConnection(generic.host)
    local, peer = socket.socketpair()
    with local, peer:
        connection.sock = local
        peer.settimeout(1)
        generic.disconnect_client()
        assert peer.recv(1024) == b""
        assert not hasattr(generic, "conn")


def test_prisma_reports_failed_discovery_bind(monkeypatch, capsys):
    listener = Mock()
    listener.bind.side_effect = OSError(errno.EADDRINUSE, "Address already in use")
    thread = Mock()
    monkeypatch.setattr(patterngenerators, "socket", Mock(return_value=listener))
    monkeypatch.setattr(patterngenerators, "threading", SimpleNamespace(Thread=thread))
    client = patterngenerators.PrismaPatternGeneratorClient("previous.local")

    client.listen()

    listener.close.assert_called_once_with()
    thread.assert_not_called()
    assert not client.listening
    assert "Address already in use" in capsys.readouterr().out


def test_prisma_starts_discovery_after_successful_bind(monkeypatch):
    listener = Mock()
    receiver = Mock()
    thread = Mock(return_value=receiver)
    monkeypatch.setattr(patterngenerators, "socket", Mock(return_value=listener))
    monkeypatch.setattr(patterngenerators, "threading", SimpleNamespace(Thread=thread))
    client = patterngenerators.PrismaPatternGeneratorClient("previous.local")

    client.listen()

    listener.bind.assert_called_once_with(("", client.broadcast_response_port))
    listener.close.assert_not_called()
    receiver.start.assert_called_once_with()
    assert client.listening


def test_failed_second_bind_keeps_existing_receiver_enabled(monkeypatch):
    first_socket = Mock()
    second_socket = Mock()
    second_socket.bind.side_effect = OSError(errno.EADDRINUSE, "Address already in use")
    receiver = Mock()
    thread = Mock(return_value=receiver)
    monkeypatch.setattr(
        patterngenerators, "socket", Mock(side_effect=[first_socket, second_socket])
    )
    monkeypatch.setattr(patterngenerators, "threading", SimpleNamespace(Thread=thread))
    client = patterngenerators.PrismaPatternGeneratorClient("previous.local")

    client.listen()
    assert client.listening
    # A failed bind for a second port must not disable the first receiver.
    client.broadcast_response_port += 1
    client.listen()

    assert client.listening
    receiver.start.assert_called_once_with()
    first_socket.close.assert_not_called()
    second_socket.close.assert_called_once_with()


def test_prisma_listen_while_receiver_is_closing():
    client = patterngenerators.PrismaPatternGeneratorClient("127.0.0.1")
    client.broadcast_response_port = 0
    registered = threading.Event()
    exiting = threading.Event()
    release = threading.Event()

    class ReceiverSockets(dict):
        def __setitem__(self, key, value):
            super().__setitem__(key, value)
            registered.set()

        def pop(self, key):
            exiting.set()
            assert release.wait(5)
            return super().pop(key)

    client._cast_sockets = ReceiverSockets()
    client.listen()
    original = client._threads[0]
    original_socket = next(iter(client._cast_sockets.values()))
    entered = threading.Event()
    restarted = threading.Event()

    def restart():
        entered.set()
        client.listen()
        restarted.set()

    caller = threading.Thread(target=restart)
    try:
        assert registered.wait(5)
        client.listening = False
        assert exiting.wait(5)
        caller.start()
        assert entered.wait(5)
        # Let the old implementation return with the stale registration.
        # A synchronized restart cannot return until cleanup is released.
        restarted.wait(0.25)
        release.set()
        caller.join(5)
        assert not caller.is_alive()
        original.join(5)
        assert not original.is_alive()
        assert original_socket.fileno() == -1
        assert sum(thread.is_alive() for thread in client._threads) == 1
        assert len(client._cast_sockets) == 1
        active_socket = next(iter(client._cast_sockets.values()))
        received = threading.Event()
        client.bind("on_client_added", lambda event: received.set())
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as advertiser:
            message = client.prod_oem + b"Prisma".ljust(24, b"\0")
            advertiser.sendto(message, ("127.0.0.1", active_socket.getsockname()[1]))
        assert received.wait(5)
    finally:
        release.set()
        if caller.ident is not None:
            caller.join(5)
        client.listening = False
        for thread in client._threads:
            thread.join(5)
    assert not client._cast_sockets


def test_prisma_can_reopen_while_fatal_receive_error_is_reported(monkeypatch):
    failed = Mock(wraps=socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
    replacement = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    failed.recvfrom.side_effect = OSError(errno.ENETDOWN, "Network is down")
    monkeypatch.setattr(
        patterngenerators, "socket", Mock(side_effect=[failed, replacement])
    )
    reporting = threading.Event()
    release = threading.Event()

    def report(*message):
        if any(isinstance(value, OSError) for value in message):
            reporting.set()
            assert release.wait(5)

    monkeypatch.setattr(patterngenerators, "print", report, raising=False)
    client = patterngenerators.PrismaPatternGeneratorClient("127.0.0.1")
    client.broadcast_response_port = 0
    client.listen()
    original = client._threads[0]

    try:
        assert reporting.wait(5)
        client.listening = False
        client.listen()
        release.set()
        original.join(5)
        assert not original.is_alive()
        assert client.listening
        assert list(client._cast_sockets.values()) == [replacement]
        assert sum(thread.is_alive() for thread in client._threads) == 1
    finally:
        release.set()
        client.listening = False
        for thread in client._threads:
            thread.join(5)
        replacement.close()
    assert not client._cast_sockets


def test_prisma_stop_during_bind_does_not_start_receiver(monkeypatch):
    client = patterngenerators.PrismaPatternGeneratorClient("previous.local")

    def stop_during_bind(_):
        client.listening = False

    listener = Mock()
    listener.bind.side_effect = stop_during_bind
    thread = Mock()
    monkeypatch.setattr(patterngenerators, "socket", Mock(return_value=listener))
    monkeypatch.setattr(patterngenerators, "threading", SimpleNamespace(Thread=thread))

    client.listen()

    assert not client.listening
    listener.close.assert_called_once_with()
    thread.assert_not_called()


def test_prisma_cleans_up_failed_receiver_start(monkeypatch, capsys):
    client = patterngenerators.PrismaPatternGeneratorClient("previous.local")
    listener = Mock()
    receiver = Mock()
    receiver.start.side_effect = OSError(errno.EAGAIN, "Cannot start receiver")
    thread = Mock(return_value=receiver)
    monkeypatch.setattr(patterngenerators, "socket", Mock(return_value=listener))
    monkeypatch.setattr(patterngenerators, "threading", SimpleNamespace(Thread=thread))

    client.listen()

    assert not client.listening
    assert not client._threads
    listener.close.assert_called_once_with()
    assert "Cannot start receiver" in capsys.readouterr().out


def test_prisma_start_does_not_wait_for_unrelated_discovery_callback(monkeypatch):
    client = patterngenerators.PrismaPatternGeneratorClient("previous.local")
    bind_entered = Event()
    finish_bind = Event()
    listener = Mock()

    def bind(_):
        bind_entered.set()
        finish_bind.wait(3)

    listener.bind.side_effect = bind
    receiver = Mock()
    monkeypatch.setattr(patterngenerators, "socket", Mock(return_value=listener))
    monkeypatch.setattr(
        patterngenerators, "threading", SimpleNamespace(Thread=receiver)
    )
    startup = Thread(target=client.listen)

    try:
        with patterngenerators._lock:
            startup.start()
            entered = bind_entered.wait(1)
            client.listening = False
    finally:
        finish_bind.set()
        startup.join(3)

    assert entered
    assert not startup.is_alive()
    assert not client.listening
    receiver.assert_not_called()
    listener.close.assert_called_once_with()


def test_prisma_stop_cancels_start_waiting_for_same_client(monkeypatch):
    client = patterngenerators.PrismaPatternGeneratorClient("previous.local")
    startup_lock = client._listen_lock
    waiting = Event()

    @contextmanager
    def observed_lock():
        waiting.set()
        with startup_lock:
            yield

    monkeypatch.setattr(client, "_listen_lock", observed_lock())
    open_socket = Mock()
    monkeypatch.setattr(patterngenerators, "socket", open_socket)
    startup = Thread(target=client.listen)

    try:
        with startup_lock:
            startup.start()
            assert waiting.wait(1)
            client.listening = False
    finally:
        startup.join(3)

    assert not startup.is_alive()
    assert not client.listening
    open_socket.assert_not_called()
