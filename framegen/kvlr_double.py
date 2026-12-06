"""KVLR edition: Frame timing "2x" (setting "frame_timing"): exactly one AI frame between each two real ones, spaced by
the game's own timing, instead of an even 60 fps.

For a game at a steady 30 fps the two are the same: AI, real, AI, real, 16.7 ms apart. They differ when it dips. The
even 60 (Dip smoothing) draws a frame for every 60 Hz tick, nearly all of them AI frames, and waits up to 3 ticks for
a late game frame. 2x puts one AI frame halfway through each gap, however long: a game at 24 fps shows 48, half of
them real, and the wait is half the gap. Fewer frames and less even, but more real ones and less delay. Frames go out
between 60 Hz ticks, so it wants a G-Sync / FreeSync screen or a high refresh rate.

How: every frame has a content time (a real frame: the capture beat it arrived on; an AI frame: halfway between its
two) and is shown `lead` seconds after it. The AI frame can't be ready before its second real frame has arrived and
the model has run, so lead follows the most that recent frames needed (the second most, so a single dip doesn't move
everything). A frame ready after its time goes out at once.

Only at 60 fps output and while the game runs at about 36 fps or less; above that (60 fps menus) the usual modes take
over. Hooks (marked KVLR): framegen/pipeline.py; key T in framegen/io.py.
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass

from .kvlr_pace import PERIOD, SPIN, Pacer

ON_FPS, OFF_FPS = 36, 40  # the game's rate at or under which 2x switches on, and over which it switches off
MARGIN = 0.001
MAX_LEAD = 3.0 * PERIOD  # a 4-tick hold (half of it: 2 ticks) and a slow AI frame
PAUSE = 5.5 * PERIOD  # a longer gap is a pause or a load: it doesn't count towards lead
MIN_GAP = 0.4 * PERIOD  # frames are never closer than this on screen (6.7 ms: a 144 Hz refresh, nearly)
REPEAT = 3.0 * PERIOD  # nothing to show for this long: the last picture again, so the window keeps answering


@dataclass
class Item:
    frame: object
    due: float
    real: bool
    t_arrival: float


class Doubler:
    def __init__(self, clock=time.perf_counter, sleep=time.sleep) -> None:
        self.clock, self.sleep = clock, sleep
        self._pll = Pacer(clock, sleep)  # its lock(): the capture's beat, smoothed
        self.beat = 0.0
        self.prev: float | None = None  # the last real frame's content time
        self.lead = 0.0
        self.queue: deque[Item] = deque()
        self.waited = 0.0  # seconds spent waiting for a frame's time since it was last cleared (not work)
        self._needs: deque = deque(maxlen=45)  # about 1.5 s of game frames
        self._work: deque = deque(maxlen=30)
        self._last_due = self._last_shown = clock()
        self.last = None  # the last frame shown
        self.window = [clock(), 0, 0, 0]  # the log's minute: start, real, AI, late

    def tick(self, t_arrival: float) -> None:
        """A capture frame arrived (new or a repeat)."""
        self.beat = self._pll.lock(t_arrival)

    def wants_mid(self) -> bool:
        """Whether the new frame just in gets an AI frame before it: not right after another one (over 30 fps)."""
        return self.prev is not None and self.beat - self.prev > 1.5 * PERIOD

    def before_work(self, t0: float) -> float:
        """Until when frames already waiting go out before the AI frame is made: those whose time comes in the first
        half of the work (later ones are closer to on time after it)."""
        w = sorted(self._work)
        return t0 + (0.5 * w[len(w) // 2] if w else 0.0)

    def add(self, real, t_arrival: float, mid=None, work: float = 0.0) -> None:
        """A new real frame, and the AI frame between the last one and it (None: skipped, or a cut)."""
        now, c = self.clock(), self.beat
        gap = c - self.prev if self.prev is not None else 0.0
        c_mid = c - 0.5 * min(gap, PAUSE)
        if mid is not None:
            self._work.append(work)
        if gap and gap < PAUSE:
            self._needs.append(now - (c_mid if mid is not None else c))
        n = sorted(self._needs)
        want = min(MAX_LEAD, max(0.0, (n[-2] if len(n) > 1 else n[0] if n else now - c) + MARGIN))
        self.lead = want if want > self.lead else self.lead + 0.05 * (want - self.lead)  # up at once, down slowly
        if mid is not None:
            self._put(Item(mid, c_mid + self.lead, False, t_arrival), now)
        self._put(Item(real, c + self.lead, True, t_arrival), now)
        self.prev = c

    def _put(self, item: Item, now: float) -> None:
        if item.due < now - 0.002:
            self.window[3] += 1
        item.due = max(item.due, self._last_due + MIN_GAP)
        self._last_due = max(item.due, now)
        self.queue.append(item)

    def flush(self, until: float, show) -> None:
        """Shows, each at its time, the frames due by `until`. show(frame, item or None for a repeat)."""
        while self.queue and self.queue[0].due <= until:
            item = self.queue.popleft()
            t = self.clock()
            if item.due - t > SPIN:
                self.sleep(item.due - t - SPIN)
            while self.clock() < item.due:
                pass
            self.waited += max(0.0, self.clock() - t)
            self._show(item.frame, item, show)

    def end_tick(self, show) -> None:
        """Everything due before the next capture frame; what's left is kept safe from the interpolator, which draws
        every AI frame into the same memory."""
        self.flush(self.beat + PERIOD, show)
        if not self.queue and self.last is not None and self.clock() - self._last_shown > REPEAT:
            self._show(self.last, None, show)
        for item in self.queue:
            if not item.real and item.t_arrival >= 0:
                item.frame = item.frame.clone() if hasattr(item.frame, "clone") else item.frame.copy()
                item.t_arrival = -1.0  # copied (an AI frame's arrival isn't used)

    def _show(self, frame, item, show) -> None:
        show(frame, item)
        self._last_shown = self.clock()
        if item is None:
            return
        if item.real:
            self.last = frame
        w = self.window
        w[1 if item.real else 2] += 1
        if self._last_shown - w[0] >= 60.0:
            print(f"[2x] last minute: {w[1]} real and {w[2]} AI frames shown, {w[3]} ready late (shown at once), "
                  f"now {1000 * self.lead:.0f} ms behind the game")
            self.window = [self._last_shown, 0, 0, 0]


def wanted(settings, hz: int, on: bool, fps: float | None) -> bool:
    """Whether 2x should run now. on: it's running already (it switches off a little higher than on)."""
    return (settings is not None and getattr(settings, "frame_timing", "even") == "double" and hz == 60
            and fps is not None and fps <= (OFF_FPS if on else ON_FPS))
