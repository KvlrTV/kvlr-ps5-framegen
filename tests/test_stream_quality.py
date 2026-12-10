"""Advice about chiaki-ng's own stream settings (framegen/streamquality.py): its codec and size when the stream
starts, a bitrate held down by chiaki-ng's Bitrate setting, and how the advice reaches the video window.
CPU only: no PS5, no GPU, no window."""
import sys
import time
from types import SimpleNamespace

import pytest

from framegen import pipeline as pl
from framegen import streamquality as sq
from framegen.io import GLWindowSink
from framegen.settings import Settings
from test_game_rate import _game, _pipeline  # a pipeline with a stand-in interpolator, and a stand-in game

FPS = 60


def _stream(mbps, seconds, watch=None, t0=1000.0, burst=None):
    """Feeds `watch` a 60 fps stream at `mbps` for `seconds`; burst=(start_s, end_s, mbps) makes a busy stretch.
    Returns the times add() said the stream is capped."""
    watch = watch if watch is not None else sq.BitrateWatch()
    said = []
    for i in range(int(seconds * FPS)):
        t = i / FPS
        rate = burst[2] if burst is not None and burst[0] <= t < burst[1] else mbps
        if watch.add(t0 + t, int(rate * 1e6 / 8 / FPS)):
            said.append(t)
    return said


# ------------------------------------------------------------------------------------------------ the messages
@pytest.mark.parametrize("codec, w, h", [(1, 1920, 1080), (2, 1920, 1080)])
def test_h265_at_1080p_needs_nothing(codec, w, h):
    assert sq.start_note(codec, w, h) == ""


def test_h264_at_1080p_asks_for_h265():
    note = sq.start_note(0, 1920, 1080)
    assert "H.264" in note and "set Codec to H.265" in note and "Resolution" not in note
    assert "end the stream and connect again" in note


def test_a_small_stream_asks_for_1080p_and_warns_that_it_resets_the_bitrate():
    note = sq.start_note(0, 640, 360)
    assert "640x360" in note and "Resolution to 1080p and Codec to H.265" in note
    assert "resets Bitrate to automatic" in note
    hevc = sq.start_note(1, 1280, 720)
    assert "1280x720" in hevc and "Resolution to 1080p." in hevc and "Codec" not in hevc


def test_the_messages_fit_the_window():
    """The window's font is ASCII only, and a message is a line of text per line, so none may be long."""
    for note in (sq.start_note(0, 1920, 1080), sq.start_note(0, 640, 360), sq.start_note(1, 1280, 720),
                 sq.BITRATE_NOTE):
        assert note.isascii()
        assert max(len(line) for line in note.split("\n")) <= 105
        assert "\n" not in sq.one_line(note)


# ------------------------------------------------------------------------------------------------ the bitrate
def test_a_stream_capped_at_15_mbps_is_told_once_after_3_minutes():
    """chiaki-ng's automatic bitrate at 1080p: the PS5 never sends more than 15 Mbps."""
    watch = sq.BitrateWatch()
    said = _stream(15, 240, watch)
    assert len(said) == 1 and sq.WATCH_S <= said[0] < sq.WATCH_S + 0.1
    assert watch.summary().startswith("typically 15.0 Mbps, busiest 5 s 15.")  # (a frame more at a window's edge)


def test_a_stream_that_gets_past_20_mbps_once_is_never_told():
    """The PS5 only sends what each scene needs: mostly quiet, with one busy 10 s, as a stream set to 100 Mbps."""
    assert _stream(6, 300, burst=(150, 160, 40)) == []


def test_nothing_is_said_before_3_minutes():
    assert _stream(2, sq.WATCH_S - 1) == []


def test_a_busy_stretch_has_to_last_the_whole_window():
    """One big keyframe isn't a busy stretch: a 0.2 s spike at 60 Mbps is still a low 5 s."""
    watch = sq.BitrateWatch()
    said = _stream(8, 200, watch, burst=(60, 60.2, 60))
    assert len(said) == 1 and watch.best < 20e6


def test_a_new_watch_has_no_summary():
    assert sq.BitrateWatch().summary() == ""
    watch = sq.BitrateWatch()
    _stream(10, 3, watch)  # less than one window
    assert watch.summary() == ""


