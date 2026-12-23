"""Cancellation for one CLI invocation, including threaded HTTP reads."""

from __future__ import annotations

import socket
from concurrent.futures import Future, wait
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from functools import wraps
from queue import SimpleQueue
from threading import Event, Lock, Thread, current_thread, main_thread


_current = ContextVar("speedbench_cancel", default=None)


class _State:
    def __init__(self):
        self.stopped = Event()
        self.lock = Lock()
        self.sockets = set()

    def cancel(self):
        self.stopped.set()
        with self.lock:
            sockets = tuple(self.sockets)
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


@contextmanager
def cancellation_scope():
    token = _current.set(_State())
    try:
        yield
    finally:
        _current.reset(token)


def cancel():
    state = _current.get()
    if state is not None:
        state.cancel()


def checkpoint():
    state = _current.get()
    if state is not None and state.stopped.is_set():
        raise KeyboardInterrupt


@contextmanager
def watch_socket(sock):
    state = _current.get()
    if state is None or sock is None:
        yield
        return
    with state.lock:
        checkpoint()
        state.sockets.add(sock)
    try:
        yield
    finally:
        with state.lock:
            state.sockets.discard(sock)


class RequestPool:
    """Reuse one thread per stream without an unbounded join on interruption.

    On Windows, shutdown() can leave a socket read waiting in select() until
    its idle timeout. Only network I/O may outlive this scope. Source writes,
    temporary samples, and reports always belong to the coordinator.
    """

    def __init__(self, max_workers):
        self.jobs = SimpleQueue()
        self.workers = [Thread(target=self._work, daemon=True) for _ in range(max_workers)]

    def _work(self):
        while (item := self.jobs.get()) is not None:
            job, fn, args = item
            if job.set_running_or_notify_cancel():
                try:
                    job.set_result(fn(*args))
                except BaseException as exc:
                    job.set_exception(exc)
            # Do not keep an entire previous prompt alive between rounds.
            del item, job, fn, args

    def __enter__(self):
        try:
            for worker in self.workers:
                worker.start()
        except BaseException:
            self._stop()
            raise
        return self

    def _stop(self):
        for _ in self.workers:
            self.jobs.put(None)

    def __exit__(self, exc_type, *_):
        self._stop()
        state = _current.get()
        if exc_type is KeyboardInterrupt or state is not None and state.stopped.is_set():
            return
        for worker in self.workers:
            worker.join()

    def submit(self, fn, *args):
        job = Future()
        self.jobs.put((job, fn, args))
        return job


def network_blocks(fn):
    """Pull a single network block at a time. The writer never leaves its thread."""
    @wraps(fn)
    def blocks(*args, **kwargs):
        stream = fn(*args, **kwargs)
        if _current.get() is None:
            yield from stream
            return
        with RequestPool(1) as pool:
            while True:
                checkpoint()
                block = result(submit(pool, next, stream, None))
                if block is None:
                    return
                yield block
    return blocks


def submit(pool, fn, *args):
    if _current.get() is None:
        return pool.submit(fn, *args)
    ctx = copy_context()
    return pool.submit(ctx.run, fn, *args)


def result(job):
    """Windows needs bounded waits to deliver Ctrl+C to the Python main thread."""
    try:
        if isinstance(job, Future):
            while not job.done():
                checkpoint()
                wait((job,), timeout=.1)
        return job.result()
    except KeyboardInterrupt:
        cancel()
        raise


def backoff(delay):
    state = _current.get()
    if state is None:
        Event().wait(delay)
    elif state.stopped.wait(delay):
        raise KeyboardInterrupt


def network_call(fn):
    """Allow cancellation even if DNS resolution is blocked in a source worker."""
    @wraps(fn)
    def run(*args, **kwargs):
        if _current.get() is None:
            return fn(*args, **kwargs)
        return _background(fn, args, kwargs)
    return run


def _background(fn, args, kwargs):
    checkpoint()
    job = Future()

    def call():
        try:
            job.set_result(fn(*args, **kwargs))
        except BaseException as exc:
            job.set_exception(exc)

    ctx = copy_context()
    Thread(target=ctx.run, args=(call,), daemon=True).start()
    return result(job)


def interruptible(fn):
    """Keep the coordinator responsive during untimed, blocking network calls.

    Calls already made by inference workers stay on those workers. No wrapper
    thread is created in the timed request path.
    """
    @wraps(fn)
    def run(*args, **kwargs):
        if _current.get() is None or current_thread() is not main_thread():
            return fn(*args, **kwargs)
        return _background(fn, args, kwargs)

    return run
