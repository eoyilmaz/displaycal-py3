# Standard Library Imports
import atexit
import gc
import logging
import os
import struct
import sys
import threading
import weakref
from multiprocessing.queues import Queue
from queue import Empty
from types import SimpleNamespace
from unittest.mock import patch

# Third Party Imports
import pytest

# Local Imports
import displaycal.system.windows.mscms as mscms_module
from displaycal.system.windows.mscms import WCSManagerProxy, WCSManagerShutdownError

# Tests including mocks and multiprocess do not work under Windows due to spawn != fork, so this is why some tests are ugly


def _mock_wcs_worker_process(request_queue, response_queue, log_queue):
    """Test replacement for the real _wcs_worker_process."""
    while True:
        try:
            request = request_queue.get(timeout=1.0)
        except Empty:
            continue

        if request is None:
            break

        request_id = request["id"]
        method_name = request["method"]
        args = request.get("args", ())
        kwargs = request.get("kwargs", {})

        response = {
            "type": "resp_success",
            "id": request_id,
            "result": {"method": method_name, "args": args, "kwargs": kwargs},
        }
        response_queue.put(response)


def _oserror_wcs_worker_process(request_queue, response_queue, log_queue):
    while True:
        try:
            request = request_queue.get(timeout=1.0)
        except Empty:
            continue
        if request is None:
            break

        request_id = request["id"]
        method_name = request["method"]

        if method_name == "SetCalibrationManagementState":
            error = OSError(5, "Access is denied")
            response = {
                "type": "resp_error",
                "id": request_id,
                "error": {
                    "type": "OSError",
                    "message": str(error),
                    "errno": error.errno,
                },
            }
        else:
            response = {
                "type": "resp_success",
                "id": request_id,
                "result": {"method": method_name},
            }

        response_queue.put(response)


def _log_on_shutdown(request_queue, response_queue, log_queue):
    assert request_queue.get(timeout=5) is None
    log_queue.put(
        logging.makeLogRecord({"msg": "worker stopped", "levelno": logging.INFO})
    )


def _die_holding_log_lock(request_queue, response_queue, log_queue):
    with log_queue._wlock:
        os._exit(1)


def _die_after_partial_log_write(request_queue, response_queue, log_queue):
    with log_queue._wlock:
        # Write a queue frame header and only part of the payload.
        os.write(log_queue._writer.fileno(), struct.pack("!i", 8) + b"x")
        os._exit(1)


@pytest.fixture
def wcs_manager():
    original_worker = mscms_module._wcs_worker_process
    mscms_module._wcs_worker_process = _mock_wcs_worker_process

    manager = None
    try:
        manager = mscms_module.WCSManager()
        yield manager
    finally:
        if manager:
            manager.shutdown()

        mscms_module._wcs_worker_process = original_worker


def test_manager_initialization(wcs_manager):
    assert wcs_manager._worker_process.is_alive()


@pytest.mark.parametrize("automatic", [False, True])
def test_shutdown_releases_log_listener(wcs_manager, automatic):
    """A stopped manager must not retain its logging thread and queue."""
    listener_thread = wcs_manager._log_listener._thread
    try:
        if automatic:
            wcs_manager._atexit_shutdown()
        else:
            wcs_manager.shutdown()
        assert not listener_thread.is_alive()
        assert wcs_manager._log_queue._closed
        assert wcs_manager._log_queue._reader.closed
        assert wcs_manager._log_queue._writer.closed
        feeder = wcs_manager._log_queue._thread
        assert feeder is None or not feeder.is_alive()
    finally:
        # Leave no diagnostic thread behind when checking the unfixed code.
        if listener_thread.is_alive():
            wcs_manager._log_listener.stop()


