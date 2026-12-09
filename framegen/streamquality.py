"""Whether chiaki-ng's stream is as good as the PS5 can send, and what to change in chiaki-ng when it isn't.

SmoovPlay can only work with the picture chiaki-ng gets, and chiaki-ng's Stream settings decide that: its codec,
resolution and bitrate. Two of them are easy to lose without noticing:

- Codec: H.265 gets a sharper picture than H.264 out of the same bitrate, and a PS5 sends either.
- Bitrate: the most the PS5 may send. Automatic is 15 Mbps at 1080p, and chiaki-ng puts it back to automatic
  whenever its Resolution is changed. The PS5 only sends what each scene needs, so quiet stretches are small
  anyway: a low cap shows as a stream whose busiest WINDOW_S seconds never get past LOW_MBPS. Measured on one PC
  set to 100 Mbps, 1080p H.265 got past 20 Mbps within 5-145 s in every session (6, up to 2 h 15 min). At
  automatic, H.264, it never did in 4 minutes (busiest 9.7 Mbps), and the picture was blurry and blocky.

The messages go in the log and, through ChiakiSource.take_notes, on the video window (GLWindowSink.note). They're
plain ASCII, as the window's font has nothing else, and split into lines that fit beside the picture.
"""
from __future__ import annotations

from collections import deque

WINDOW_S = 5.0     # the stretch the busiest rate is measured over
WATCH_S = 180.0    # how long a stream is watched before a low cap is reported
LOW_MBPS = 20.0    # a stream whose busiest stretch stays under this is capped (automatic is 15 at 1080p)
FULL_HD = 1920 * 1080
H264 = 0           # ChiakiCodec: H264, H265, H265_HDR

RECONNECT = "Then end the stream and connect again."
BITRATE_NOTE = (f"chiaki-ng's stream hasn't gone past {LOW_MBPS:g} Mbps in {WATCH_S / 60:g} minutes, so busy scenes "
                "look blocky.\n"
                "In chiaki-ng's Stream settings, set Bitrate higher, such as 50000 on a wired network.\n"
                + RECONNECT + " Automatic is 15 Mbps at 1080p.")


def start_note(codec: int, width: int, height: int) -> str:
    """What to change in chiaki-ng for a sharper stream, or "" when its codec and size are already the best."""
    h264, small = codec == H264, width * height < FULL_HD
    if not small:
        return ("chiaki-ng is streaming H.264: H.265 looks sharper at the same bitrate.\n"
                "In chiaki-ng's Stream settings, set Codec to H.265. " + RECONNECT) if h264 else ""
    return (f"chiaki-ng is streaming {'H.264 ' if h264 else ''}at {width}x{height}, so the picture is soft.\n"
            "In chiaki-ng's Stream settings, set Resolution to 1080p" + (" and Codec to H.265" if h264 else "") + ".\n"
            "Changing Resolution resets Bitrate to automatic, so set that too. " + RECONNECT)


def one_line(note: str) -> str:
    """A note as one line, for the log."""
    return note.replace("\n", " ")


class BitrateWatch:
    """How much of chiaki-ng's stream gets through: add() each compressed frame as it arrives."""

    def __init__(self, window_s: float = WINDOW_S, watch_s: float = WATCH_S, low_mbps: float = LOW_MBPS) -> None:
        self.window_s, self.watch_s, self.low = window_s, watch_s, low_mbps * 1e6
        self.t0: float | None = None
        self.best = 0.0                 # bits a second over the busiest window so far
        self._win: deque = deque()      # (arrival, bytes) of the frames in the last window_s
        self._in = 0                    # their bytes
        self.rates: list[float] = []    # bits a second in each window_s since the start that had frames
        self._k, self._k_bytes = 0, 0   # the window being counted, and its bytes so far
        self.told = False

    def add(self, t: float, nbytes: int) -> bool:
        """One frame of nbytes arriving at t (seconds). True once: when watch_s has gone by and the stream's
        busiest window_s is still under low_mbps."""
        if self.t0 is None:
            self.t0 = t
        self._win.append((t, nbytes))
        self._in += nbytes
        while self._win[0][0] <= t - self.window_s:
            self._in -= self._win.popleft()[1]
        if t - self.t0 >= self.window_s:  # a whole window: a part one would say less than the stream carries
            self.best = max(self.best, self._in * 8 / self.window_s)
        k = int((t - self.t0) // self.window_s)
        if k != self._k:
            self.rates.append(self._k_bytes * 8 / self.window_s)
            self._k, self._k_bytes = k, 0
        self._k_bytes += nbytes
        if not self.told and t - self.t0 >= self.watch_s and self.best < self.low:
            self.told = True
            return True
        return False

    def summary(self) -> str:
        """For the log at the end: "typically 12.3 Mbps, busiest 5 s 41.0 Mbps", or "" before a whole window."""
        if not self.rates:
            return ""
        typical = sorted(self.rates)[len(self.rates) // 2]
        return f"typically {typical / 1e6:.1f} Mbps, busiest {self.window_s:g} s {self.best / 1e6:.1f} Mbps"
