"""Profile (target file) and options: checking of values, defaults and calculations.

Pure logic without a user interface so that it can be tested. The profile describes the output file (picture size, frame rate,
bit rates, audio format), the options control the behaviour of the program (crop, search, audio track, ...).
"""
from __future__ import annotations

import re
from typing import Iterable, Optional

from cutlist import Segment

PROFILE_KEYS = ("description", "scale", "sws_flags", "pad", "fps", "bv", "acodec_in", "acodec_out", "ar", "ba")
REQUIRED_PROFILE_KEYS = ("scale", "sws_flags", "fps", "bv", "acodec_in", "acodec_out", "ar", "ba")

# suggestions for the selection fields in the edit dialog (VB6 only had the frame rates)
PRESETS = {
    "fps": ["23.976", "24.000", "24.975", "25.000", "29.970", "30.000"],
    "sws_flags": ["lanczos", "bicubic", "bilinear", "spline", "neighbor", "area"],
    "ar": ["44100", "48000"],
    "acodec_in": ["mp2", "ac3", "aac", "mp3", "eac3", "dts"],
    "acodec_out": ["aac", "ac3", "mp3"],
    "pad": ["off", "on"],
    "multitrack": ["dvd", "on", "off"],
    "player": ["memory", "embed"],
    "dialog_style": ["tabs", "list"],
    "file_dialog": ["qt", "native"],
    "cutpoint_filters": ["on", "off"],
    "restore_backup": ["on", "off"],
    "copy_mode_notice": ["on", "off"],
    "update_check": ["on", "off"],
    "paused_preview": ["vlc", "ffmpeg"],
    "search_pictures": ["on", "off"],
}


def onoff(value: str) -> str:
    """"on" / "off" for the values of an on/off parameter, also the old True / False (old INI files and jobs); anything else stays as it is."""
    v = str(value).strip()
    return {"true": "on", "on": "on", "false": "off", "off": "off"}.get(v.lower(), v)


def is_on(value: str) -> bool:
    return onoff(value) == "on"


def ordered_profile(p: dict) -> dict:
    """Profile with `pad` (on/off, default off) in the order of PROFILE_KEYS; unknown keys follow at the end."""
    q = {"pad": "off", **p}
    q["pad"] = onoff(q["pad"])
    ordered = {k: q[k] for k in PROFILE_KEYS if k in q}
    ordered.update({k: v for k, v in q.items() if k not in ordered})
    return ordered


def validate_profile(p: dict) -> list[str]:
    """List of understandable error messages; empty = OK."""
    errors = []
    if "pad" in p and p["pad"] not in ("on", "off"):
        errors.append('"pad" must be on or off.')
    for key in REQUIRED_PROFILE_KEYS:
        if not p.get(key, "").strip():
            errors.append(f'"{key}" must not be empty.')
    scale = p.get("scale", "")
    m = re.fullmatch(r"(\d+):(\d+)", scale)
    if scale and not m:
        errors.append('"scale" must have the format width:height, for example 720:576.')
    elif m and (int(m.group(1)) % 2 or int(m.group(2)) % 2 or 0 in (int(m.group(1)), int(m.group(2)))):
        errors.append('"scale": width and height must be even numbers greater than zero (required by the video encoder).')
    if p.get("fps") and (not re.fullmatch(r"\d{2}\.\d{3}", p["fps"]) or float(p["fps"]) <= 0):
        errors.append('"fps" must have exactly the format ##.### (for example 25.000 or 29.970).')
    for key in ("bv", "ba"):
        if p.get(key) and not re.fullmatch(r"[1-9]\d*k", p[key]):
            errors.append(f'"{key}" must be a number followed by "k" (for example 3072k).')
    if p.get("ar") and not re.fullmatch(r"[1-9]\d{3,5}", p["ar"]):
        errors.append('"ar" must be a sampling rate such as 44100 or 48000.')
    return errors


def _int(value: str) -> Optional[int]:
    return int(value) if re.fullmatch(r"\d+", value or "") else None


