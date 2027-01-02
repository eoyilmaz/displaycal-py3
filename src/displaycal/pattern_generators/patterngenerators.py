"""Pattern generator clients and servers for HTTP and TCP devices.

It supports sending RGB patterns, managing connections, and handling events for
various pattern generator devices.
"""

from __future__ import annotations

import contextlib
import errno
import http.client
import json
import select
import struct
import sys
import threading
import urllib.parse
from collections.abc import Callable, Iterator
from functools import partial
from socket import (
    AF_INET,
    SHUT_RDWR,
    SO_BROADCAST,
    SO_REUSEADDR,
    SOCK_DGRAM,
    SOCK_STREAM,
    SOL_SOCKET,
    getdefaulttimeout,
    gethostbyname,
    gethostname,
    socket,
)
from socketserver import TCPServer, ThreadingMixIn
from threading import Lock, RLock
from time import monotonic, sleep
from typing import TYPE_CHECKING, Any, TextIO

from displaycal import localization as lang
from displaycal.pattern_generators import webwin
from displaycal.utils.http_util import encode_multipart_formdata
from displaycal.utils.network import get_network_addr

if TYPE_CHECKING:
    from http.client import HTTPResponse
    from urllib.request import Request


_lock = threading.RLock()
_ANY_CONNECTION = object()


PRISMA_DEFAULT_PORT = 80
# A patch can issue two requests, each with a new connection on HTTP/1.0.
PRISMA_PATCH_TIMEOUT = 2.0
PRISMA_RESET_TIMEOUT = 1.0
# Leave time for the request to close its socket and release the lock.
HTTP_DISCONNECT_WAIT_TIMEOUT = PRISMA_PATCH_TIMEOUT + 0.25
RESOLVE_LS_DEFAULT_BITS = 8
RESOLVE_DEFAULT_PORT = 20002
RESOLVE_DEFAULT_BITS = 10


def _eintr_retry(func: Callable, *args) -> Any:  # noqa: ANN401
    """Restart a system call interrupted by EINTR.

    Args:
        func (Callable): The function to call.
        *args: Arguments to pass to the function.

    Returns:
        Any: The result of the function call.
    """
    while True:
        try:
            return func(*args)
        except OSError as e:
            if e.args[0] != errno.EINTR:
                raise


def _shutdown(sock: socket, addr: str) -> None:
    """Shutdown and close a socket.

    Args:
        sock (socket): The socket to shut down and close.
        addr (str): The address associated with the socket, for logging.
    """
    try:
        # Will fail if the socket isn't connected, i.e. if there
        # was an error during the call to connect()
        sock.shutdown(SHUT_RDWR)
    except OSError as exception:
        if exception.errno != errno.ENOTCONN:
            print(f"PatternGenerator: SHUT_RDWR for {addr[:2]}:{exception} failed:")
    sock.close()


@contextlib.contextmanager
def _http_deadline(
    connection: http.client.HTTPConnection, deadline: float, *, watchdog: bool = True
) -> Iterator[None]:
    """Bound one request on a connection to a previously resolved address."""
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Prisma HTTP deadline expired")
    if connection.sock is None:
        # A normal HTTP/1.0 response can leave the connection ready to reconnect.
        timeout, connection.timeout = connection.timeout, remaining
        try:
            connection.connect()
        finally:
            connection.timeout = timeout
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("Prisma HTTP deadline expired")
        if timeout is not None and not isinstance(timeout, (int, float)):
            timeout = getdefaulttimeout()
    else:
        timeout = connection.sock.gettimeout()
    sock = connection.sock
    sock.settimeout(remaining)

    def interrupt() -> None:
        # Keep the original socket even if HTTPConnection has handed it to
        # an HTTP/1.0 response. Only the request owner accesses HTTP state.
        with contextlib.suppress(OSError):
            sock.shutdown(SHUT_RDWR)

    try:
        if not watchdog:
            yield
            return
        # Socket timeouts bound inactivity, so a trickling response also
        # needs a deadline that interrupts the socket independently.
        timer = threading.Timer(deadline - monotonic(), interrupt)
        timer.daemon = True
        timer.start()
        try:
            yield
        finally:
            timer.cancel()
            timer.join()
        if monotonic() >= deadline:
            raise TimeoutError("Prisma HTTP deadline expired")
    finally:
        if connection.sock is sock:
            sock.settimeout(timeout)


