import errno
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