# ------------------------------------------------------------------------------------------------ the window
def _window():
    """The parts of GLWindowSink that show messages, without a window."""
    w = SimpleNamespace(_notes=[], _note_now=None, _toast_text="", _toast_until=0.0)
    w.toast = lambda text, seconds=2.0: GLWindowSink.toast(w, text, seconds)
    w.note = lambda text, seconds=12.0: GLWindowSink.note(w, text, seconds)
    w.next_note = lambda: GLWindowSink._next_note(w)
    return w


def test_a_note_waits_for_the_message_showing():
    w = _window()
    w.toast("M: menu    F: fullscreen    Esc: quit", 8.0)
    w.note("chiaki-ng is streaming H.264", 12.0)
    w.next_note()
    assert w._toast_text.startswith("M: menu")  # still the keys
    w._toast_until = 0.0  # the keys' 8 s are up
    w.next_note()
    assert w._toast_text == "chiaki-ng is streaming H.264" and w._toast_until > time.perf_counter() + 11
    assert w._notes == []


def test_a_note_cut_short_comes_back_after_the_other_message():
    w = _window()
    w.note("chiaki-ng is streaming H.264", 12.0)
    w.next_note()
    w.toast("Game at 60 fps: no gaps to fill", 8.0)  # the pipeline's own advice, over the note
    assert w._toast_text.startswith("Game at 60") and w._notes == [("chiaki-ng is streaming H.264", 12.0)]
    w._toast_until = 0.0
    w.next_note()
    assert w._toast_text == "chiaki-ng is streaming H.264"
    w._toast_until = 0.0  # it ran its course: nothing comes back
    w.toast("Fill the screen: Fit", 2.0)
    assert w._notes == []


# ------------------------------------------------------------------------------------------------ the pipeline
class _NoteSink:
    gpu = False

    def __init__(self):
        self.toasts, self.notes = [], []

    def write(self, frame, text=None):
        pass

    def toast(self, text, seconds=2.0):
        self.toasts.append(text)

    def note(self, text, seconds=12.0):
        self.notes.append((text, seconds))


class _ChiakiNotes:
    """chiaki-ng as the pipeline sees it, with advice about its stream waiting."""

    def __init__(self, notes):
        self.notes = list(notes)

    def can_press(self):
        return False

    def can_delay_audio(self):
        return False

    def take_notes(self):
        out, self.notes = self.notes, []
        return out


def test_the_pipeline_puts_the_sources_notes_on_the_window_once():
    remote = _ChiakiNotes([sq.start_note(0, 640, 360)])
    sink = _NoteSink()
    _pipeline().run(_game(lambda i: i % 2 == 0, n=400), sink, label="RIFE", settings=Settings({"hz": 60}),
                    remote=remote)
    assert sink.notes == [(sq.start_note(0, 640, 360), pl.NOTE_S)]


# ------------------------------------------------------------------------------------------------ chiaki-ng
@pytest.mark.skipif(sys.platform not in ("win32", "darwin") and not sys.platform.startswith("linux"),
                    reason="the frame tap is Windows, Linux and macOS only")
@pytest.mark.parametrize("app", [False, True])
def test_chiaki_ngs_stream_header_gives_the_note_and_another_apps_doesnt(app, capsys):
    from framegen.chiaki_tap import ChiakiSource, FrameTap
    from framegen.tapsys import unlink
    name = "Local\\chiaki-ft-quality-test"  # with "-audio", within macOS's 31 characters
    writer = FrameTap(name, name + "-frame")
    try:
        writer.begin(0, 640, 360, 60)  # H.264 at 360p, as chiaki-ng was set on 28 Nov
        writer.push(b"\x00\x00\x01\x41p-slice")  # not a codec header, so nothing is saved to disk
        src = ChiakiSource("sw", wait_s=2.0, tap_name=name, app=app)
        t_end = time.perf_counter() + 2.0
        notes = []
        while not notes and time.perf_counter() < t_end and not app:
            notes = src.take_notes()
            time.sleep(0.02)
        if app:
            time.sleep(0.3)
            notes = src.take_notes()
        src.close()
        if app:
            assert notes == []
        else:
            assert notes == [sq.start_note(0, 640, 360)] and src.take_notes() == []
            assert "[chiaki] chiaki-ng is streaming H.264 at 640x360" in capsys.readouterr().out  # in the log too
    finally:
        writer.close()
        unlink(name)
        unlink(name + "-audio")