def test_shutdown_does_not_retain_manager_until_process_exit(monkeypatch):
    """An explicitly stopped manager can release its process and queue handles."""
    monkeypatch.setattr(mscms_module, "_wcs_worker_process", _mock_wcs_worker_process)
    manager = mscms_module.WCSManager()
    reference = weakref.ref(manager)
    manager.shutdown()
    del manager
    gc.collect()
    try:
        assert reference() is None
    finally:
        # Clean up the old atexit registration and listener on a failing run.
        retained = reference()
        if retained is not None:
            atexit.unregister(retained._atexit_shutdown)
            if retained._log_listener._thread is not None:
                retained._log_listener.stop()


def test_shutdown_drains_worker_logs(monkeypatch, caplog):
    """Keep complete records queued by the worker just before it exits."""
    monkeypatch.setattr(mscms_module, "_wcs_worker_process", _log_on_shutdown)
    monkeypatch.setattr(mscms_module.logger, "handlers", [caplog.handler])
    manager = mscms_module.WCSManager()
    manager.shutdown()

    assert "worker stopped" in caplog.messages


def test_shutdown_drains_log_written_after_an_earlier_timeout(monkeypatch, caplog):
    """An idle timeout from before shutdown cannot end the final drain."""
    timed_out = threading.Event()
    closing = threading.Event()
    get = Queue.get
    enqueue_sentinel = mscms_module._WCSLogListener.enqueue_sentinel

    def delay_log_timeout(queue, block=True, timeout=None):
        try:
            return get(queue, block, timeout)
        except Empty:
            if timeout == 0.1 and not timed_out.is_set():
                timed_out.set()
                closing.wait(5)
            raise

    def close_log_writer(listener):
        enqueue_sentinel(listener)
        closing.set()

    # Tell the log listener's reads apart from the response listener's.
    monkeypatch.setattr(mscms_module._WCSLogListener, "_idle_timeout", 0.1)
    monkeypatch.setattr(Queue, "get", delay_log_timeout)
    monkeypatch.setattr(
        mscms_module._WCSLogListener, "enqueue_sentinel", close_log_writer
    )
    monkeypatch.setattr(mscms_module, "_wcs_worker_process", _log_on_shutdown)
    monkeypatch.setattr(mscms_module.logger, "handlers", [caplog.handler])
    manager = mscms_module.WCSManager()
    try:
        assert timed_out.wait(5)
        manager.shutdown()
        assert "worker stopped" in caplog.messages
    finally:
        closing.set()
        manager.shutdown()


@pytest.mark.skipif(sys.platform == "win32", reason="Requires a POSIX pipe descriptor")
def test_shutdown_unblocks_a_partial_response(wcs_manager, monkeypatch):
    """Finish response cleanup even if the worker left an incomplete frame."""
    queue = wcs_manager._response_queue
    listener = wcs_manager._response_listener_thread
    reading = threading.Event()
    recv_bytes = queue._recv_bytes

    def receive():
        reading.set()
        return recv_bytes()

    monkeypatch.setattr(queue, "_recv_bytes", receive)
    try:
        os.write(queue._writer.fileno(), struct.pack("!i", 8) + b"x")
        assert reading.wait(5)
        wcs_manager.shutdown()
        assert not listener.is_alive()
        assert queue._reader.closed
    finally:
        queue._writer.close()
        listener.join(5)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows queues have no write lock")
@pytest.mark.parametrize(
    "worker", [_die_holding_log_lock, _die_after_partial_log_write]
)
def test_shutdown_survives_worker_abandoning_log_write_lock(monkeypatch, worker):
    """Either an abandoned lock or a partial frame must permit shutdown."""
    monkeypatch.setattr(mscms_module, "_wcs_worker_process", worker)
    manager = mscms_module.WCSManager()
    manager._worker_process.join(5)
    assert manager._worker_process.exitcode == 1
    finished = threading.Event()
    errors = []

    def shutdown():
        try:
            manager.shutdown()
        except Exception as error:
            errors.append(error)
        finally:
            finished.set()

    thread = threading.Thread(target=shutdown, daemon=True)
    thread.start()
    try:
        assert finished.wait(5)
        assert errors == []
        assert manager._log_listener._thread is None
    finally:
        if thread.is_alive():
            # Unblock the older implementations on a failing run.
            manager._log_queue._wlock.release()
            if worker is _die_after_partial_log_write:
                manager._log_queue._writer.close()
            thread.join(5)