class GenHTTPPatternGeneratorClient:
    """Generic pattern generator client using HTTP REST interface.

    Args:
        host (str): The hostname or IP address of the pattern generator server.
        port (int): The port number to connect to.
        bits (int): Number of bits per channel.
        use_video_levels (bool, optional): Use video levels for RGB values.
            Defaults to False.
        logfile (None | TextIO, optional): A file-like object to log messages.
            Defaults to None.
    """

    def __init__(
        self,
        host: str,
        port: int,
        bits: int,
        use_video_levels: bool = False,
        logfile: None | TextIO = None,
    ) -> None:
        self.host = host
        self.port = port
        self.bits = bits
        self.use_video_levels = use_video_levels
        self.logfile = logfile
        self._connection_lock = RLock()

    def wait(self) -> None:
        """Wait for the pattern generator server to be available."""
        self.connect()

    def __del__(self) -> None:
        """Clean up the connection and socket."""
        self.disconnect_client()

    def _request(
        self,
        method: str,
        url: str,
        params: None | bytes | str = None,
        headers: None | dict = None,
        validate: None | str | dict = None,
        *,
        connection: http.client.HTTPConnection | None = None,
    ) -> str | dict:
        """Make an HTTP request to the pattern generator server.

        Args:
            method (str): The HTTP method to use (e.g., 'GET', 'POST').
            url (str): The URL to request.
            params (None | bytes | str, optional): The request body for POST
                requests. Defaults to None.
            headers (None | dict, optional): Additional headers to include in
                the request. Defaults to None.
            validate (None | str | dict, optional): Expected response format or
                value. Defaults to None.
            connection: Stream-bound connection, when supplied.

        Returns:
            str | dict: The response from the server, validated against the
                expected format or value.
        """
        if connection is None:
            connection = self.conn
        connection.request(method, url, params, headers or {})
        resp = connection.getresponse()
        if resp.status == http.client.OK:
            return self._validate(resp, url, validate)
        raise http.client.HTTPException(f"{resp.status} {resp.reason}")

    def _shutdown(self, connection: http.client.HTTPConnection) -> None:
        """Shutdown the pattern generator device connection."""
        # Override this method in subclass!

    def _validate(self, resp: HTTPResponse, url: str, validate: str | dict) -> None:
        """Validate the response from the server.

        Args:
            resp (HTTPResponse): The HTTP response object.
            url (str): The URL that was requested.
            validate (str | dict): The expected response format or value.
        """
        # Override this method in subclass!

    def open_connection(self, ip: str) -> http.client.HTTPConnection:
        """Open a connection to a resolved address without changing the client."""
        connection = http.client.HTTPConnection(ip, self.port)
        try:
            connection.connect()
        except (OSError, http.client.HTTPException):
            connection.close()
            raise
        return connection

    def connect(self) -> None:
        """Connect to the pattern generator server."""
        with self._connection_lock:
            self.ip = gethostbyname(self.host)
            if hasattr(self, "conn"):
                self.conn.close()
                del self.conn
            self.conn = self.open_connection(self.ip)

    def disconnect_client(
        self,
        *,
        cancelled: Callable[[], bool] | None = None,
        expected_connection: object = _ANY_CONNECTION,
    ) -> None:
        """Disconnect unless cancelled, rejecting a change of expected peer."""
        self._disconnect(
            self._shutdown,
            cancelled=cancelled,
            expected_connection=expected_connection,
        )

    def _disconnect(
        self,
        shutdown: Callable[[http.client.HTTPConnection], None],
        *,
        cancelled: Callable[[], bool] | None = None,
        expected_connection: object = _ANY_CONNECTION,
    ) -> None:
        # A streaming request already using this HTTP connection must finish
        # before the connection can be retired.
        if not self._connection_lock.acquire(timeout=HTTP_DISCONNECT_WAIT_TIMEOUT):
            raise TimeoutError("Timed out waiting for the pattern generator connection")
        try:
            if cancelled is not None and cancelled():
                return
            connection = getattr(self, "conn", None)
            if (
                expected_connection is not _ANY_CONNECTION
                and connection is not expected_connection
            ):
                raise OSError(
                    "Pattern generator connection changed during the host check"
                )
            self.listening = False
            if connection is not None:
                del self.conn
                try:
                    shutdown(connection)
                finally:
                    connection.close()
        finally:
            self._connection_lock.release()

    def send(
        self,
        rgb: tuple[float, float, float] = (0, 0, 0),
        bgrgb: tuple[float, float, float] = (0, 0, 0),
        bits: None | int = None,
        use_video_levels: None | bool = None,
        x: float = 0,
        y: float = 0,
        w: float = 1,
        h: float = 1,
    ) -> None:
        """Send an RGB color to the pattern generator.

        Args:
            rgb (tuple[float, float, float], optional): RGB color values in the
                range 0..1. Defaults to (0, 0, 0).
            bgrgb (tuple[float, float, float], optional): Background RGB color
                values in the range 0..1. Defaults to (0, 0, 0).
            bits (None | int, optional): Number of bits per channel. Defaults
                to None.
            use_video_levels (None | bool, optional): Use video levels for RGB
                values. Defaults to None.
            x (float, optional): X position of the rectangle. Defaults to 0.
            y (float, optional): Y position of the rectangle. Defaults to 0.
            w (float, optional): Width of the rectangle. Defaults to 1.
            h (float, optional): Height of the rectangle. Defaults to 1.
        """
        rgb, bgrgb, bits = self._get_rgb(rgb, bgrgb, bits, use_video_levels)
        # Override this method in subclass!
        # raise NotImplementedError


