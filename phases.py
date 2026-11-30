"""The phases of a save and how the progress bar is shared among them. (No Qt.)

Reading the tracks, preparing the job (on a DVD with subtitles the VOB files are read once to find the jumps of the time stamps), reading the subtitles and writing the
file take minutes when the files are on a network drive, and for a long time nothing moves. So every phase gets an estimate of its duration (from the sizes of the files and
the measured reading speed), the bar is divided in proportion to them, and the phases that have no events of their own (the first ones) advance with the time that has passed.
The last one, the writing, advances with the pictures that ffmpeg has made, as before.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Tuple

PROBE_BYTES = 5e6                 # ffprobe looks at this much of a file (its defaults); in DVD mode at 100 MB (dvd.PROBE_ARGS)
PROBE_BYTES_DVD = 100e6
PER_FILE = 0.3                    # seconds that every file needs besides reading (starting ffprobe, opening the file)
SUBTITLES_DVD = 10.0              # seconds: on a DVD the subtitles come from the list of the pieces that is read while the picture starts (measured: 8 s)
DECODE_RATIO = 12.0               # seconds of film that are read and decoded per second when ffmpeg has to run through the film up to a cut (DVD mode: no -ss); the first guess, then the last one is the guide
SEEK_SECONDS = 3.0                # a jump with -ss to a cut and the few seconds before it
DEFAULT_RATIO = 6.0               # seconds of film that are written per second (measured: 7x for DVD to MP4 at 720x428); the first guess, then the last save is the guide


@dataclass
class Step:
    percent: float                # the bar, 0 to 100
    remaining: Optional[float]    # seconds until the end of the whole job, None if not known
    late: bool = False            # the phase takes longer than estimated: the remaining time is not shown


class PhasePlan:
    """[(key, estimated seconds)] in the order of the phases."""

    def __init__(self, phases: List[Tuple[str, float]]):
        self.phases = [(key, max(0.0, float(seconds))) for key, seconds in phases]

    def seconds(self, key: str) -> float:
        return dict(self.phases).get(key, 0.0)

    def set(self, key: str, seconds: float) -> None:
        self.phases = [(k, max(0.0, float(seconds)) if k == key else s) for k, s in self.phases]

    @property
    def total(self) -> float:
        return sum(s for _, s in self.phases)

    def before(self, key: str) -> float:
        total = 0.0
        for k, s in self.phases:
            if k == key:
                break
            total += s
        return total

    def after(self, key: str) -> float:
        return max(0.0, self.total - self.before(key) - self.seconds(key))

    def percent_at(self, key: str, fraction: float = 0.0) -> float:
        """The bar when the phase `key` has got as far as `fraction` (0 to 1)."""
        if self.total <= 0:
            return 0.0
        return 100.0 * (self.before(key) + self.seconds(key) * min(max(fraction, 0.0), 1.0)) / self.total

    def timed(self, key: str, elapsed: float) -> Step:
        """A phase that advances with the time: the share of the estimate that has passed; beyond the estimate the bar creeps towards the end of the phase, but never reaches it."""
        seconds = self.seconds(key)
        if seconds <= 0:
            return Step(self.percent_at(key, 0.0), self.after(key) or None)
        part = elapsed / seconds
        late = part >= 1.0
        if part > 0.9:
            part = 0.9 + 0.09 * (1.0 - math.exp(-(part - 0.9) * 5.0))
        return Step(self.percent_at(key, part), None if late else max(0.0, seconds - elapsed) + self.after(key), late)

    def driven(self, key: str, fraction: float, eta: Optional[float] = None) -> Step:
        """A phase whose progress is known (the pictures written): eta = what ffmpeg says is left, otherwise what the estimate leaves."""
        fraction = min(max(fraction, 0.0), 1.0)
        left = eta if eta is not None else self.seconds(key) * (1.0 - fraction)
        return Step(self.percent_at(key, fraction), left + self.after(key))


def tracks_seconds(sizes: List[int], speed: float, dvd: bool) -> float:
    """Reading the tracks: ffprobe reads the beginning of every file."""
    probe = PROBE_BYTES_DVD if dvd else PROBE_BYTES
    return sum(min(size, probe) / speed + PER_FILE for size in sizes)


def prepare_seconds(sizes: List[int], speed: float, scans: bool) -> float:
    """Preparing the job: on a DVD with subtitles every VOB file is read once (the scan for the jumps of the time stamps); otherwise ffprobe looks at the beginning of the files."""
    if scans:
        return sum(sizes) / speed + 2.0
    return sum(min(size, PROBE_BYTES) / speed + PER_FILE for size in sizes) + 1.0


def subtitle_seconds(sizes: List[int], speed: float, dvd: bool) -> float:
    """Reading the subtitles: ffmpeg reads the whole recording before the first picture (a recording with few subtitle events); on a DVD that was done by the scan before."""
    return SUBTITLES_DVD if dvd else sum(sizes) / speed


def saving_seconds(film_seconds: float, ratio: Optional[float] = None) -> float:
    """Writing the file: the length of the film divided by how many seconds of it are written per second (the last save of this session, else a typical value)."""
    return film_seconds / (ratio if ratio and ratio > 0 else DEFAULT_RATIO)


def step_text(label: str, step: Step, format_duration) -> str:
    """'Saving to target output file...  37.2 %   remaining 3:25'."""
    text = f"{label}...  {step.percent:.1f} %"
    if step.remaining is not None and not step.late:
        text += f"   remaining {format_duration(step.remaining)}"
    return text
