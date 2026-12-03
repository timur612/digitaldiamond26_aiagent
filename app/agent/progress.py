from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4


_listener = ContextVar("agent_progress_listener", default=None)


@contextmanager
def report_to(listener):
    token = _listener.set(listener)
    try:
        yield
    finally:
        _listener.reset(token)


def has_listener():
    return _listener.get() is not None


def report(event):
    if listener := _listener.get():
        listener(event)


def preview(text: str):
    report({"type": "preview", "text": text})


@contextmanager
def report_search():
    if not has_listener():
        yield
        return
    search_id = uuid4().hex
    report({"type": "search", "id": search_id, "active": True})
    try:
        yield
    finally:
        report({"type": "search", "id": search_id, "active": False})
