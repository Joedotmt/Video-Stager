"""Animate widget views on the window's native update cycle."""
from time import perf_counter

from PySide6.QtCore import QEasingCurve, QEvent, QObject, Signal


class ViewMotion(QObject):
    """Request frames only while moving. Slow paints skip ahead in elapsed time."""

    changed = Signal(float)

    def __init__(self, widget, easing):
        super().__init__(widget)
        self.curve = QEasingCurve(easing)
        self.active = False

    def start(self, duration_ms):
        self.duration = duration_ms / 1000
        # A burst of wheel events can arrive faster than the screen refreshes.
        # Retarget from the last drawn pose, leaving the pending frame in place.
        if self.active:
            self.start_time = self.last_frame
            return
        window = self.parent().window().windowHandle()
        if window is None:
            self.changed.emit(1.0)
            return
        self.active = True
        self.start_time = self.last_frame = perf_counter()
        self.interval = 1 / (window.screen().refreshRate() or 60)
        self.next_frame = self.start_time - self.interval / 2
        window.installEventFilter(self)
        window.requestUpdate()

    def stop(self):
        if self.active:
            self.active = False
            window = self.parent().window().windowHandle()
            if window is not None:
                window.removeEventFilter(self)

    def finish(self):
        if self.active:
            self.stop()
            self.changed.emit(1.0)

    def eventFilter(self, obj, event):
        if event.type() != QEvent.UpdateRequest or not self.active:
            return False
        now = perf_counter()
        elapsed = now - self.start_time
        if elapsed >= self.duration:
            self.finish()
        elif now >= self.next_frame:
            # Some Qt backends send updates every 5 ms without a compositor
            # clock. Coalesce those requests to the display's refresh rate.
            self.next_frame = max(self.next_frame + self.interval, now + self.interval / 3)
            self.last_frame = now
            self.changed.emit(self.curve.valueForProgress(elapsed / self.duration))
        if self.active:
            obj.requestUpdate()
        return False
