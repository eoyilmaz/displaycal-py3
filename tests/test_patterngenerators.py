import errno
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


def test_failed_second_bind_keeps_starting_receiver_enabled(monkeypatch):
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
    # The receiver thread has started but has not yet registered its socket.
    assert not client._cast_sockets
    client.listen()

    assert client.listening
    receiver.start.assert_called_once_with()
    first_socket.close.assert_not_called()
    second_socket.close.assert_called_once_with()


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
