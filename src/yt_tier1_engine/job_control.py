"""Cooperative control of the current dashboard worker, isolated from CLI runs."""
from contextvars import ContextVar
from typing import Callable


class Stopped(Exception):
    """An operator requested a stop at a safe boundary."""


current: ContextVar[Callable | None] = ContextVar("dashboard_job", default=None)


def checkpoint(*, waiting=False, **details):
    callback = current.get()
    if callback:
        callback(waiting=waiting, **details)