class GenTCPSockPatternGeneratorServer:
    """Generic pattern generator server using TCP sockets.

    Args:
        port (int): The port number to listen on.
        bits (int): Number of bits per channel.
        use_video_levels (bool, optional): Use video levels for RGB values.
            Defaults to False.
        logfile (None | TextIO, optional): A file-like object to log messages.
            Defaults to None.
    """

    def __init__(
        self,
        port: int,
        bits: int,
        use_video_levels: bool = False,
        logfile: None | TextIO = None,
    ) -> None:
        self.port = port
        self.bits = bits
        self.use_video_levels = use_video_levels
        self.socket = socket(AF_INET, SOCK_STREAM)
        self.socket.setsockopt(SOL_SOCKET, SO_REUSEADDR, 1)
        self.socket.settimeout(1)
        self.socket.bind(("", port))
        self.socket.listen(1)
        self.listening = False
        self.logfile = logfile

    def wait(self) -> None:
        """Wait for a client to connect."""
        self.listening = True
        if self.logfile:
            try:
                host = get_network_addr()
            except OSError:
                host = gethostname()
            self.logfile.write(
                "{} {}:{}\n".format(lang.getstr("connection.waiting"), host, self.port)
            )
        while self.listening:
            try:
                self.conn, addr = self.socket.accept()
            except TimeoutError:
                continue
            self.conn.settimeout(1)
            break
        if self.listening:
            print(lang.getstr("connection.established"))

    def __del__(self) -> None:
        """Clean up the connection and socket."""
        self.disconnect_client()
        self.socket.close()

    def _get_rgb(
        self,
        rgb: tuple[float, float, float],
        bgrgb: tuple[float, float, float],
        bits: None | int = None,
        use_video_levels: None | bool = None,
    ) -> tuple[int, int, int]:
        """The RGB range should be 0..1.

        Args:
            rgb (tuple[float, float, float]): RGB color values in the range
                0..1.
            bgrgb (tuple[float, float, float]): Background RGB color values in
                the range 0..1.
            bits (int, optional): Number of bits per channel. Defaults to None.
            use_video_levels (bool, optional): Use video levels for RGB values.
                Defaults to None.

        Returns:
            tuple[int, int, int]: A tuple containing the RGB and BGRGB values
                encoded for the TCP socket interface, and the number of bits
                per channel.
        """
        if not bits:
            bits = self.bits
        if use_video_levels is None:
            use_video_levels = self.use_video_levels
        bitv = 2**bits - 1
        if use_video_levels:
            minv = 16.0 / 255.0
            maxv = 235.0 / 255.0 - minv
            if bits > 8:
                # For video encoding the extra bits of precision are created by
                # bit shifting rather than scaling, so we need to scale the fp
                # value to account for this.
                minv = (minv * 255.0 * (1 << (bits - 8))) / bitv
                maxv = (maxv * 255.0 * (1 << (bits - 8))) / bitv
        else:
            minv = 0.0
            maxv = 1.0
        rgb = [round(minv * bitv + v * bitv * maxv) for v in rgb]
        bgrgb = [round(minv * bitv + v * bitv * maxv) for v in bgrgb]
        return rgb, bgrgb, bits

    def disconnect_client(self) -> None:
        """Disconnect the current client and clean up resources."""
        self.listening = False
        if hasattr(self, "conn"):
            try:
                self.conn.shutdown(SHUT_RDWR)
            except OSError as exception:
                if exception.errno != errno.ENOTCONN:
                    print(
                        "Warning - could not shutdown pattern generator connection:",
                        exception,
                    )
            self.conn.close()
            del self.conn

    def send(
        self,
        rgb: tuple[float, float, float] = (0, 0, 0),
        bgrgb: tuple[float, float, float] = (0, 0, 0),
        use_video_levels: None | bool = None,
        x: float = 0,
        y: float = 0,
        w: float = 1,
        h: float = 1,
    ) -> None:
        """Send an RGB color to the pattern generator.

        Args:
            rgb (tuple, optional): RGB color values in the range 0..1. Defaults
                to (0, 0, 0).
            bgrgb (tuple, optional): Background RGB color values in the range
                0..1. Defaults to (0, 0, 0).
            use_video_levels (None | bool, optional): Use video levels for RGB
                values. Defaults to None.
            x (float, optional): X position of the rectangle. Defaults to 0.
            y (float, optional): Y position of the rectangle. Defaults to 0.
            w (float, optional): Width of the rectangle. Defaults to 1.
            h (float, optional): Height of the rectangle. Defaults to 1.
        """
        for server, bits in (
            (ResolveLSPatternGeneratorServer, 8),
            (ResolveCMPatternGeneratorServer, 10),
        ):
            server.__dict__["send"](
                self, rgb, bgrgb, bits, use_video_levels, x, y, w, h
            )