@pytest.mark.skipif(sys.platform == "win32", reason="Requires a POSIX pipe descriptor")
@pytest.mark.parametrize("partial_frame", [False, True])
def test_shutdown_with_an_extra_log_writer(wcs_manager, partial_frame):
    """A surviving pipe writer must not block WCS shutdown."""
    wcs_manager._stop_worker()
    assert not wcs_manager._worker_process.is_alive()
    queue = wcs_manager._log_queue
    extra_writer = os.dup(queue._writer.fileno())
    listener = wcs_manager._log_listener._thread
    shutdown = threading.Thread(target=wcs_manager.shutdown, daemon=True)

    try:
        if partial_frame:
            os.write(extra_writer, struct.pack("!i", 8) + b"x")
        shutdown.start()
        shutdown.join(5)
        assert not shutdown.is_alive()
        if partial_frame:
            assert listener.is_alive()
            assert not queue._reader.closed
        else:
            assert not listener.is_alive()
            assert queue._reader.closed
    finally:
        os.close(extra_writer)
        shutdown.join(5)

    wcs_manager.shutdown()
    assert not listener.is_alive()
    assert queue._reader.closed


def test_shutdown_can_retry_if_worker_survives(wcs_manager):
    """A live writer must not block shutdown or prevent a later cleanup."""
    worker = wcs_manager._worker_process
    listener = wcs_manager._log_listener._thread
    shutdown = threading.Thread(target=wcs_manager.shutdown, daemon=True)

    try:
        # Model a worker surviving the bounded stop, without waiting for
        # termination timeouts or depending on platform signal handling.
        with patch.object(wcs_manager, "_stop_worker"):
            shutdown.start()
            shutdown.join(2)
        assert not shutdown.is_alive()
        assert worker.is_alive()
        assert listener.is_alive()
    finally:
        wcs_manager._stop_worker()
        shutdown.join(5)

    wcs_manager.shutdown()
    assert not listener.is_alive()
    assert wcs_manager._log_queue._reader.closed


def test_handle_check_cannot_restart_a_stopped_manager(wcs_manager, monkeypatch):
    """An in-flight handle check must leave the stopped worker stopped."""
    checking = threading.Event()
    release = threading.Event()

    def num_handles():
        checking.set()
        release.wait(5)
        return wcs_manager.handle_threshold + 1

    monkeypatch.setattr(
        mscms_module.psutil,
        "Process",
        lambda pid: SimpleNamespace(num_handles=num_handles),
    )
    worker = wcs_manager._worker_process
    with patch.object(wcs_manager, "_start_worker") as start_worker:
        check = threading.Thread(target=wcs_manager._handle_check_worker, daemon=True)
        check.start()
        try:
            assert checking.wait(5)
            wcs_manager.shutdown()
        finally:
            release.set()
            check.join(5)

    assert not check.is_alive()
    start_worker.assert_not_called()
    assert not worker.is_alive()
    assert wcs_manager._shutdown_event.is_set()


def test_successful_method_call(wcs_manager):
    result = wcs_manager.get_calibration_management_state()
    assert result["method"] == "GetCalibrationManagementState"
    assert result["args"] == ()
    assert result["kwargs"] == {}


def test_method_call_with_args(wcs_manager):
    scope = "user"
    device_key = r"\\?\DISPLAY#..."
    result = wcs_manager.get_default_color_profile(scope, device_key)
    assert result["method"] == "GetDefaultColorProfile"
    assert scope in result["args"]
    assert device_key in result["args"]


def test_call_after_shutdown_raises_error():
    import displaycal.system.windows.mscms as mscms_module

    original_worker = mscms_module._wcs_worker_process
    mscms_module._wcs_worker_process = _mock_wcs_worker_process

    manager = None
    try:
        manager = mscms_module.WCSManager()

        manager.shutdown()

        with pytest.raises(
            WCSManagerShutdownError, match="WCSManager is set to shut down"
        ):
            manager.get_calibration_management_state()

    finally:
        mscms_module._wcs_worker_process = original_worker
        if manager and not manager._shutdown_event.is_set():
            manager.shutdown()


