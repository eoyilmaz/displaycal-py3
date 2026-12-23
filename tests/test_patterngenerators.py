import errno
import socket
import threading
from contextlib import contextmanager
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock

from DisplayCAL import patterngenerators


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
