"""Cooperative abort for an ingestion step the server has given up on (#1402).

A thread cannot be killed. When the server stops waiting for an ingestion step
(its deadline passed, or the user cancelled it) the step's thread keeps going,
and what it writes after that point would race the next run on the same Delta
table and re-register files the failed run no longer owns. The server therefore
sets an abort event for the step, and the commit points (a Delta write, any
mutating API request) call :func:`raise_if_aborted` before they change anything.

The event lives in a :class:`~contextvars.ContextVar`, so nothing outside the
server's task has an event and every check is a no-op for ``depictio ingest``.
A helper thread inherits it only when started with :func:`in_current_context`.
"""

from __future__ import annotations

import contextlib
import contextvars
import threading
from collections.abc import Callable, Iterator
from typing import Any, TypeVar

T = TypeVar("T")

_ABORT: contextvars.ContextVar[threading.Event | None] = contextvars.ContextVar(
    "depictio_ingestion_abort", default=None
)


class IngestionAborted(Exception):
    """The server stopped waiting for this step: it must not change anything more."""


@contextlib.contextmanager
def abort_scope(event: threading.Event) -> Iterator[None]:
    """Make ``event`` the abort signal of the code run inside the block."""
    token = _ABORT.set(event)
    try:
        yield
    finally:
        _ABORT.reset(token)


def raise_if_aborted(what: str = "this step") -> None:
    """Raise :class:`IngestionAborted` when the surrounding step was given up on."""
    event = _ABORT.get()
    if event is not None and event.is_set():
        raise IngestionAborted(f"{what} was abandoned by the server: nothing more is written")


def in_current_context(func: Callable[..., T]) -> Callable[..., T]:
    """Wrap ``func`` to run in a copy of the caller's context, for a pool thread."""
    context = contextvars.copy_context()

    def run(*args: Any, **kwargs: Any) -> T:
        # One Context cannot be entered twice at once: a pool runs ``func``
        # concurrently, so each call gets its own copy.
        return context.copy().run(func, *args, **kwargs)

    return run