def test_exception_transparency_oserror():
    original_worker = mscms_module._wcs_worker_process
    mscms_module._wcs_worker_process = _oserror_wcs_worker_process

    manager = None
    try:
        manager = mscms_module.WCSManager()

        with pytest.raises(OSError) as exc_info:
            manager.set_calibration_management_state(True)

        assert exc_info.value.errno == 5
        assert "Access is denied" in str(exc_info.value)

    finally:
        if manager:
            manager.shutdown()
        mscms_module._wcs_worker_process = original_worker


@pytest.fixture
def clean_wcs_proxy():
    """Reset the singleton before and after each test."""
    WCSManagerProxy._instance = None
    yield
    WCSManagerProxy._instance = None


def test_wcs_proxy_lazy_init(clean_wcs_proxy):
    proxy = WCSManagerProxy()

    assert WCSManagerProxy._instance is None

    with patch("displaycal.system.windows.mscms.WCSManager") as MockManager:
        mock_instance = MockManager.return_value
        mock_instance.get_calibration_management_state.return_value = True

        assert WCSManagerProxy._instance is None
        result = proxy.get_calibration_management_state()
        assert WCSManagerProxy._instance is not None

        MockManager.assert_called_once()
        mock_instance.get_calibration_management_state.assert_called_once()
        assert result is True


def test_wcs_proxy_singleton(clean_wcs_proxy):
    proxy = WCSManagerProxy()
    proxy2 = WCSManagerProxy()

    with patch("displaycal.system.windows.mscms.WCSManager") as MockManager:
        mock_instance = MockManager.return_value
        mock_instance.get_calibration_management_state.return_value = True

        proxy.get_calibration_management_state()

        assert proxy._instance == proxy2._instance


def test_retry_does_not_retry_no_retry_on_subclass():
    """NotImplementedError isn't retried although it is a RuntimeError (#1119)."""
    calls = []

    @mscms_module.retry(
        retries=5,
        base_delay=0,
        retry_on=(RuntimeError,),
        no_retry_on=(NotImplementedError,),
    )
    def missing_api():
        calls.append(1)
        raise NotImplementedError("not available on this OS")

    with pytest.raises(NotImplementedError):
        missing_api()
    assert len(calls) == 1


def test_retry_still_retries_other_retry_on_errors():
    """Other RuntimeErrors are still retried."""
    calls = []

    @mscms_module.retry(
        retries=2,
        base_delay=0,
        retry_on=(RuntimeError,),
        no_retry_on=(NotImplementedError,),
    )
    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("IPC hiccup")
        return "ok"

    assert flaky() == "ok"
    assert len(calls) == 3


@pytest.mark.skipif(sys.platform != "win32", reason="mscms_wrapper is Windows only")
@pytest.mark.parametrize(
    ("exported", "expected"),
    [
        (
            (
                "ColorProfileAddDisplayAssociation",
                "ColorProfileRemoveDisplayAssociation",
                "ColorProfileSetDisplayDefaultAssociation",
            ),
            True,
        ),
        # e.g. Windows 10: none or only some of them are exported.
        ((), False),
        (("ColorProfileAddDisplayAssociation",), False),
    ],
)
def test_display_color_profile_apis_available(monkeypatch, exported, expected):
    """The Advanced Color APIs count as available only if all are exported (#1119)."""
    from types import SimpleNamespace

    from displaycal.system.windows import mscms_wrapper

    fake_windll = SimpleNamespace(mscms=SimpleNamespace(**dict.fromkeys(exported)))
    monkeypatch.setattr(mscms_wrapper.ctypes, "windll", fake_windll)
    mscms_wrapper.display_color_profile_apis_available.cache_clear()
    try:
        assert mscms_wrapper.display_color_profile_apis_available() is expected
    finally:
        mscms_wrapper.display_color_profile_apis_available.cache_clear()
