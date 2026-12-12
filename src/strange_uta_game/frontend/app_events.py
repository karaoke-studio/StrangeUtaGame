"""Optional event dispatch shared with an embedding application."""

from collections.abc import Callable, Iterable

from PyQt6.QtCore import QEvent, QObject
from PyQt6.QtWidgets import QApplication

Subscriber = Callable[[Iterable[QEvent.Type], Callable[[QObject, QEvent], object]], None]


def set_event_subscriber(app: QApplication, subscribe: Subscriber) -> None:
    """Opt in before initializing the UI. The host removes destroyed receivers."""
    app._sug_event_subscriber = subscribe


def observe_app_events(app: QApplication, observer: QObject, events: Iterable[QEvent.Type]) -> None:
    """Only for observers that never consume events. Standalone uses Qt directly."""
    subscribe = getattr(app, "_sug_event_subscriber", None)
    if subscribe is None:
        app.installEventFilter(observer)
    else:
        subscribe(events, observer.eventFilter)