def _float(value: str) -> Optional[float]:
    return float(value) if re.fullmatch(r"\d+(\.\d+)?", value or "") else None


# options that no longer appear in the dialog:
REMOVED_OPTIONS = {"focus", "pad", "logo_fill", "fill_sigma", "mask_fill", "mask_grow", "logo_rewind", "multilanguage", "subtitle", "avidemux", "cutpoint_avidemux", "ui_scale"}   # avidemux, cutpoint_avidemux: Avidemux was replaced by the viewer of the program; focus: no effect; pad: now belongs to the profile;
                                                                                         # logo_fill ... mask_grow: tried for the logo mask and dropped again; logo_rewind: the rewinding after a logo search was removed
# options that were renamed (old name -> new name); the value moves at the start (old INI files):
def multitrack_from_old(options: dict) -> bool:
    """Did an old INI file or job have `multilanguage` = True or a `subtitle` other than 0 (both are replaced by the option multitrack)?"""
    return options.get("multilanguage") == "True" or options.get("subtitle", "0") not in ("0", "")


RENAMED_OPTIONS = {"overlap": "dedup", "border_tol": "tolerance"}      # "Overlap segments" is "Dedup scene" now
HIDDEN_OPTIONS = {"logo_edge", "cut_diff"}   # for advanced users only, they are only in the INI file (logo_conf and logo_extra are on the page Logo of the options dialog)

# grouping of the options dialog: (tab, keys)
ADVANCED_OPTIONS = {"Logo": ("logo_conf", "logo_extra")}      # {page: keys}: on the page they appear only under the check box "Show advanced options" (see dialogs.edit_pairs)

OPTION_GROUPS = (
    ("Borders", ("crop", "blackness", "allowance", "tolerance")),
    ("Seeking", ("pause", "dedup", "step_end", "step_next", "cut_window", "search_pictures")),
    ("Logo", ("overlay_opacity", "logo_conf", "logo_extra")),
    ("Audio/Subtitles", ("audio", "multitrack", "aflags")),
    ("Batch", ("path_map", "batch")),
    ("Technical", ("floor", "detect", "player", "vlc_args", "hide_messages", "dialog_style", "file_dialog", "sessions_dir", "restore_backup", "copy_mode_notice", "update_check", "paused_preview", "cutpoint_filters", "known_files", "cutpoint_length")),
    ("Tools", ("vlc", "terminal")),
)


# One line of explanation above the rows of every group (options dialog)
GROUP_TEXTS = {
    "Borders": "Black border (letterbox) of the picture, which the search for commercials compares with.",
    "Seeking": "Finding the end of a commercial and the start of the next one.",
    "Audio/Subtitles": "Which audio tracks and subtitles are taken from the source files.",
    "Logo": "Station logo: the red areas of the DeLogo rectangle and the RemoveLogo dialog.",
    "Batch": "Writing the job as a bash script (menu Batch).",
    "Technical": "Preview, console messages and dialogs; mostly set once.",
    "Tools": "Helper programs outside of MediaMaker. Empty: the program is searched in the PATH.",
    "Other": "Values that belong to no group.",
}