class PrismaPatternGeneratorClient(GenHTTPPatternGeneratorClient):
    """Prisma HTTP REST interface.

    Args:
        host (str): The hostname or IP address of the Prisma device.
        port (int, optional): The port number to connect to. Defaults to 80.
        use_video_levels (bool, optional): Use video levels for RGB values.
            Defaults to False.
        logfile (file-like object, optional): A file-like object to log
            messages. Defaults to None.
    """

    def __init__(
        self,
        host: str,
        port: int = PRISMA_DEFAULT_PORT,
        use_video_levels: bool = False,
        logfile: None | TextIO = None,
    ) -> None:
        GenHTTPPatternGeneratorClient.__init__(
            self, host, port, 8, use_video_levels=use_video_levels, logfile=logfile
        )
        self.prod_prisma = 2
        self.oem_qinc = 1024
        self.prod_oem = struct.pack("<I", self.prod_prisma) + struct.pack(
            "<I", self.oem_qinc
        )
        # UDP discovery of Prisma devices in local network
        self._cast_sockets = {}
        self._threads = []
        self.broadcast_request_port = 7737
        self.broadcast_response_port = 7747
        self.debug = 0
        self._listen_lock = Lock()
        self._listen_state_lock = Lock()
        self._listen_generation = 0
        self._listening = False
        self._event_handlers = {"on_client_added": []}
        self.broadcast_ip = "255.255.255.255"
        self.prismas = {}
        self._size = 10
        self._enable_processing = True
        #: The connection and exception of the last failed streamed patch.
        self.stream_error: tuple[http.client.HTTPConnection, Exception] | None = None

    def adopt_connection(self, connection: http.client.HTTPConnection) -> None:
        """Take a checked connection after the previous one has been retired."""
        # The dialog calls this on the GUI thread after resetting the old peer.
        if not self._connection_lock.acquire(blocking=False):
            raise OSError("Prisma connection is busy")
        try:
            if hasattr(self, "conn"):
                raise OSError("Prisma connection changed during the host check")
            self.host = self.ip = connection.host
            self.conn = connection
        finally:
            self._connection_lock.release()

    @contextlib.contextmanager
    def lut_upload_connection(
        self,
        checked: http.client.HTTPConnection | None,
        *,
        owner: contextlib.AbstractContextManager[None],
    ) -> Iterator[None]:
        """Keep one peer selected throughout the LUT upload."""
        # Check ownership after waiting for the client, before opening or
        # writing to a socket. Keep the worker's client reserved until done.
        with self._connection_lock, owner:
            if checked is None:
                self.connect()
            elif (
                getattr(self, "conn", None) is not checked
                or checked.host != self.host
                or checked.port != self.port
            ):
                raise http.client.NotConnected("The checked Prisma connection changed")
            try:
                yield
            except BaseException:
                # A failed command may leave an unread response or an unknown
                # outcome. Retire this connection without sending another command.
                connection = self.conn
                del self.conn
                connection.close()
                raise

    def __del__(self) -> None:
        """Send a best-effort reset without starting threads during collection."""
        # GC can run while this thread holds threading's registry lock, even
        # when the interpreter is still running.
        with contextlib.suppress(Exception):
            self._disconnect(partial(self._reset, wait_for_response=False))

    @property
    def listening(self) -> bool:
        """Return whether discovery has been started and not stopped."""
        return self._listening

    @listening.setter
    def listening(self, value: bool) -> None:
        with self._listen_state_lock:
            if not value:
                self._listen_generation += 1
            self._listening = value

    def listen(self, *, cancelled: Callable[[], bool] | None = None) -> None:
        """Start listening for Prisma devices unless discovery was cancelled."""
        with self._listen_state_lock:
            generation = self._listen_generation

        with self._listen_lock:
            with self._listen_state_lock:
                # A stop also cancels starts waiting on another bind.
                if generation != self._listen_generation or (
                    cancelled is not None and cancelled()
                ):
                    return
                was_listening = self._listening
                self._listening = True

            host, port = self.broadcast_ip, self.broadcast_response_port
            if (host, port) in self._cast_sockets:
                return

            sock = None
            try:
                sock = socket(AF_INET, SOCK_DGRAM)
                sock.setsockopt(SOL_SOCKET, SO_REUSEADDR, 1)
                sock.setsockopt(SOL_SOCKET, SO_BROADCAST, 1)
                sock.settimeout(0)
                sock.bind(("", port))
                if self.listening:
                    thread = threading.Thread(
                        target=self._cast_receive_handler,
                        name=f"PrismaPatternGeneratorClient.BroadcastHandler[{host}:{port}]",
                        args=(sock, host, port),
                    )
                    thread.start()
                    self._cast_sockets[(host, port)] = sock
                    self._threads.append(thread)
                    return
            except (OSError, RuntimeError) as exception:
                if not was_listening:
                    with self._listen_state_lock:
                        if generation == self._listen_generation:
                            self._listening = False
                if sock is not None:
                    sock.close()
                if isinstance(exception, RuntimeError):
                    raise
                print(f"PrismaPatternGeneratorClient: UDP Port {port:d}: {exception}")
                return

            sock.close()

    def _close_cast_receiver(self, sock: socket, host: str, port: int) -> None:
        """Release the registered receiver while the discovery lock is held."""
        if self._cast_sockets.get((host, port)) is sock:
            self._cast_sockets.pop((host, port))
            _shutdown(sock, (host, port))
            if not self._cast_sockets:
                with self._listen_state_lock:
                    self._listening = False

    def _cast_receive_handler(self, sock: socket, host: str, port: int) -> None:
        """Receive broadcast messages from Prisma devices.

        Args:
            sock (socket): The UDP socket to listen on.
            host (str): The host IP address.
            port (int): The port number to listen on.
        """
        cast = "broadcast"
        if self.debug:
            print(
                "PrismaPatternGeneratorClient: Entering receiver thread for "
                f"{cast:s} port {port:d}"
            )
        try:
            while True:
                try:
                    with self._listen_lock:
                        if not self.listening:
                            self._close_cast_receiver(sock, host, port)
                            break
                        try:
                            data, addr = sock.recvfrom(4096)
                        except TimeoutError:
                            raise
                        except OSError as exception:
                            # Retire a failed socket before another listen()
                            # can see its registration. The read is nonblocking.
                            if exception.errno != errno.EWOULDBLOCK:
                                self._close_cast_receiver(sock, host, port)
                            raise
                except TimeoutError as exception:
                    print(
                        "PrismaPatternGeneratorClient: In receiver thread for "
                        f"{cast:s} port {port:d}:",
                        exception,
                    )
                    continue
                except OSError as exception:
                    if exception.errno == errno.EWOULDBLOCK:
                        sleep(0.05)
                        continue
                    if exception.errno != errno.ECONNRESET or self.debug:
                        print(
                            "PrismaPatternGeneratorClient: In receiver thread for "
                            f"{cast:s} port {port:d}:",
                            exception,
                        )
                    break
                else:
                    with _lock:
                        if self.debug:
                            print(
                                "PrismaPatternGeneratorClient: Received "
                                f"{cast} from {addr[0]}:{addr[1]}: {data}"
                            )
                        if data.startswith(self.prod_oem):
                            name = data[8:32].rstrip(b"\0").decode("utf-8", "replace")
                            serial = data[32:].rstrip(b"\0").decode("utf-8", "replace")
                            self.prismas[addr[0]] = {"serial": serial, "name": name}
                            self._dispatch_event(
                                "on_client_added", (addr, self.prismas[addr[0]])
                            )
        finally:
            with self._listen_lock:
                self._close_cast_receiver(sock, host, port)
        if self.debug:
            print(
                f"PrismaPatternGeneratorClient: Exiting {cast:s} "
                f"receiver thread for port {port:d}"
            )

    def announce(self) -> None:
        """Anounce ourselves."""
        port = self.broadcast_request_port
        sock = socket(AF_INET, SOCK_DGRAM)
        sock.setsockopt(SOL_SOCKET, SO_BROADCAST, 1)
        sock.settimeout(1)
        sock.connect((self.broadcast_ip, port))
        addr = sock.getsockname()
        if self.debug:
            print(
                "PrismaPatternGeneratorClient: Sending broadcast from "
                f"{addr[0]}:{addr[1]} to port {port:d}"
            )
        sock.sendall(self.prod_oem)
        sock.close()

    def bind(self, event_name: str, handler: Callable) -> None:
        """Bind a handler to an event.

        Args:
            event_name (str): The name of the event to bind to.
            handler (Callable): The handler to bind to the event.
        """
        if event_name not in self._event_handlers:
            self._event_handlers[event_name] = []
        self._event_handlers[event_name].append(handler)

    def unbind(
        self, event_name: str, handler: None | Callable = None
    ) -> None | Callable | list[Callable]:
        """Unbind (remove) a handler from an event.

        If handler is None, remove all handlers for the event.

        Args:
            event_name (str): The name of the event to unbind from.
            handler (None | Callable, optional): The handler to remove. If
                None, remove all handlers for the event. Defaults to None.

        Returns:
            The removed handler, all removed handlers if none was specified,
            or None if there was nothing to remove.
        """
        if handler is None:
            return self._event_handlers.pop(event_name, None)

        handlers = self._event_handlers.get(event_name, [])
        if handler in handlers:
            handlers.remove(handler)
            return handler
        return None

    def _dispatch_event(self, event_name: str, event_data: None | Any = None) -> None:  # noqa: ANN401
        """Dispatch events.

        Args:
            event_name (str): The name of the event to dispatch.
            event_data (any, optional): Data associated with the event.
                Defaults to None.
        """
        if self.debug:
            print("PrismaPatternGeneratorClient: Dispatching", event_name)
        for handler in tuple(self._event_handlers.get(event_name, ())):
            handler(event_data)

    def _get_rgb(
        self,
        rgb: tuple[float, float, float],
        bgrgb: tuple[float, float, float],
        bits: int = 8,
        use_video_levels: None | bool = None,
    ) -> tuple[int, int, int]:
        """The RGB range should be 0..1.

        Args:
            rgb (tuple[float, float, float]): RGB color values in the range
                0..1.
            bgrgb (tuple[float, float, float]): Background RGB color values in
                the range 0..1.
            bits (int, optional): Number of bits per channel. Defaults to 8.
            use_video_levels (bool, optional): Use video levels for RGB values.
                Defaults to None.

        Returns:
            tuple[int, int, int]: A tuple containing the RGB and BGRGB values
                encoded for the Prisma HTTP REST interface, and the number of
                bits per channel.
        """
        rgb, bgrgb, bits = GenTCPSockPatternGeneratorServer._get_rgb(
            self, rgb, bgrgb, 8, use_video_levels
        )
        # Encode RGB values for Prisma HTTP REST interface
        # See prisma-sdk/prisma.cpp, PrismaIo::wincolor
        rgb = [round(v) for v in rgb]
        bgrgb = [round(v) for v in bgrgb]
        rgb = (rgb[0] & 0xFF) << 16 | (rgb[1] & 0xFF) << 8 | (rgb[2] & 0xFF) << 0
        bgrgb = (
            (bgrgb[0] & 0xFF) << 16 | (bgrgb[1] & 0xFF) << 8 | (bgrgb[2] & 0xFF) << 0
        )
        return rgb, bgrgb, bits

    def invoke(
        self,
        api: str,
        method: None | str = None,
        params: None | dict = None,
        validate: None | str | dict = None,
    ) -> str | dict:
        """Invoke a method on the Prisma device.

        Args:
            api (str): The API endpoint to call.
            method (None | str, optional): The method to invoke. Defaults to
                None.
            params (None | dict, optional): Parameters to pass to the method.
                Defaults to None.
            validate (None | str | dict, optional): Expected response format or
                value.

        Returns:
            str | dict: The response from the server, validated against the
                expected format or value.
        """
        return self._invoke(api, method, params, validate, connection=self.conn)

    def _invoke(
        self,
        api: str,
        method: str | None = None,
        params: dict | None = None,
        validate: str | dict | None = None,
        *,
        connection: http.client.HTTPConnection,
        deadline: float | None = None,
    ) -> str | dict:
        url = "/" + api
        if method:
            url += "?m=" + method
            if params:
                url += "&" + urllib.parse.unquote_plus(urllib.parse.urlencode(params))
        if not validate:
            validate = {method: "Ok"}
        if deadline is None:
            return self._request("GET", url, validate=validate, connection=connection)
        with _http_deadline(connection, deadline):
            return self._request("GET", url, validate=validate, connection=connection)

    def _shutdown(self, connection: http.client.HTTPConnection) -> None:
        self._reset(connection, wait_for_response=not sys.is_finalizing())

    @staticmethod
    def _reset(
        connection: http.client.HTTPConnection, *, wait_for_response: bool
    ) -> None:
        """Attempt to reset the retired Prisma connection within a deadline."""
        deadline = monotonic() + PRISMA_RESET_TIMEOUT
        with (
            contextlib.suppress(Exception),
            _http_deadline(connection, deadline, watchdog=wait_for_response),
        ):
            connection.request("GET", "/window?m=off&sz=10")
            if wait_for_response:
                with connection.getresponse() as response:
                    response.read()

    def _validate(
        self, resp: HTTPResponse, url: str, validate: str | dict
    ) -> str | dict:
        """Validate the response from the server.

        Args:
            resp (HTTPResponse): The HTTP response object.
            url (str): The URL that was requested.
            validate (str | dict): The expected response format or value.

        Raises:
            http.client.HTTPException: If the response does not match the
                expected format or value.

        Returns:
            str | dict: The validated response data, either as a dictionary or
                raw string.
        """
        raw = resp.read()
        if isinstance(validate, dict):
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise http.client.HTTPException(
                    lang.getstr("response.invalid", (self.host, raw))
                )
            components = urllib.parse.urlparse(url)
            # api = components.path[1:]
            query = urllib.parse.parse_qs(components.query)
            if "m" in query:
                method = query["m"][0]
                if data.get(method) == "Error" and "msg" in data:
                    raise http.client.HTTPException(f"{self.host}: {data['msg']}")
            for key in validate:
                value = validate[key]
                if key not in data:
                    raise http.client.HTTPException(
                        lang.getstr(
                            "response.invalid.missing_key", (self.host, key, raw)
                        )
                    )
                if value is not None and data[key] != value:
                    raise http.client.HTTPException(
                        lang.getstr(
                            "response.invalid.value", (self.host, key, value, raw)
                        )
                    )
            data["raw"] = raw
            return data
        if validate and raw != validate:
            raise http.client.HTTPException(
                lang.getstr("response.invalid", (self.host, raw))
            )
        return raw

    def disable_processing(self, size: int = 10) -> None:
        """Disable processing on the Prisma device.

        Args:
            size (int, optional): The size of the window to set. Defaults to
                10.
        """
        self.enable_processing(False, size)

    def enable_processing(self, enable: bool = True, size: int = 10) -> None:
        """Enable or disable processing on the Prisma device.

        Args:
            enable (bool, optional): If True, processing is enabled; if False,
                it is disabled. Defaults to True.
            size (int, optional): The size of the window to set. Defaults to
                10.
        """
        self._set_processing_window(self.invoke, enable, size)

    @staticmethod
    def _set_processing_window(invoke: Callable, enable: bool, size: int) -> None:
        invoke("Window", "win1" if enable else "win2", {"sz": size})

    def get_config(self) -> dict:
        """Get the current configuration of the Prisma device.

        Returns:
            dict: A dictionary containing the current configuration settings.
        """
        return self.invoke("Prisma", "settings", validate={"v": None, "settings": "Ok"})

    def get_installed_3dluts(self) -> dict:
        """Get a list of installed 3D LUTs.

        Returns:
            dict: A dictionary containing the list of installed 3D LUTs.
        """
        return self.invoke("Cube", "list", validate={"list": "Ok", "v": None})

    def load_preset(
        self, presetname: str, *, retry_closed_connection: bool = False
    ) -> dict:
        """Load a preset by name.

        Args:
            presetname (str): The name of the preset to load.
            retry_closed_connection: Retry once if the checked upload socket closed.
        """
        params = {"n": presetname}
        validate = {"v": None}
        try:
            return self.invoke("Prisma", "loadPreset", params, validate)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            if not retry_closed_connection:
                raise
            # Selecting the same preset again is safe before any LUT changes.
            # HTTPConnection will reopen to the same resolved address and port.
            self.conn.close()
            return self.invoke("Prisma", "loadPreset", params, validate)

    def load_3dlut_file(self, path: str, filename: str) -> None:
        """Load a 3D LUT file.

        Args:
            path (str): The path to the 3D LUT file.
            filename (str): The name of the 3D LUT file to upload.
        """
        with open(path, "rb") as lut3d:
            data = lut3d.read()
        files = [("cubeFile", filename, data)]
        content_type, params = encode_multipart_formdata([], files)
        headers = {"Content-Type": content_type, "Content-Length": str(len(params))}
        # Upload 3D LUT
        self._request("POST", "/fwupload", params, headers)

    def remove_3dlut(self, filename: str) -> None:
        """Remove a 3D LUT by name.

        Args:
            filename (str): The name of the 3D LUT file to remove.
        """
        self.invoke("Cube", "remove", {"n": filename})

    def set_3dlut(self, filename: str) -> None:
        """Set the 3D LUT by name.

        Args:
            filename (str): The name of the 3D LUT file to set.
        """
        # Select 3D LUT
        self.invoke("Prisma", "setCube", {"n": filename, "f": "null"})

    def set_prismavue(self, value: str) -> None:
        """Set the PrismaVue mode.

        Args:
            value (str): The PrismaVue mode to set. Can be "on", "off", or
                "null".
        """
        self.invoke("Prisma", "setPrismaVue", {"a": value, "t": "null"})

    def send_on_connection(
        self,
        connection: http.client.HTTPConnection,
        rgb: tuple[float, float, float],
        bgrgb: tuple[float, float, float],
        *,
        bits: int | None = None,
        use_video_levels: bool | None = None,
        x: float = 0,
        y: float = 0,
        w: float = 1,
        h: float = 1,
    ) -> None:
        """Stream a patch only on the connection chosen when streaming began."""
        with self._connection_lock:
            if getattr(self, "conn", None) is not connection:
                return
            invoke = partial(
                self._invoke,
                connection=connection,
                deadline=monotonic() + PRISMA_PATCH_TIMEOUT,
            )
            try:
                self._send_patch(invoke, rgb, bgrgb, bits, use_video_levels, w, h)
            except (
                OSError,
                http.client.HTTPException,
                json.JSONDecodeError,
                UnicodeError,
            ) as exception:
                print("PrismaPatternGeneratorClient: Sending patch failed:", exception)
                # Whoever notices the retired connection can tell the user why.
                self.stream_error = connection, exception
                # A failed transaction can leave unread data or an unknown
                # command outcome. Retire it before any queued patch or reset.
                if getattr(self, "conn", None) is connection:
                    del self.conn
                connection.close()

    def send(
        self,
        rgb: tuple[float, float, float] = (0, 0, 0),
        bgrgb: tuple[float, float, float] = (0, 0, 0),
        bits: None | int = None,
        use_video_levels: None | bool = None,
        x: float = 0,
        y: float = 0,
        w: float = 1,
        h: float = 1,
    ) -> None:
        """Send an RGB color to the pattern generator.

        The RGB range should be 0..1.

        Args:
            rgb (tuple[float, float, float], optional): RGB color values in the
                range 0..1.
            bgrgb (tuple[float, float, float], optional): Background RGB color
                values in the range 0..1.
            bits (None | int, optional): Number of bits per channel. Defaults
                to None.
            use_video_levels (None | bool, optional): Use video levels for RGB
                values. Defaults to None.
            x (float, optional): X position of the rectangle. Defaults to 0.
            y (float, optional): Y position of the rectangle. Defaults to 0.
            w (float, optional): Width of the rectangle. Defaults to 1.
            h (float, optional): Height of the rectangle. Defaults to 1.
        """
        self._send_patch(self.invoke, rgb, bgrgb, bits, use_video_levels, w, h)

    def _send_patch(
        self,
        invoke: Callable,
        rgb: tuple[float, float, float],
        bgrgb: tuple[float, float, float],
        bits: int | None,
        use_video_levels: bool | None,
        w: float,
        h: float,
    ) -> None:
        rgb, bgrgb, bits = self._get_rgb(rgb, bgrgb, bits, use_video_levels)
        invoke("Window", "color", {"bg": bgrgb, "fg": rgb})
        size = (w + h) / 2.0 * 100
        if size != self._size:
            self._set_processing_window(invoke, self._enable_processing, size)
            self._size = size


