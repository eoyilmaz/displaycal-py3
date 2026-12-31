import multiprocessing.synchronize

from displaycal import worker_base
from displaycal.utils.multiprocess import pool_slice


def _report_abort(chunk, thread_abort_event, progress_queue):
    """Pool worker that returns if the abort event is set, then sets it."""
    was_set = thread_abort_event.is_set()
    thread_abort_event.set()
    progress_queue.put(100)
    return was_set


def test_worker_does_not_use_named_semaphores(monkeypatch):
    """Creating a worker takes none of the system's semaphores (#1236)."""

    def fail(*args, **kwargs):
        raise AssertionError("a semaphore was created")

    monkeypatch.setattr(multiprocessing.synchronize.SemLock, "__init__", fail)
    worker = worker_base.WorkerBase()
    assert not worker.thread_abort
    worker.thread_abort = True
    assert worker.thread_abort
    worker.thread_abort = False
    assert not worker.thread_abort


def test_thread_abort_reaches_pool_workers():
    """An abort that was requested before the pool started is seen by it."""
    worker = worker_base.WorkerBase()
    event = worker.thread_abort.event
    worker.thread_abort = True
    assert pool_slice(
        _report_abort, [1, 2], num_workers=2, thread_abort=worker.thread_abort
    ) == [True, True]
    assert worker.thread_abort.event is event
    assert worker.thread_abort


def test_thread_abort_is_set_by_pool_workers():
    """An event set in a worker process is still set after the pool is gone."""
    worker = worker_base.WorkerBase()
    event = worker.thread_abort.event
    pool_slice(_report_abort, [1, 2], num_workers=2, thread_abort=worker.thread_abort)
    assert worker.thread_abort.event is event
    assert worker.thread_abort


def test_printcmdline_1():
    """Test worker_base.printcmdline() function for issue #73"""
    # Command line:
    cmd = "/home/eoyilmaz/.local/bin/Argyll_V2.3.0/bin/colprof"
    args = [
        "-v",
        "-qh",
        "-ax",
        "-bn",
        "-C",
        b"No copyright. Created with DisplayCAL 3.8.9.3 and Argyll CMS 2.3.0",
        "-A",
        "Dell, Inc.",
        "-D",
        "UP2516D_#1_2022-04-01_00-26_2.2_F-S_XYZLUT+MTX",
        "/tmp/DisplayCAL-i91d9z8_/UP2516D_#1_2022-04-01_00-26_2.2_F-S_XYZLUT+MTX",
    ]
    # fn = "<bound method WorkerBase.log of <displaycal.worker.Worker object at 0x7f7b941bb6a0>>"
    cwd = "/tmp/DisplayCAL-i91d9z8_"
    worker_base.printcmdline(cmd=cmd, args=args, cwd=cwd)