def validate_options(o: dict) -> list[str]:
    errors = []
    ranges = {"crop": (0, 288), "floor": (0, 60), "blackness": (0, 255), "allowance": (0, 10 ** 7), "dedup": (0, 10 ** 6),
              "audio": (1, 99), "pause": (0, 10 ** 5), "detect": (0, 10 ** 8), "step_end": (1, 3600), "step_next": (1, 36000),
              "tolerance": (0, 50), "logo_edge": (1, 255), "cut_window": (0, 50), "cut_diff": (1, 255), "overlay_opacity": (0, 100), "known_files": (0, 10 ** 5), "cutpoint_length": (2, 120)}
    for key, (lo, hi) in ranges.items():
        if key in o:
            v = _int(o[key])
            if v is None or not lo <= v <= hi:
                errors.append(f'"{key}" must be a whole number between {lo} and {hi}.')
    for key, (lo, hi) in {"logo_conf": (0, 1), "logo_extra": (0, 5)}.items():
        if key in o:
            v = _float(o[key])
            if v is None or not lo <= v <= hi:
                errors.append(f'"{key}" must be a number between {lo} and {hi} (decimal point, e.g. 1.8).')
    for part in [p for p in o.get("path_map", "").split(";") if p.strip()]:
        source, equals, target = part.partition("=")
        if not equals or not source.strip() or not target.strip():
            errors.append('"path_map" must be a list of source=target pairs separated by semicolons.')
            break
    for key in ("path_map", "batch", "vlc_args", "hide_messages", "aflags", "sessions_dir", "vlc", "terminal"):
        if '"' in o.get(key, ""):
            errors.append(f'"{key}" must not contain double quotes.')
    if "player" in o and o["player"] not in ("memory", "embed"):
        errors.append('"player" must be memory or embed.')
    if "search_pictures" in o and o["search_pictures"] not in ("on", "off"):
        errors.append('"search_pictures" must be on or off.')
    if "paused_preview" in o and o["paused_preview"] not in ("vlc", "ffmpeg"):
        errors.append('"paused_preview" must be vlc or ffmpeg.')
    if "copy_mode_notice" in o and o["copy_mode_notice"] not in ("on", "off"):
        errors.append('"copy_mode_notice" must be on or off.')
    if "update_check" in o and o["update_check"] not in ("on", "off"):
        errors.append('"update_check" must be on or off.')
    if "restore_backup" in o and o["restore_backup"] not in ("on", "off"):
        errors.append('"restore_backup" must be on or off.')
    if "cutpoint_filters" in o and o["cutpoint_filters"] not in ("on", "off"):
        errors.append('"cutpoint_filters" must be on or off.')
    if "file_dialog" in o and o["file_dialog"] not in ("qt", "native"):
        errors.append('"file_dialog" must be qt or native.')
    if "dialog_style" in o and o["dialog_style"] not in ("tabs", "list"):
        errors.append('"dialog_style" must be tabs or list.')
    if "multitrack" in o and o["multitrack"] not in ("on", "off", "dvd"):
        errors.append('"multitrack" must be on, off or dvd.')
    return errors


def valid_profile_name(name: str) -> Optional[str]:
    """None = OK, otherwise the error message."""
    if not name.strip():
        return "The name must not be empty."
    if "=" in name or name.strip().startswith(("[", ";")) or "\n" in name:
        return 'The name must not contain "=" or line breaks and must not begin with "[" or ";".'
    return None


def default_name(profile: dict) -> str:
    return profile.get("description", "").replace(" ", "_")


def profile_from_segment(seg: Segment) -> dict:
    """Values of the target file from the properties of a sample video (VB6: 'Reuse source A/V')."""
    return {"bv": f"{seg.vbitrate_kbit}k", "scale": f"{seg.width}:{seg.height}", "fps": f"{float(seg.fps):.3f}",
            "ar": str(seg.sample_rate), "ba": f"{seg.abitrate_kbit}k"}


def weighted_bitrate(segments: Iterable[Segment], kind: str) -> int:
    """Average bit rate in kbit/s, weighted by the duration of the segments (kind = "video" or "audio")."""
    total = weighted = 0.0
    for s in segments:
        t = s.frames / float(s.fps)
        total += t
        weighted += t * (s.vbitrate_kbit if kind == "video" else s.abitrate_kbit)
    return round(weighted / total) if total else 0


def normalize_bitrate(text: str) -> Optional[str]:
    """'3000' -> '3000k', '3000k' -> '3000k', nonsense -> None."""
    t = text.strip()
    t = t[:-1] if t.endswith("k") else t
    return f"{int(t)}k" if re.fullmatch(r"[1-9]\d*", t) else None