class ResolveLSPatternGeneratorServer(GenTCPSockPatternGeneratorServer):
    """Resolve LS pattern generator server using TCP sockets.

    Args:
        port (int): The port number to listen on. Defaults to 20002.
        bits (int): Number of bits per channel. Defaults to 8.
        use_video_levels (bool): Use video levels for RGB values. Defaults to
            False.
        logfile (None | TextIO, optional): A file-like object to log messages.
            Defaults to None.
    """

    def __init__(
        self,
        port: int = RESOLVE_DEFAULT_PORT,
        bits: int = RESOLVE_LS_DEFAULT_BITS,
        use_video_levels: bool = False,
        logfile: None | TextIO = None,
    ) -> None:
        GenTCPSockPatternGeneratorServer.__init__(
            self, port, bits, use_video_levels, logfile
        )

    def send(
        self,
        rgb: tuple[float, float, float] = (0, 0, 0),
        bgrgb: tuple[float, float, float] = (0, 0, 0),
        bits: None | int = None,
        use_video_levels: None | bool = None,
        x: float = 0,
        y: float = 0,
        w: float = 1,
        h: float = 1,
    ) -> None:
        """Send an RGB color to the pattern generator.

        The RGB range should be 0..1.

        Args:
            rgb (tuple, optional): RGB color values in the range 0..1.
            bgrgb (tuple, optional): Background RGB color values in the range 0..1.
            bits (None | int, optional): Number of bits per channel. Defaults
                to None.
            use_video_levels (None | bool, optional): Use video levels for RGB
                values. Defaults to None.
            x (float, optional): X position of the rectangle. Defaults to 0.
            y (float, optional): Y position of the rectangle. Defaults to 0.
            w (float, optional): Width of the rectangle. Defaults to 1.
            h (float, optional): Height of the rectangle. Defaults to 1.
        """
        rgb, bgrgb, bits = self._get_rgb(rgb, bgrgb, bits, use_video_levels)
        xml = (
            '<?xml version="1.0" encoding="UTF-8" ?><calibration><shapes>'
            "<rectangle>"
            f'<color red="{rgb[0]:d}" green="{rgb[1]:d}" blue="{rgb[2]:d}" />'
            f'<geometry x="{x:.4f}" y="{y:.4f}" cx="{w:.4f}" cy="{h:.4f}" />'
            "</rectangle>"
            "</shapes></calibration>"
        )
        self.conn.sendall(struct.pack(">I", len(xml)) + xml.encode("utf-8"))


