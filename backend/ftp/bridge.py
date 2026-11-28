"""Cancellation-aware synchronous bridge from FTP workers to the API loop."""
from asyncio import run_coroutine_threadsafe
from concurrent.futures import CancelledError, TimeoutError
from time import monotonic


def wait_on_loop(coro, loop, *, stop_event=None, timeout=60):
    if not loop.is_running() or (stop_event is not None and stop_event.is_set()):
        coro.close()
        raise OSError("FTP service is stopping")
    try:
        future = run_coroutine_threadsafe(coro, loop)
    except RuntimeError as error:
        coro.close()
        raise OSError("FTP service is unavailable") from error
    deadline = None if timeout is None else monotonic() + timeout
    try:
        while True:
            if future.done():
                return future.result()
            if stop_event is not None and stop_event.is_set():
                raise OSError("FTP service is stopping")
            if deadline is not None and monotonic() >= deadline:
                raise OSError("FTP backend operation timed out")
            try:
                return future.result(timeout=.25)
            except TimeoutError:
                # A coroutine can itself raise TimeoutError. Do not confuse it
                # with the periodic wait timeout.
                if future.done():
                    return future.result()
    except CancelledError as error:
        raise OSError("FTP backend operation cancelled") from error
    finally:
        if not future.done():
            future.cancel()