def wrapped_lines(text_width: int, field_width: int, min_lines: int = 1, max_lines: int = 4) -> int:
    """Number of lines a text of width `text_width` (pixels) needs in a field of width `field_width`,
        limited to min_lines..max_lines (like the height calculation of frmProfile in VB6)."""
    usable = max(field_width - 12, 1)                      # subtract border and scroll bar
    return max(min_lines, min(max_lines, -(-text_width // usable)))


# The profiles that a new settings file starts with (the same as in the section [profiles] of mediamaker.example.json; a test compares them).
DEFAULT_PROFILES = {
    'SD': 'description="SD 720x404, 29.97 FPS, 2048 and 128 KBit/s" scale="720:404" sws_flags="lanczos" fps="29.970" bv="2048k" acodec_in="aac" acodec_out="aac" ar="44100" ba="128k"',
    'SD [854x480]': 'description="SD 854x480 1024 KBit/s 25 FPS" scale="854:480" sws_flags="lanczos" fps="25.000" bv="1024k" acodec_in="aac" acodec_out="aac" ar="44100" ba="128k"',
    'HD': 'description="HD 1280x720, 29.97 FPS, 3072 and 160 KBit/s" scale="1280:720" sws_flags="lanczos" fps="29.970" bv="3072k" acodec_in="aac" acodec_out="aac" ar="44100" ba="160k"',
    'FullHD': 'description="Full HD 1920x1080, 29.97 FPS, 4096 and 192 KBit/s" scale="1920:1080" sws_flags="lanczos" fps="29.970" bv="4096k" acodec_in="aac" acodec_out="aac" ar="44100" ba="192k"',
    'MPEG1': 'description="MPEG 16:9 (720x404), 25 FPS, 3072 and 192 KBit/s" scale="720:404" sws_flags="lanczos" fps="25.000" bv="3072k" acodec_in="mp2" acodec_out="aac" ar="48000" ba="192k"',
    'MPEG2': 'description="MPEG 16:8 (720x360), 25 FPS, 3072 and 192 KBit/s" scale="720:360" sws_flags="lanczos" fps="25.000" bv="3072k" acodec_in="mp2" acodec_out="aac" ar="48000" ba="192k"',
    'MPEG3': 'description="MPEG 16:7 (720x316), 25 FPS, 3072 and 192 KBit/s" scale="720:316" sws_flags="lanczos" fps="25.000" bv="3072k" acodec_in="mp2" acodec_out="aac" ar="48000" ba="192k"',
    'TV RIP (SD)': 'description="MPEG-TS (SD 720x576), 25 FPS, 3072 and 192 KBit/s" scale="720:576" sws_flags="lanczos" fps="25.000" bv="3072k" acodec_in="mp2" acodec_out="aac" ar="48000" ba="192k"',
    'TV RIP (HD)': 'description="MPEG-TS (HD 1280x720), 25 FPS, 5120 and 256 KBit/s" scale="1280:720" sws_flags="lanczos" fps="25.000" bv="5120k" acodec_in="mp2" acodec_out="aac" ar="48000" ba="256k"',
    'DVD_PAL_AC3': 'description="DVD PAL 16:7 (720x304) for audio codec AC3, with 25 FPS, 5120 and 192 KBit/s" scale="720:428" sws_flags="lanczos" fps="25.000" bv="5120k" acodec_in="ac3" acodec_out="aac" ar="48000" ba="192k"',
    'DVD_PAL_PCM': 'description="DVD PAL 16:7 (720x304) for audio codec PCM, with 25 FPS, 5120 and 192 KBit/s" scale="720:428" sws_flags="lanczos" fps="25.000" bv="5120k" acodec_in="pcm_dvd" acodec_out="aac" ar="48000" ba="192k"',
    'DVD_NTSC_AC3': 'description="DVD NTSC 16:7 (720x304) for audio codec AC3, with 29.97 FPS, 2560 and 192 KBit/s" scale="720:428" sws_flags="lanczos" fps="29.970" bv="2560k" acodec_in="ac3" acodec_out="aac" ar="48000" ba="192k"',
    'DVD_NTSC_PCM': 'description="DVD NTSC 16:7 (720x304) for audio codec PCM, with 29.97 FPS, 2560 and 192 KBit/s" scale="720:428" sws_flags="lanczos" fps="29.970" bv="2560k" acodec_in="pcm_dvd" acodec_out="aac" ar="48000" ba="192k"',
}