class ResolveCMPatternGeneratorServer(GenTCPSockPatternGeneratorServer):
    """Resolve Colorimeter pattern generator server using TCP sockets.

    Args:
        port (int, optional): The port number to listen on. Defaults to 20002.
        bits (int, optional): Number of bits per channel. Defaults to 10.
        use_video_levels (bool, optional): Use video levels for RGB values.
            Defaults to False.
        logfile (None | TextIO, optional): A file-like object to log messages.
            Defaults to None.
    """

    def __init__(
        self,
        port: int = RESOLVE_DEFAULT_PORT,
        bits: int = RESOLVE_DEFAULT_BITS,
        use_video_levels: bool = False,
        logfile: None | TextIO = None,
    ) -> None:
        GenTCPSockPatternGeneratorServer.__init__(
            self, port, bits, use_video_levels, logfile
        )

    def send(
        self,
        rgb: tuple[float, float, float] = (0, 0, 0),
        bgrgb: tuple[float, float, float] = (0, 0, 0),
        bits: None | int = None,
        use_video_levels: None | bool = None,
        x: float = 0,
        y: float = 0,
        w: float = 1,
        h: float = 1,
    ) -> None:
        """Send an RGB color to the pattern generator.

        The RGB range should be 0..1.

        Args:
            rgb (tuple, optional): RGB color values in the range 0..1.
            bgrgb (tuple, optional): Background RGB color values in the range
                0..1.
            bits (None | int, optional): Number of bits per channel. Defaults
                to None.
            use_video_levels (None | bool, optional): Use video levels for RGB
                values. Defaults to None.
            x (float, optional): X position of the rectangle. Defaults to 0.
            y (float, optional): Y position of the rectangle. Defaults to 0.
            w (float, optional): Width of the rectangle. Defaults to 1.
            h (float, optional): Height of the rectangle. Defaults to 1.
        """
        rgb, bgrgb, bits = self._get_rgb(rgb, bgrgb, bits, use_video_levels)
        xml = (
            '<?xml version="1.0" encoding="utf-8"?><calibration>'
            f'<color red="{rgb[0]:d}" green="{rgb[1]:d}" '
            f'blue="{rgb[2]:d}" bits="{bits:d}"/>'
            f'<background red="{bgrgb[0]:d}" green="{bgrgb[1]:d}" '
            f'blue="{bgrgb[2]:d}" bits="{bits:d}"/>'
            f'<geometry x="{x:.4f}" y="{y:.4f}" cx="{w:.4f}" cy="{h:.4f}"/>'
            "</calibration>"
        )
        self.conn.sendall(struct.pack(">I", len(xml)) + xml.encode("utf-8"))


