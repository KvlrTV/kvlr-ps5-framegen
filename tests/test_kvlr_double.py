"""KVLR: Frame timing 2x (framegen/kvlr_double.py): one AI frame halfway between each two real ones."""
import random
import statistics
import time

import pytest
import torch

from framegen.io import Tick
from framegen.kvlr_double import PERIOD, Doubler, wanted
from framegen.settings import Settings
from test_dips import _Interp, _pipeline, _Sink


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 1e-6
        return self.t

    def sleep(self, s):
        self.t += s


def play(holds, work):
    """A game whose frames stay up `holds` ticks each; an AI frame takes `work` s. Returns [(shown at, content time,
    real)], in ticks."""
    rnd, c = random.Random(2), Clock()
    d, out, n = Doubler(c, c.sleep), [], 0

    def show(frame, item):
        if item is not None:
            out.append((c.t / PERIOD, float(frame), item.real))

    def run(is_new, prev):
        arrival = n * PERIOD + rnd.uniform(0, 0.001)
        c.t = max(c.t, arrival)
        t0 = c.t
        d.tick(arrival)
        c.t += 0.001
        if is_new:
            mid = None
            if d.wants_mid() and t0 - arrival < 0.6 * PERIOD:
                d.flush(d.before_work(t0), show)
                c.t += work
                mid = torch.tensor((prev + n) / 2)
            d.add(torch.tensor(float(n)), arrival, mid, work)
        d.end_tick(show)
    prev = 0
    for h in holds:
        for k in range(h):
            run(k == 0, prev)
            if k == 0:
                prev = n
            n += 1
    return out


def _check_order(out):
    assert all(b[1] > a[1] for a, b in zip(out, out[1:]))  # never a step back, never a repeat


@pytest.mark.parametrize("hold", [2, 3, 4])
@pytest.mark.parametrize("work", [0.004, 0.012])
def test_one_ai_frame_halfway_through_each_gap(hold, work):
    out = play([hold] * 200, work)[40:-4]
    _check_order(out)
    assert [r for *_, r in out] == [out[0][2] ^ (i % 2 == 1) for i in range(len(out))]  # AI, real, AI, real...
    gaps = [b[0] - a[0] for a, b in zip(out, out[1:])]
    assert statistics.mean(gaps) == pytest.approx(hold / 2, rel=0.01)
    assert statistics.pstdev(gaps) < 0.08


def test_a_dipping_game_keeps_its_own_timing():
    rnd = random.Random(3)
    out = play([rnd.choice((2, 2, 3)) for _ in range(600)], 0.012)[80:-4]
    _check_order(out)
    lag = [t - c for t, c, _ in out]  # how far the screen is behind the game: steady, so motion runs at true speed
    assert statistics.pstdev(lag) < 0.2
    assert statistics.mean(lag) < 2.6  # (Dip smoothing: 2 ticks of waiting on top of the AI frame's time)


def test_a_lone_hitch_does_not_add_delay():
    out = play([2] * 100 + [4] + [2] * 20, 0.008)
    _check_order(out)
    lag = [t - c for t, c, _ in out]
    assert lag[-2] - lag[150] < 0.1


def test_only_for_30_fps_games_at_60_output():
    st = Settings({"frame_timing": "double"})
    assert wanted(st, 60, False, 30) and wanted(st, 60, True, 38)
    assert not wanted(st, 60, False, 38) and not wanted(st, 60, True, 60)
    assert not wanted(st, 120, False, 30) and not wanted(Settings(), 60, False, 30) and not wanted(st, 60, False, None)


def test_in_the_pipeline_and_switched_off_while_playing():
    rnd, holds = random.Random(4), []
    while sum(holds) < 300:
        holds.append(rnd.choice((2, 2, 3)))
    s = Settings({"frame_timing": "double", "overlay": False, "even_dips": True, "steady_pace": False})

    def game():
        n, start = 0, time.perf_counter()
        for h in holds:
            for k in range(h):
                due = start + (n + 1) * PERIOD
                time.sleep(max(0.0, due - time.perf_counter()))
                if n == 240:
                    s.set("frame_timing", "even")
                yield Tick(torch.full((8, 8, 3), float(n - k)), time.perf_counter(), n, new_hint=(k == 0))
                n += 1
    sink = _Sink()
    st = _pipeline(_Interp()).run(game(), sink, label="RIFE", settings=s)
    assert st.exit == "end"
    assert sum(b < a - 1e-6 for a, b in zip(sink.shown, sink.shown[1:])) <= 1  # (at most where it switched off)
    assert len(sink.shown) < 285  # 2x: fewer frames than ticks while the game dips
    assert st.real_delay_ms and statistics.median(st.real_delay_ms) < 60