class WebWinHTTPPatternGeneratorServer(ThreadingMixIn, TCPServer):
    """WebWin pattern generator server using HTTP REST interface.

    Args:
        port (int): The port number to listen on.
        logfile (None | TextIO, optional): A file-like object to log messages.
            Defaults to None.
    """

    def __init__(self, port: int, logfile: None | TextIO = None) -> None:
        # Handle each HTTP client request in its own thread so multiple
        # remote browser devices can stay connected simultaneously.
        self.daemon_threads = True
        self.block_on_close = False
        self.port = port
        TCPServer.__init__(self, ("", port), webwin.WebWinHTTPRequestHandler)
        self.timeout = 1
        self.patterngenerator = self
        self._listening = threading.Event()
        self._pattern_lock = threading.Lock()
        self._pattern_changed = threading.Condition(self._pattern_lock)
        self._pattern_seq = 0
        self.logfile = logfile
        self.pattern = "#808080|#808080|0|0|1|1"

    def disconnect_client(self) -> None:
        """Disconnect the current client and clean up resources."""
        self.listening = False

    def handle_error(self, request: Request, client_address: str) -> None:
        """Handle errors that occur during request processing.

        Args:
            request (Request): The request object that caused the error.
            client_address (str): The address of the client that made the
                request.
        """
        print(
            "Exception happened during processing of request from "
            f"{client_address}:{sys.exc_info()[1]}:"
        )

    @property
    def listening(self) -> bool:
        """Check if the server is currently listening for requests.

        Returns:
            bool: True if the server is listening, False otherwise.
        """
        return self._listening.is_set()

    @listening.setter
    def listening(self, value: bool) -> None:
        """Set the listening state of the server.

        Args:
            value (bool): If True, the server starts listening for requests.
                If False, it stops listening and cleans up any existing
                connections.
        """
        if value:
            self._listening.set()
            return
        self._listening.clear()
        with self._pattern_changed:
            # Wake any long-poll requests so they can terminate quickly.
            self._pattern_changed.notify_all()
        if hasattr(self, "conn"):
            self.shutdown_request(self.conn)
            del self.conn
        if hasattr(self, "_thread") and self._thread.is_alive():
            self.shutdown()

    def send(
        self,
        rgb: tuple[float, float, float] = (0, 0, 0),
        bgrgb: tuple[float, float, float] = (0, 0, 0),
        bits: None | int = None,
        use_video_levels: None | bool = None,
        x: float = 0,
        y: float = 0,
        w: float = 1,
        h: float = 1,
    ) -> None:
        """Send an RGB color to the pattern generator. The RGB range should be 0..1.

        Args:
            rgb (tuple[float, float, float], optional): RGB color values in the
                range 0..1.
            bgrgb (tuple[float, float, float], optional): Background RGB color
                values in the range 0..1.
            bits (None | int, optional): Number of bits per channel. Defaults
                to None.
            use_video_levels (None | bool, optional): Use video levels for RGB
                values. Defaults to None.
            x (float, optional): X position of the rectangle. Defaults to 0.
            y (float, optional): Y position of the rectangle. Defaults to 0.
            w (float, optional): Width of the rectangle. Defaults to 1.
            h (float, optional): Height of the rectangle. Defaults to 1.
        """
        # Convert normalized RGB values to 8-bit CSS hex colors.
        pattern = [
            "#{:02x}{:02x}{:02x}".format(
                *tuple(max(0, min(255, round(v * 255))) for v in rgb)
            ),
            "#{:02x}{:02x}{:02x}".format(
                *tuple(max(0, min(255, round(v * 255))) for v in bgrgb)
            ),
            f"{x:.4f}|{y:.4f}|{w:.4f}|{h:.4f}",
        ]
        with self._pattern_changed:
            self.pattern = "|".join(pattern)
            self._pattern_seq += 1
            self._pattern_changed.notify_all()

    def wait_for_pattern_change(self, curpat: str, timeout: float = 25.0) -> str:
        """Return current pattern, waiting until it changes or times out."""
        with self._pattern_changed:
            current = self.pattern
            start_seq = self._pattern_seq
            if self._listening.is_set() and current == curpat:
                self._pattern_changed.wait_for(
                    lambda: (
                        not self._listening.is_set()
                        or self._pattern_seq != start_seq
                        or self.pattern != curpat
                    ),
                    timeout=timeout,
                )
                current = self.pattern
            return current

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        """Handle one request at a time until shutdown.

        Polls for shutdown every poll_interval seconds. Ignores
        self.timeout. If you need to do periodic tasks, do them in
        another thread.
        """
        try:
            while self._listening.is_set():
                # XXX: Consider using another file descriptor or
                # connecting to the socket to wake this up instead of
                # polling. Polling reduces our responsiveness to a
                # shutdown request and wastes cpu at all other times.
                r, w, e = _eintr_retry(select.select, [self], [], [], poll_interval)
                if self in r:
                    self._handle_request_noblock()
        except Exception as exception:
            print(
                "Exception in WebWinHTTPPatternGeneratorServer.serve_forever:",
                exception,
            )
            self._listening.clear()

    def shutdown(self) -> None:
        """Stop the serve_forever loop.

        Blocks until the loop has finished. This must be called while
        serve_forever() is running in another thread.
        """
        self._listening.clear()
        while self._thread.is_alive():
            sleep(0.05)

    def wait(self) -> None:
        """Wait for a client to connect and process the request."""
        self.listening = True
        if self.logfile:
            try:
                host = get_network_addr()
            except OSError:
                host = gethostname()
            self.logfile.write(
                "{} {}:{}\n".format(lang.getstr("webserver.waiting"), host, self.port)
            )
        self.socket.settimeout(1)
        while self.listening:
            try:
                self.conn, addr = self.get_request()
            except TimeoutError:
                continue
            self.conn.settimeout(1)
            break
        self.socket.settimeout(None)
        if not self.listening:
            return
        try:
            self.process_request(self.conn, addr)
        except Exception:
            self.handle_error(self.conn, addr)
            self.disconnect_client()
        else:
            self._thread = threading.Thread(
                target=self.serve_forever,
                name="WebWinHTTPPatternGeneratorServerThread",
            )
            self._thread.start()
            print(lang.getstr("connection.established"))


if __name__ == "__main__":
    patterngenerator = GenTCPSockPatternGeneratorServer()
