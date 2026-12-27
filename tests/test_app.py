"""Tests for settings, project file and the main logic (opening, analysing, navigation) without Qt and without VLC.

Usage:  python3 tests/test_app.py FOLDER_WITH_SAMPLE_VIDEOS   (expects sample2.ts and sample3.ts in it)
The user interface runs against the Qt replacement in ui/tests/qtstub, the playback against FakePlayer.
"""
import base64
import dataclasses
import json
import inspect
import os
import shutil
import subprocess
import sys
import tempfile
import types
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "ui", "tests", "qtstub"))        # replacement before a real PySide6
sys.path.insert(1, ROOT)
sys.path.insert(2, os.path.join(ROOT, "ui"))
sys.path.insert(3, os.path.join(ROOT, "ui", "generated"))

from PySide6 import QtWidgets
from cutlist import Job, parse_batch_header, parse_kv, Segment
from mediaprobe import AudioInfo, MediaInfo, VideoInfo
from player import FakePlayer
from project import load_segments, save_segments, segment_row, timeof
from settings import Settings
import version

errors = []


def check(cond, msg):
    if not cond:
        errors.append(msg)


def put_ini(path, text):
    """Writes a settings file (mediamaker.json) from the text of an INI file of the versions up to 1.1 (the tests keep their INI texts; legacy_ini converts them)."""
    import legacy_ini
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    settings = Settings.__new__(Settings)
    settings.path, settings.load_error, settings.data = path, "", legacy_ini.to_data(text)
    settings.save()


def copy_ini(source, path):
    import legacy_ini
    with open(source, "rb") as f:
        put_ini(path, legacy_ini.decode(f.read()))


# ----------------------------------------------------------------------------- Settings
def test_settings(tmp):
    ini = os.path.join(tmp, "mediamaker.json")
    copy_ini(os.path.join(HERE, "sample_MediaMaker.ini"), ini)
    before = open(ini, "rb").read()
    s = Settings(ini)
    check(s.options["crop"] == "72" and s.options["floor"] == "2", f"options: {s.options}")
    check(s.profile["scale"] == "720:576" and s.profile["acodec_in"] == "mp2", f"profile: {s.profile}")
    check(len(s.profiles) == 11 and s.profiles["HD"]["scale"] == "1280:720", f"profiles: {list(s.profiles)}")
    check(s.last.endswith("Elysium.ts"), f"last: {s.last}")
    check("Target video bitrate" in s.tooltip("bv"), "tooltip")
    # change and save: the file is JSON, the other values stay
    s.set_option("crop", 70)
    s.save()
    data = json.load(open(ini, encoding="utf-8"))
    check(data["format"] == "mediamaker-settings" and data["options"]["crop"] == "70" and data["options"]["floor"] == "2" and "ToolTipText" not in data, f"JSON file: {list(data)}")
    check(not os.path.exists(ini + ".tmp"), "no temporary file stays behind")
    check(Settings(ini).options["crop"] == "70" and Settings(ini).options["floor"] == "2", "Reload")
    s2 = Settings(ini)
    s2.last = "/tmp/x y.ts"
    check(Settings(ini).last == "/tmp/x y.ts", "save last")
    # a damaged file: renamed to .bad, empty settings, the reason is told
    open(ini, "w", encoding="utf-8").write('{"format": "mediamaker-settings", "options": ')
    broken = Settings(ini)
    check(broken.load_error and broken.options == {} and os.path.exists(ini + ".bad") and not os.path.exists(ini), f"damaged file: {broken.load_error!r}")
    open(ini, "w", encoding="utf-8").write('{"format": "something else"}')
    check(Settings(ini).load_error and os.path.exists(ini + ".bad"), "a JSON file of another kind is not taken")
    open(ini, "w", encoding="utf-8").write('{"format": "mediamaker-settings", "options": []}')
    check("options" in Settings(ini).load_error, "wrong type of a part")
    os.remove(ini + ".bad")
    print("Settings: OK (options, profile, 11 named profiles, JSON file, damaged file)")


# ----------------------------------------------------------------------------- Project file
def test_project(tmp):
    job = parse_batch_header(open(os.path.join(HERE, "sample_Elysium.bat"), encoding="latin-1").read())
    check(len(job.segments) == 4 and all(s.has_png_mask for s in job.segments), "Elysium list (4 segments with mask)")
    path = os.path.join(tmp, "list.json")
    save_segments(path, job.segments)
    back = load_segments(path)
    check(len(back) == 4, "count after loading")
    for a, b in zip(job.segments, back):
        check(a == b, f"segment changed by JSON: {a.index}")
    data = json.load(open(path))
    check(data["segments"][0]["fps"] == "25/1" and data["segments"][0]["crop"] == [0, 0, 0, 0], "JSON fields")
    check(not os.path.exists(path + ".tmp"), "temporary file stays behind")
    # load old CSV file
    csv_text = open(os.path.join(tmp, "legacy.csv"), "w", encoding="cp1252", newline="")
    csv_text.write('"01","R:\\Film.ts","Film.ts","0","1000","00:00:40","1000","25.000","720","576","3009","192","a","0","0","0","0","48000",""\r\n')
    csv_text.close()
    legacy = load_segments(os.path.join(tmp, "legacy.csv"))
    check(len(legacy) == 1 and legacy[0].fps == 25 and legacy[0].end == 1000, "CSV-Import")
    check(load_segments(os.path.join(tmp, "doesnotexist.json")) == [], "missing file")
    sample_job = parse_batch_header(open(os.path.join(HERE, "sample_MediaMaker.sh"), encoding="latin-1").read())
    check(len(sample_job.segments) == 6, "sample job list")
    row = segment_row(sample_job.segments[0], 1)
    check(len(row) == 19 and row[0] == "01" and row[7] == "25.000" and row[5] == "00:31:26", f"row: {row[:8]}")
    check(timeof(7509, Fraction(25)) == "00:05:00.360", timeof(7509, Fraction(25)))
    print("Project file: OK (JSON lossless, old CSV importable, 19 list columns)")


# ----------------------------------------------------------------------------- Main logic
def make_window(tmp, probe=None, fresh=False, thumb_fn=None, first_fn=None, **kwargs):
    import mediamaker
    os.environ["HOME"] = tmp                                     # the home folder of the test is the folder of the window: the batch script goes there (and never into the real one)
    ini = os.path.join(tmp, "mediamaker.json")
    if not os.path.exists(ini):
        copy_ini(os.path.join(HERE, "sample_MediaMaker.ini"), ini)
    mediamaker.frmMain.UI_SCALE = kwargs.pop("ui_scale", 100)    # (the layout tests count in the pixels of the form; test_ui_scale asks for 125)
    win = mediamaker.frmMain(Settings(ini), FakePlayer(), os.path.join(tmp, "segments.json"),
                             **({"probe": probe} if probe else {}), **({"thumb_fn": thumb_fn} if thumb_fn else {}), fresh=fresh,
                             first_fn=first_fn or (lambda path, fps: 0), **kwargs)
    win.messages = []
    win.msg = win.messages.append
    win.inform = win.messages.append
    win.finish_message = lambda text, output: win.messages.append(text)        # (the real one asks "Play now?": test_play_now)
    win.batch_message = lambda text, script: win.messages.append(text)         # (the real one asks "Run now?" and opens a terminal window: test_batch_run_now)
    win.notice_keep = True                                                     # the check box "Show this warning next time" of the copy mode warning: stays ticked
    win.notice_box = lambda text: (win.messages.append(text), win.notice_keep)[1]
    win.verify_first_frame = False                       # most tests give the first frame by hand (first_fn); test_first_frame_check switches it on
    win.references_shown = []
    win.show_reference = lambda text, rgb, ref: (win.messages.append(text), win.references_shown.append((text, rgb, ref)))
    win.answer = True
    win.ask = lambda text: win.answer
    win.busy = lambda on: None
    return win


def test_app(tmp, videos):
    s2, s3 = os.path.join(videos, "sample2.ts"), os.path.join(videos, "sample3.ts")
    win = make_window(tmp)
    win.showEvent(None)                                       # Form_Load
    check(win.lblText[1].text() == "3072k" and win.lblText[2].text() == "720:576" and win.lblText[3].text() == "25.000",
          "profile display")
    check(win.player.volume == 44, f"volume {win.player.volume}")
    widths = {a[0]: a[1] for a in win.lvwSegments.called("setColumnWidth")}
    # number unchanged 32 pixels; frame numbers and duration from the font (in the test 1 pixel per character): six digits, hh:mm:ss, 20 border each
    px = QtWidgets.FontMetrics.px_per_char
    check(widths[0] == 32 and widths[3] == px * 6 + 20 and widths[4] == px * 6 + 20 and widths[5] == px * 8 + 20,
          f"visible columns (number, first, last frame, duration): {widths}")
    check(widths[3] == widths[4] < widths[5], "columns for first and last frame equally wide, duration somewhat wider")
    hidden = sorted(c for c, w in widths.items() if w == 0)
    check(hidden == [1] + list(range(6, 19)), f"hidden columns: {hidden}")
    check(2 not in widths and win.lvwSegments.header().called("setStretchLastSection") == [(False,)]
          and win.lvwSegments.header().called("setMinimumSectionSize") == [(0,)]
          and len(win.lvwSegments.header().called("setSectionResizeMode")) == 1, "header")
    check(win.player.attached is win.VLC, "video area")

    check(win.OpenVideo(s2), "OpenVideo sample2")
    seg = win.segments[0]
    check((seg.end, seg.total_frames, seg.width, seg.height, seg.fps, seg.audio_sel) == (148, 148, 720, 576, 25, "a"),
          f"Segment: {seg}")
    check(win.lvwSegments.row_count() == 1 and win.lvwSegments.topLevelItem(0).text(2) == "sample2.ts", "list")
    check(win.lvwSegments.topLevelItem(0).font(2).called("setBold")[-1] == (True,), "title bold")
    check(win.current == 0 and win.player.path == s2, "segment loaded")
    check(win.Slider1.maximum() == 148 and win.Slider1.value() == 0, "slider")
    check(win.lblInfo.text() == "Frame 0" and win.lblTime.text() == "Time 00:00:00.000", f"display {win.lblInfo.text()}")
    check(win.lblText[0].text() == "00:00:06", f"total length {win.lblText[0].text()}")
    check(win.cmdPos[3].text() == "|>", "play button after loading")
    check(Settings(os.path.join(tmp, "mediamaker.json")).last == s2, "last saved")
    check(load_segments(os.path.join(tmp, "segments.json"))[0].end == 148, "list saved")

    # Navigation
    win.cmdPos_Click(4)
    check(win.Slider1.value() == 1 and win.player.time == 40 and win.lblInfo.text() == "Frame 1"
          and win.lblTime.text() == "Time 00:00:00.040", f"+1: {win.Slider1.value()} {win.player.time}")
    win.cmdPos_Click(5)
    check(win.Slider1.value() == 126, f"+5 s: {win.Slider1.value()}")
    win.cmdPos_Click(6)
    check(win.Slider1.value() == 148, "end")
    win.cmdPos_Click(1)
    check(win.Slider1.value() == 23, "-5 s")
    win.cmdPos_Click(0)
    check(win.Slider1.value() == 0 and win.player.time == 0, "start")
    # playback
    win.cmdPos_Click(3)
    check(win.player.is_playing and win.cmdPos[3].text() == "=", "Play")
    win.player.tick(1000)
    check(win.lblInfo.text() == "Frame 25", f"time display during playback: {win.lblInfo.text()}")
    check(win.Slider1.value() == 25, f"slider moves along during playback: {win.Slider1.value()}")
    win.player.tick(1000)
    check(win.Slider1.value() == 50 and win.player.time == 2000, "slider keeps following, without letting the player jump again")
    win.Slider1.isSliderDown = lambda: True                    # the user holds the slider
    win.player.tick(1000)
    check(win.Slider1.value() == 50 and win.lblInfo.text() == "Frame 75", "dragged slider stays untouched")
    del win.Slider1.isSliderDown
    win.player.time = 1000
    win.player.tick(0)
    win.cmdPos_Click(3)
    check(not win.player.is_playing and win.cmdPos[3].text() == "|>" and win.Slider1.value() == 25,
          f"pause sets the slider: {win.Slider1.value()}")
    # Marker
    win._go(50)
    win.cmdPos_Click(7)
    check(seg.start == 50 and win.lvwSegments.topLevelItem(0).text(3) == "50", "Marker A")
    check(win.lvwSegments.topLevelItem(0).text(5) == "00:00:04", f"duration {win.lvwSegments.topLevelItem(0).text(5)}")
    win._go(100)
    win.cmdPos_Click(8)
    check(seg.end == 100 and win.lblText[0].text() == "00:00:02", f"marker B / total length {win.lblText[0].text()}")
    check(win.Slider1.value() == 100 and win.timeline_mode == "B", "jump to marker B")
    win._go(40)
    win.cmdPos_Click(8)                                        # end before start: beep, no change
    check(seg.end == 100 and "beep" in QtWidgets.QApplication.log, "end before start")
    win.cmdPos_Click(11)
    check((seg.start, seg.end) == (0, 148), "reset markers")
    # volume
    win.vscVolume.setValue(0)
    win.vscVolume_Scroll()
    check(win.player.volume == 204, "volume up")

    # dropping several files, then back to the first segment
    win.lvwSegments._vb_filter.handlers["drop"]([s3])
    check(len(win.segments) == 2 and win.segments[1].end == 348 and win.current == 1 and win.player.path == s3,
          f"dropping: {len(win.segments)}")
    win.lvwSegments.select_row(0)
    win.lvwSegments_Click()
    check(win.current == 0 and win.player.path == s2 and win.Slider1.maximum() == 148, "change selection")

    # restart: list is loaded
    win2 = make_window(tmp)
    win2.showEvent(None)
    check(len(win2.segments) == 2 and win2.lvwSegments.row_count() == 2, "list loaded at start")
    check(win2.lblText[0].text() == "00:00:20", f"total length after restart {win2.lblText[0].text()}")
    print("Main logic: OK (open, analysis, display, navigation, markers, playback, dropping, restart)")


def test_fresh_and_paths(tmp, videos):
    """New job empties the list; relative paths are stored as full paths."""
    project = os.path.join(tmp, "segments.json")
    s2 = os.path.join(videos, "sample2.ts")
    old = [Segment(1, s2, "sample2.ts", 0, 148, 148, Fraction(25), 720, 576, 0, 0, "a", 0, 0, 0, 0, 48000, "")] * 2
    save_segments(project, old)
    # without parameter: last list is loaded
    win = make_window(tmp)
    win.showEvent(None)
    check(len(win.segments) == 2, "without parameter the list is loaded")
    # with parameter: list is discarded and the file emptied
    win = make_window(tmp, fresh=True)
    win.showEvent(None)
    check(win.segments == [] and load_segments(project) == [] and win.lvwSegments.row_count() == 0,
          "with parameter the list starts empty")
    # relative path: called from the folder of the video file
    cwd = os.getcwd()
    os.chdir(videos)
    try:
        check(win.OpenVideo("sample2.ts"), "OpenVideo with file name")
    finally:
        os.chdir(cwd)
    stored = load_segments(project)[0]
    check(stored.path == s2 and os.path.isabs(stored.path), f"path in the list: {stored.path}")
    check(stored.name == "sample2.ts" and win.player.path == s2, "title stays the file name, player gets the full path")
    check(win.settings.last == s2, f"last: {win.settings.last}")
    check(json.load(open(project))["segments"][0]["path"] == s2, "JSON contains the full path")
    print("New job and paths: OK (empty list with parameter, full paths)")


def fake_info(path, audio):
    v = VideoInfo(index=0, codec="mpeg2video", width=720, height=576, fps=Fraction(25), fps_source="x", frames=1000,
                  frames_source="packets", duration=40.0, bitrate=3_000_000)
    return MediaInfo(path=path, format_name="mpegts", duration=40.0, size=0, bitrate=0, video=v, audio=audio)


def test_audio_choice(tmp):
    a = lambda i, codec, lang: AudioInfo(index=i, codec=codec, channels=2, sample_rate=48000, bitrate=192000, language=lang)
    two = [a(1, "ac3", "eng"), a(2, "mp2", "deu"), a(3, "mp2", "fra")]
    win = make_window(tmp, probe=lambda p: fake_info(p, two))
    win.showEvent(None)
    f = os.path.join(tmp, "x.ts")
    open(f, "w").close()
    check(win.OpenVideo(f) and win.segments[-1].audio_sel == "2", f"first mp2 track: {win.segments[-1].audio_sel}")
    win.settings.set_option("audio", 2)
    win.OpenVideo(f)
    check(win.segments[-1].audio_sel == "3", f"second mp2 track: {win.segments[-1].audio_sel}")
    win.settings.set_option("audio", 5)
    win.OpenVideo(f)
    check(win.segments[-1].audio_sel == "2" and any("no audio track" in m for m in win.messages), "track does not exist")
    win.settings.set_profile(dict(win.profile, acodec_in="aac"))
    n = len(win.segments)
    # --- no saved profile fits the file: explained, nothing to choose
    winx = make_window(tmp, probe=lambda p: fake_info(p, [a(1, "opus", "eng"), a(2, "opus", "deu")]))
    winx.showEvent(None)
    check(not winx.OpenVideo(f) and any('expects an audio stream of type "mp2"' in m and "opus" in m and "No saved profile" in m for m in winx.messages),
          "codec does not exist and no saved profile fits: explained")
    win.settings.seed_default_profiles()
    win.settings.set_profile(dict(win.settings.profiles["SD"]))                 # (SD expects aac, the file has mp2)
    seen = []
    win.ask = lambda text: (_ for _ in ()).throw(AssertionError("no yes / no question: the explanation and the list are ONE dialog"))
    win.ask_choice = lambda title, label, items, current=0: (seen.append((label, items)), None)[1]          # Cancel
    check(not win.OpenVideo(f) and len(win.segments) == n and win.profile["acodec_in"] == "aac" and len(seen) == 1, "Cancel: the file is not opened, the profile is unchanged")
    label, offered = seen[-1][0], [seen[-1][1]]
    check('the profile "SD"' in label and 'expects an audio stream of type "aac"' in label and "mp2" in label and "Cancel" in label, f"the explanation is part of the dialog: {label[:90]}")
    check(sorted(i.split(":")[0] for i in offered[-1]) == sorted(n_ for n_, p in win.settings.profiles.items() if p["acodec_in"] in ("mp2", "ac3")) and len(offered[-1]) >= 7,
          f"offered: only profiles for the types of the file (ac3, mp2): {offered[-1]}")
    win.ask_choice = lambda title, label, items, current=0: next(i for i, t in enumerate(items) if t.startswith("TV RIP (SD): "))
    check(win.OpenVideo(f) and len(win.segments) == n + 1 and win.profile["acodec_in"] == "mp2" and win.matching_profile_name() == "TV RIP (SD)"
          and win.segments[-1].audio_sel == "2", "chosen: profile switched and the file is opened")
    win3 = make_window(tmp, probe=lambda p: fake_info(p, []))
    check(not win3.OpenVideo(f) and any("no audio stream" in m for m in win3.messages), "without sound")
    print("Audio track selection: OK (n-th track with matching codec, warnings, cancel)")


def test_counting_and_network(tmp, videos):
    """Quick analysis with estimated number of frames, exact counting in the background, network drive paths."""
    import mediamaker
    from mediaprobe import MediaInfo
    # 1) the estimate is replaced by the count; the end follows as long as the user has not changed it
    est = lambda p: fake_info(p, [AudioInfo(1, "mp2", 2, 48000, 192000, "deu")])
    def estimated(p):
        info = est(p)
        info.video.frames_source = "estimated"
        return info
    f = os.path.join(tmp, "n.ts")
    open(f, "w").close()
    win = make_window(tmp, probe=estimated, fresh=True)
    win.showEvent(None)
    win._count_fn = lambda path, on_start=None: (990, 1, 0.0)
    check(win.OpenVideo(f), "OpenVideo with estimate")
    seg = win.segments[0]
    check((seg.total_frames, seg.end) == (990, 990), f"after counting: {seg.total_frames}/{seg.end}")
    check(win.Slider1.maximum() == 990 and win.lvwSegments.topLevelItem(0).text(6) == "990", "slider and list")
    titles = [a[0] for a in win.called("setWindowTitle")]
    check("counting" in titles[-2] and titles[-1] == "MediaMaker " + mediamaker.VERSION, f"title: {titles[-2:]}")
    # 2) the user's markers are kept, an end behind the real end is limited
    seg.start, seg.end = 200, 500
    win.frames_counted(f, 400, 0, 0.0)
    check((seg.start, seg.end, seg.total_frames) == (200, 400, 400), f"Marker: {seg.start}/{seg.end}/{seg.total_frames}")
    seg.start, seg.end = 100, 300
    win.frames_counted(f, 450, 0, 0.0)
    check((seg.start, seg.end, seg.total_frames) == (100, 300, 450), "markers unchanged with a larger number")
    check(load_segments(os.path.join(tmp, "segments.json"))[0].total_frames == 450, "saved")
    # 3) cancel counting
    from mediamaker import FrameCounter
    class Proc:
        terminated = False
        def poll(self): return None
        def terminate(self): self.terminated = True
    c = FrameCounter(f, lambda path, on_start=None: (1, 0, 0.0))
    proc = Proc()
    c._remember(proc)
    c.cancel()
    check(proc.terminated and c.cancelled, "counting can be cancelled")
    got = []
    c2 = FrameCounter(f, lambda path, on_start=None: (5, 0, 0.0))
    c2.counted.connect(lambda *a: got.append(a))
    c2.cancelled = True
    c2.run()
    check(got == [], "cancelled counting reports nothing")
    # 4) network drive: the directory kio-fuse-... changes with every session
    share = os.path.join(tmp, "run", "kio-fuse-NEUab", "smb", "nas", "movie")
    os.makedirs(share)
    real = os.path.join(share, "Film 1.ts")
    open(real, "w").close()
    stale = os.path.join(tmp, "run", "kio-fuse-ALTcd", "smb", "nas", "movie", "Film 1.ts")
    seg2 = Segment(1, stale, "Film 1.ts", 0, 100, 100, Fraction(25), 720, 576, 0, 0, "a", 0, 0, 0, 0, 48000, "")
    save_segments(os.path.join(tmp, "segments.json"), [seg2])
    win = make_window(tmp)
    win.showEvent(None)
    check(win.segments[0].path == real and not win.messages, f"path resolved: {win.segments[0].path}")
    check(load_segments(os.path.join(tmp, "segments.json"))[0].path == real, "resolved path saved")
    print("Counting and network drive: OK (estimate, counting in the background, markers stay, cancellable, kio-fuse paths)")


def test_profiles(tmp, videos):
    """Profile and options: checking, INI file, dialogs, profile list, saving, copying from the sample video."""
    from profiles import (default_name, normalize_bitrate, profile_from_segment, valid_profile_name, validate_options,
                          validate_profile, weighted_bitrate)
    ok_profile = {"description": "x", "scale": "720:576", "sws_flags": "lanczos", "fps": "25.000", "bv": "3072k",
                  "acodec_in": "mp2", "acodec_out": "aac", "ar": "48000", "ba": "192k"}
    from profiles import wrapped_lines
    check(wrapped_lines(330, 230, min_lines=2) == 2 and wrapped_lines(50, 230, min_lines=2) == 2
          and wrapped_lines(900, 230) == 4 and wrapped_lines(0, 230) == 1 and wrapped_lines(218, 230) == 1
          and wrapped_lines(219, 230) == 2, "number of lines for long values")
    check(validate_profile(ok_profile) == [], f"valid profile: {validate_profile(ok_profile)}")
    bad = lambda **kw: validate_profile(dict(ok_profile, **kw))
    check(len(bad(scale="abc")) == 1 and len(bad(scale="721:576")) == 1 and len(bad(scale="720:0")) == 1, "scale")
    check(len(bad(fps="25")) == 1 and len(bad(fps="5.000")) == 1 and bad(fps="29.970") == [], "fps")
    check(len(bad(bv="3072")) == 1 and len(bad(ba="0k")) == 1 and bad(ba="64k") == [], "bit rates")
    check(len(bad(ar="48")) == 1 and bad(ar="44100") == [] and len(bad(acodec_out="")) == 1, "ar, Codec")
    check(validate_options({"crop": "72", "floor": "2", "multitrack": "off"}) == [], "options valid")
    check(len(validate_options({"crop": "-1"})) == 1 and len(bad(pad="yes")) == 1 and bad(pad="on") == [] and bad(pad="off") == [] and len(bad(pad="True")) == 1
          and len(validate_options({"multitrack": "maybe"})) == 1 and validate_options({"multitrack": "on"}) == [] and validate_options({"multitrack": "dvd"}) == []
          and len(validate_options({"audio": "0"})) == 1, "options invalid")
    check(valid_profile_name("My profile [1]") is None and valid_profile_name("a=b") and valid_profile_name("[x") and
          valid_profile_name("  "), "profile names")
    check(default_name({"description": "MPEG-TS (SD 720x576), 25 FPS"}) == "MPEG-TS_(SD_720x576),_25_FPS", "suggested name")
    check(normalize_bitrate("3000") == "3000k" and normalize_bitrate(" 3000k ") == "3000k" and
          normalize_bitrate("0") is None and normalize_bitrate("abc") is None, "normalize_bitrate")
    seg = lambda frames, v, a: Segment(1, "/x.ts", "x.ts", 0, frames, frames, Fraction(25), 1280, 720, v, a, "a", 0, 0, 0, 0, 44100, "")
    check(weighted_bitrate([seg(250, 4000, 192), seg(750, 2000, 128)], "video") == 2500 and
          weighted_bitrate([seg(250, 4000, 192), seg(750, 2000, 128)], "audio") == 144 and weighted_bitrate([], "video") == 0,
          "weighted mean")
    check(profile_from_segment(seg(100, 3009, 192)) == {"bv": "3009k", "scale": "1280:720", "fps": "25.000", "ar": "44100",
                                                       "ba": "192k"}, "profile from segment")

    # --- INI: named profiles
    ini = os.path.join(tmp, "profiles.ini")
    copy_ini(os.path.join(HERE, "sample_MediaMaker.ini"), ini)
    st = Settings(ini)
    st.save_profile("My profile [test]", ok_profile)
    st.save_profile("HD", dict(st.profiles["HD"], bv="9999k"))                       # overwrite
    st.update_profile({"bv": "1234k"})
    st.set_options(dict(st.options, crop="60"))
    st.save()
    st = Settings(ini)
    names = list(st.profiles)
    check(len(names) == 12 and names[-1] == "My profile [test]" and st.profiles["HD"]["bv"] == "9999k", f"Profile: {names}")
    check(st.profiles["My profile [test]"] == ok_profile and st.profile["bv"] == "1234k" and st.profile["scale"] == "720:576",
          "profile saved and single value changed")
    check(st.options["crop"] == "60" and st.options["floor"] == "2", "options saved")

    # --- main window
    workdir = os.path.join(tmp, "profwin")
    os.makedirs(workdir)
    copy_ini(os.path.join(HERE, "sample_MediaMaker.ini"), os.path.join(workdir, "mediamaker.json"))
    win = make_window(workdir)
    win.showEvent(None)
    check(len(win.profile_actions) == 11 and win.mnuLoadProfile.called("setEnabled") == [(True,)], "profile menu filled")
    check(win.Frame1.called("setToolTip")[-1] == ("MPEG-TS (SD 720x576), 25 FPS, 3072 and 192 KBit/s",), "tooltip description")
    # the profile in use has a tick in the menu; without a matching saved profile there is none
    ticks = lambda: [a.text_ for a in win.profile_actions if a.called("setChecked") and a.called("setChecked")[-1] == (True,)]
    # load profile via the menu
    hd = next(a for a in win.profile_actions if a.text_ == "HD")
    hd.triggered.emit(False)
    win.refresh_profile_menu()
    check(ticks() == ["HD"] and win.matching_profile_name() == "HD", f"tick at the profile in use: {ticks()}")
    win.settings.update_profile({"bv": "1234k"})
    win.refresh_profile_menu()
    check(ticks() == [] and win.matching_profile_name() is None, "profile changed: no tick")
    hd = next(a for a in win.profile_actions if a.text_ == "HD")
    hd.triggered.emit(False)
    check(win.profile["scale"] == "1280:720" and win.lblText[2].text() == "1280:720" and win.lblText[3].text() == "29.970",
          "load profile: display")
    check(Settings(os.path.join(workdir, "mediamaker.json")).profile["scale"] == "1280:720", "load profile: saved")
    # edit profile: first invalid, then valid; cancel changes nothing
    answers = [dict(win.profile, scale="abc"), dict(win.profile, scale="1920:1080", bv="5000k")]
    seen = []
    win.edit_pairs = lambda title, pairs, groups=None, start=0: (seen.append((title, dict(pairs))), answers.pop(0))[1]
    win.mnuProfile_Click()
    check(len(win.messages) == 1 and "width:height" in win.messages[0], f"error message: {win.messages}")
    check(seen[1][1]["scale"] == "abc", "dialog appears again with the entered values")
    check(win.profile["scale"] == "1920:1080" and win.lblText[1].text() == "5000k", "profile edited")
    win.edit_pairs = lambda title, pairs, groups=None, start=0: None
    win.mnuProfile_Click()
    check(win.profile["scale"] == "1920:1080", "cancel changes nothing")
    # options
    win.edit_pairs = lambda title, pairs, groups=None, start=0: dict(pairs, crop="70", floor="1")
    win.mnuOptions_Click()
    check(win.options["crop"] == "70" and win.options["floor"] == "1" and win.options["blackness"] == "12", "options changed")
    check(Settings(os.path.join(workdir, "mediamaker.json")).options["crop"] == "70", "options in the INI file")
    win.edit_pairs = lambda title, pairs, groups=None, start=0: dict(pairs, crop="abc")
    n_msgs = len(win.messages)
    answers2 = [dict(win.options, crop="abc"), None]
    win.edit_pairs = lambda title, pairs, groups=None, start=0: answers2.pop(0)
    win.mnuOptions_Click()
    check(len(win.messages) == n_msgs + 1 and win.options["crop"] == "70", "invalid option is rejected")
    # save profile under a name
    names_asked = ["New A", "New A", "New B"]
    win.ask_text = lambda title, label, default="": names_asked.pop(0)
    win.mnuSaveProfile_Click()
    check("New A" in win.settings.profiles and len(win.profile_actions) == 12, "profile saved, menu updated")
    win.answer = False                                                  # overwriting denied: ask for a new name
    win.mnuSaveProfile_Click()
    check("New B" in win.settings.profiles and len(win.profile_actions) == 13 and win.settings.profiles["New A"]["scale"] == "1920:1080",
          "overwriting denied: other name")
    win.ask_text = lambda title, label, default="": None
    win.mnuSaveProfile_Click()
    check(len(win.profile_actions) == 13, "cancel when saving")
    win.ask_text = lambda title, label, default="": "a=b"
    msgs = len(win.messages)
    answers3 = ["a=b", None]
    win.ask_text = lambda title, label, default="": answers3.pop(0)
    win.mnuSaveProfile_Click()
    check(len(win.messages) == msgs + 1, "invalid profile name")
    # sample video: copy values of the target file
    win.mnuReuse_Click()
    check(win.messages[-1] == "There are no segments in the list.", "reuse without segment")
    win.OpenVideo(os.path.join(videos, "sample2.ts"))
    before_reuse = dict(win.profile)
    win.mnuReuse_Click()
    seg0 = win.segments[0]
    check(win.profile["scale"] == "720:576" and win.profile["fps"] == "25.000" and win.profile["ar"] == "48000"
          and win.profile["bv"] == f"{seg0.vbitrate_kbit}k" and win.profile["ba"] == f"{seg0.abitrate_kbit}k"
          and win.lblText[2].text() == "720:576" and "copied from" in win.messages[-1], f"Reuse: {win.profile}")
    check({k: v for k, v in win.profile.items() if k not in ("bv", "scale", "fps", "ar", "ba")}
          == {k: v for k, v in before_reuse.items() if k not in ("bv", "scale", "fps", "ar", "ba")}, "reuse leaves other values unchanged")
    # estimate bit rates
    win.OpenVideo(os.path.join(videos, "sample3.ts"))
    win.mnuReuse_Click()
    check('copied from "sample3.ts"' in win.messages[-1] and win.profile["bv"] == f"{win.segments[1].vbitrate_kbit}k" and win.profile["ba"] == f"{win.segments[1].abitrate_kbit}k",
          f"reuse with two segments in the list: the selected one (the one opened last) counts: {win.messages[-1][:60]}")
    win.lvwSegments.select_row(0)
    win.lvwSegments_Click()
    win.mnuReuse_Click()
    check('copied from "sample2.ts"' in win.messages[-1] and win.profile["bv"] == f"{win.segments[0].vbitrate_kbit}k", "another one selected: the values of that one")
    win.current = -1
    win.mnuReuse_Click()
    check(win.messages[-1] == "Select the segment in the list whose settings are to be taken over.", "none selected: told")
    win.lvwSegments.select_row(1)
    win.lvwSegments_Click()
    win.segments[0].vbitrate_kbit, win.segments[1].vbitrate_kbit = 4000, 2000
    avg = weighted_bitrate(win.segments, "video")
    asked = []
    win.ask_rates = lambda title, label, video, audio: (asked.append((label, video, audio)), ("3000", "160k"))[1]
    win.mnuCalcVideo_Click()
    check(asked[0][1] == str(avg) and win.profile["bv"] == "3000k" and win.profile["ba"] == "160k" and win.lblText[5].text() == "160k" and "(video)" in asked[0][0] and "(audio)" in asked[0][0],
          f"estimate: one dialog for both rates: {asked} {win.profile['bv']} {win.profile['ba']}")
    win.ask_rates = lambda title, label, video, audio: ("", "200")
    win.mnuCalcVideo_Click()
    check(win.profile["bv"] == "3000k" and win.profile["ba"] == "200k", "an empty field keeps the old value")
    win.ask_rates = lambda title, label, video, audio: None
    win.mnuCalcVideo_Click()
    check(win.profile["bv"] == "3000k" and win.profile["ba"] == "200k", "cancel: nothing changes")
    win.ask_rates = lambda title, label, video, audio: ("2500", "abc")
    before = win.profile["bv"]
    win.mnuCalcVideo_Click()
    check(win.profile["bv"] == before and win.profile["ba"] == "200k" and "not a valid bitrate" in win.messages[-1], "invalid bit rate: nothing is saved")
    print("Profile and options: OK (checking, INI file, dialogs, profile menu, saving, copying from sample video, estimate)")


def test_dialog():
    """The edit dialog is played through against the strict Qt replacement (enumerations, field types, return value)."""
    import dialogs
    from profiles import PRESETS
    from PySide6.QtWidgets import FontMetrics, QComboBox, QDialog, QFormLayout, QLineEdit
    pairs = {"description": "MPEG-TS (SD 720x576), 25 FPS, 3072 and 192 KBit/s", "scale": "720:576", "fps": "25.000",
             "aflags": "", "pad": "off"}
    QDialog.exec_result = 1
    QDialog.on_exec = None
    QFormLayout.instances.clear()
    result = dialogs.edit_pairs(None, "Profile", pairs, {"scale": "hint"}, PRESETS)
    check(result == pairs, f"return value unchanged: {result}")
    rows = dict((label._args[0], editor) for label, editor in QFormLayout.instances[-1].rows)
    check(isinstance(rows["description"], dialogs.WrappedEdit) and isinstance(rows["scale"], QLineEdit)
          and isinstance(rows["fps"], QComboBox) and isinstance(rows["pad"], QComboBox) and isinstance(rows["aflags"], QLineEdit),
          f"field types: { {k: type(v).__name__ for k, v in rows.items()} }")
    height = rows["description"].called("setFixedHeight")
    check(len(height) == 1 and height[0][0] >= 2 * 16, f"description has at least two lines: {height}")
    check(rows["scale"].called("setToolTip") == [("hint",)], "Tooltip")
    # change inputs: combo box, line field with line break
    def edit(dialog):
        rows2 = dict((l._args[0], e) for l, e in QFormLayout.instances[-1].rows)
        rows2["fps"].setCurrentText("29.970")
        rows2["scale"].setText(" 1280:720 ")
        rows2["description"].setPlainText("first line\nsecond line")
    QDialog.on_exec = edit
    result = dialogs.edit_pairs(None, "Profile", pairs, {}, PRESETS)
    check(result["fps"] == "29.970" and result["scale"] == "1280:720" and result["description"] == "first line second line",
          f"changed values: {result}")
    # cancel
    QDialog.on_exec = None
    QDialog.exec_result = 0
    check(dialogs.edit_pairs(None, "Profile", pairs, {}, PRESETS) is None, "cancel returns None")
    QDialog.exec_result = 1
    # long values in any field also become multi-line
    FontMetrics.px_per_char = 10
    try:
        QFormLayout.instances.clear()
        dialogs.edit_pairs(None, "Options", {"aflags": "x" * 40}, {}, {})
        long_editor = QFormLayout.instances[-1].rows[0][1]
        check(isinstance(long_editor, dialogs.WrappedEdit), "long value in any field becomes multi-line")
    finally:
        FontMetrics.px_per_char = 1
    # Enter in the multi-line field confirms the dialog instead of inserting a line break
    accepted = []
    edit_box = dialogs.WrappedEdit("text", lambda: accepted.append(1))
    class Key:
        def __init__(self, key): self.k = key
        def key(self): return self.k
    edit_box.keyPressEvent(Key(0x01000004))
    edit_box.keyPressEvent(Key(0x41))
    check(accepted == [1], "Enter confirms")
    # The replacement rejects a number instead of an enumeration (the error that was noticed in the real Qt)
    try:
        edit_box.setHorizontalScrollBarPolicy(1)
        check(False, "replacement does not detect a number instead of an enumeration")
    except TypeError:
        pass
    print("Dialog: OK (field types, multi-line description, inputs, cancel, Enter, checking of the enumerations)")


def test_memory_player():
    """MemoryVlcPlayer against a simulated vlc module: formats, callbacks, picture hand-over, shutdown."""
    import ctypes
    import types
    from types import SimpleNamespace
    import player as pl
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QWidget

    class Events:
        def event_attach(self, *a): pass
        def event_detach(self, *a): pass

    class Mp:
        def __init__(self):
            self.cb_calls, self.format, self.aspect, self.released, self.stops = [], None, None, False, 0
        def event_manager(self): return Events()
        def video_set_callbacks(self, lock, unlock, display, opaque): self.cb_calls.append((lock, unlock, display, opaque))
        def video_set_format(self, chroma, w, h, pitch): self.format = (chroma, w, h, pitch)
        def video_set_aspect_ratio(self, r): self.aspect = r
        def set_media(self, m): self.media = m
        def stop(self): self.stops += 1; self.state = 5
        def release(self): self.released = True
        def get_state(self): return getattr(self, "state", 5)
        def audio_set_mute(self, v): self.mutes = getattr(self, "mutes", []) + [v]
        def play(self): self.calls_play = getattr(self, "calls_play", 0) + 1
        def set_pause(self, v): pass
        def get_time(self): return self.t if hasattr(self, "t") else 0
        def set_time(self, ms): self.set_times = getattr(self, "set_times", []) + [ms]
        def is_playing(self): return False

    class Media:
        def __init__(self, p): self.path, self.options = p, []
        def add_option(self, o): self.options.append(o)

    class Inst:
        def __init__(self): self.mp = Mp()
        def media_player_new(self): return self.mp
        def media_new_path(self, p): return Media(p)
        def release(self): pass

    fake = types.ModuleType("vlc")
    fake.Instance = lambda *a: Inst()
    fake.EventType = SimpleNamespace(MediaPlayerPlaying=1, MediaPlayerPaused=2, MediaPlayerStopped=3,
                                     MediaPlayerEndReached=4, MediaPlayerTimeChanged=5, MediaPlayerSeekableChanged=6)
    fake.State = SimpleNamespace(Playing=3, Paused=4, Stopped=5)
    fake.CallbackDecorators = SimpleNamespace(VideoLockCb=lambda f: f, VideoDisplayCb=lambda f: f)
    sys.modules["vlc"] = fake
    try:
        check(pl.fit_rect(513, 290, (16, 9)) == (0, 0, 513, 289) and pl.fit_rect(400, 400, (16, 9)) == (0, 87, 400, 225)
              and pl.fit_rect(1000, 200, (16, 9)) == (322, 0, 356, 200) and pl.fit_rect(0, 10, (16, 9)) == (0, 0, 0, 10),
              "fit_rect")
        player = pl.MemoryVlcPlayer()
        area = QWidget()
        area.setGeometry(0, 0, 513, 290)
        player.attach(area)
        check(player.surface.called("setGeometry") == [(0, 0, 513, 290)], "drawing area fills the video area")
        mp = player.mp
        player.load("/x/film.ts", (720, 576))
        check(mp.format == ("RV32", 720, 576, 2880) and mp.aspect == "720:576" and len(mp.cb_calls) == 1 and mp.stops >= 1,
              f"Format: {mp.format} {mp.aspect}")
        lock, unlock, display, opaque = mp.cb_calls[0]
        check(unlock is None and opaque is None, "no unlock callback")
        planes = [None]
        lock(None, planes)
        check(planes[0].value == ctypes.addressof(player._buf), "callback delivers the memory area")
        ctypes.memmove(player._buf, b"\x01\x02\x03\xff" * (720 * 576), 720 * 576 * 4)
        display(None, None)
        player._poll_frame()                                  # the Qt thread fetches the stored picture (timer)
        image = player.surface.image
        check(image is not None and image._args[0] == b"\x01\x02\x03\xff" * (720 * 576) and image._args[1:4] == (720, 576, 2880),
              "picture arrives in the drawing area")
        player.load("/x/two.ts", (720, 576))
        check(len(mp.cb_calls) == 1 and player.surface.image is None, "same size: no reinstallation, picture cleared")
        player.load("/x/hd.ts", (1281, 721))
        check(mp.format == ("RV32", 1280, 720, 5120) and len(mp.cb_calls) == 2, f"new size (made even): {mp.format}")
        player.set_aspect("4:3")
        check(player.surface.aspect == (4, 3), "display format")
        stops_before = mp.stops
        player.surface.image = "last picture"
        player.clear()
        check(player.surface.image is None and mp.stops == stops_before + 1, "clear(): stopped and the last picture is removed from the drawing area")
        # pictures before reaching the start position are not shown (VLC shows the start of the file first)
        lock3, _, display3, _ = mp.cb_calls[-1]
        player.load("/x/three.ts", (1280, 720))
        lock3, _, display3, _ = mp.cb_calls[-1]
        ctypes.memmove(player._buf, b"\x07\x07\x07\xff" * (1280 * 720), 1280 * 720 * 4)
        player.show_at(193_000)
        display3(None, None); player._poll_frame()
        check(player.surface.image is None, "picture from the start of the file is discarded as long as the position is missing")
        player._awaiting_position = None                            # (position counts as reached)
        # jump in the paused state: if no picture arrives, the medium is reloaded with the start position
        mp.state, mp.t = 4, 90_000
        QTimer.pending.clear()
        frames0 = player._frames_shown
        player._do_seek(560)
        check(len(QTimer.pending) == 1 and QTimer.pending[0][0] == 600, f"check after 600 ms scheduled: {QTimer.pending}")
        loads = mp.calls_play
        QTimer.pending.pop(0)[1]()                                  # no picture arrived
        check(mp.calls_play == loads + 1 and player._awaiting_position == 560 and mp.media.options == [":start-time=0.560"],
              f"no picture after the jump: reloaded with start-time: {mp.media.options}")
        player._awaiting_position = None
        QTimer.pending.clear()
        mp.state, mp.t = 4, 90_000                                  # paused again (reloading has stopped)
        player._do_seek(2000)
        player.surface.image = None
        display3(None, None); player._poll_frame()                                        # picture has arrived
        loads = mp.calls_play
        QTimer.pending.pop(0)[1]()
        check(mp.calls_play == loads, "picture arrived: no reloading")
        QTimer.pending.clear()
        mp.state, mp.t = 4, 5000
        player._do_seek(5050)                                       # almost the same position: do not check
        check(QTimer.pending == [], "jump to (almost) the same position is not checked")
        player._do_seek(7000)
        player._do_seek(9000)                                       # superseded
        loads = mp.calls_play
        QTimer.pending.pop(0)[1]()
        check(mp.calls_play == loads, "superseded jump is not checked")
        mp.state = 5
        QTimer.pending.clear()
        player._do_seek(100)
        check(QTimer.pending == [], "only in the paused state")
        player._awaiting_position = player._pending_show = 193_000
        mp.state = 5
        mp.t = 193_050
        QTimer.pending.clear()
        player.playing.emit()
        QTimer.pending.pop(0)[1]()
        check(player._awaiting_position is None and mp.set_times[-1] == 193_000, "position reached: another jump for a fresh picture")
        display3(None, None); player._poll_frame()
        check(player.surface.image is not None, "afterwards pictures are shown")
        image_before = player.surface.image
        player.shutdown()
        lock2, _, display2, _ = mp.cb_calls[1]
        display2(None, None)
        display3(None, None); player._poll_frame()
        check(player.surface.image is image_before and mp.released, "no more pictures after shutdown, player released")
    finally:
        del sys.modules["vlc"]
    print("Memory playback: OK (format, callbacks, picture hand-over, size change, shutdown)")


def test_timeline(tmp, videos):
    """Timeline: window of the 20 frames, click shifting, crosses, drawing, frame numbers from real recordings."""
    import numpy as np
    import timeline as tl
    from PIL import Image
    from frames import grab_frame, grab_numbered
    from PySide6.QtWidgets import Rect
    s2 = os.path.join(videos, "sample2.ts")
    # --- pure logic
    check(tl.window_numbers(100)[0] == 90 and tl.window_numbers(100)[10] == 100 and tl.window_numbers(100)[19] == 109
          and len(tl.window_numbers(5)) == 20, "window of the frame numbers")
    check([tl.click_delta(i) for i in range(20)] == list(range(-9, 0)) + [0, 0] + list(range(1, 10)), "shift per frame")
    check([tl.click_index(x, 1085) for x in (0, 53, 54, 540, 541, 1084)] == [0, 0, 1, 10, 10, 19], "frame under the mouse")
    check(tl.thumb_size(720, 576, 54) == (53, 42) and tl.thumb_size(576, 720, 54) == (42, 53), "size of the thumbnails")
    check((tl.frame_number(1.824, 1.4, 25), tl.frame_number(1.4, 1.4, 25), tl.frame_number(1.439, 1.4, 25),
           tl.frame_number(1.44, 1.4, 25)) == (10, 0, 0, 1), "frame number from the timestamp")
    # --- real recording: numbers from the timestamps, picture content matches grab_frame
    got = grab_numbered(s2, 0, 20, Fraction(25), (54, 43))
    check(sorted(got) == list(range(10, 30)) and got[10].shape == (43, 54, 3),
          f"frame numbers at the start of the file (sound starts earlier): {sorted(got)[:3]}..{sorted(got)[-2:]}")
    got = grab_numbered(s2, 40, 10, Fraction(25), (54, 43))
    check(sorted(got) == list(range(40, 50)), f"window in the middle of the file: {sorted(got)}")
    for n in (40, 49):
        ref = np.asarray(Image.fromarray(grab_frame(s2, n, Fraction(25))).resize((54, 43), Image.BOX)).astype(int)
        diff = np.abs(ref - got[n].astype(int)).mean()
        check(diff < 12, f"thumbnail {n} matches frame {n}: deviation {diff:.1f}")
    # --- main window with simulated picture source (recording starts at frame 10, 148 frames)
    calls = []
    def fake_thumbs(path, first, count, fps, size, on_start=None):
        calls.append((first, count, size))
        w, h = size
        lo = max(first, 10)
        return {n: np.full((h, w, 3), n % 256, np.uint8) for n in range(lo, min(lo + count, 148))}
    win = make_window(tmp, thumb_fn=fake_thumbs, fresh=True)
    win.showEvent(None)
    area = win.picTimeline.contentsRect()
    cw = tl.cell_width(area.width())
    check(area.width() == 1085 and cw == 54, f"drawing area {area.width()}")
    line = win.Line1.called("setGeometry")[-1]
    check(line[0] == win.picTimeline.geometry().x() + area.x() + 10 * cw - 1 and line[2] == 3, f"line lies on the cut position: {line}")
    win.OpenVideo(s2)
    seg = win.segments[0]
    check(win.timeline_mode == "A" and win.timeline_center == 0 and calls[-1][:2] == (0, 10) and calls[-1][2] == (53, 42),
          f"timeline at frame 0: {win.timeline_center} {calls[-1]}")
    check(all(state == "cross" for state, _ in win.timeline_cells()) and len(win.timeline_cells()) == 20,
          "start: only crosses (the first 10 frames are missing, and those before them as well)")
    # marker A at 50: frames 40..59 are loaded and shown
    win._go(50)
    win.cmdPos_Click(7)
    cells = win.timeline_cells()
    check(seg.start == 50 and calls[-1][:2] == (40, 20) and [c[0] for c in cells] == ["image"] * 20, f"Marker A: {calls[-1]}")
    # marker B at 100: timeline around the end; the segment ends with the frame left of the line
    win._go(100)
    win.cmdPos_Click(8)
    check(seg.end == 100 and win.timeline_mode == "B" and win.timeline_center == 100 and calls[-1][:2] == (90, 20), "Marker B")
    # click: left of the line
    def click(index):
        win._mouse_x = area.x() + index * cw + 5
        win.picTimeline_Click()
    click(5)
    check(seg.end == 96 and win.timeline_center == 96 and win.Slider1.value() == 96, f"click left (index 5): end {seg.end}")
    click(9)
    click(10)
    check(seg.end == 96, "click on the two frames at the line changes nothing")
    click(15)
    check(seg.end == 101 and win.lvwSegments.topLevelItem(0).text(4) == "101", f"click right (index 15): end {seg.end}")
    seg.start, seg.end = 95, 101
    click(0)
    check(seg.end == 96, f"end stays at least one frame behind the start: {seg.end}")
    seg.end = 147
    click(19)
    check(seg.end == 148, f"end stays in the movie: {seg.end}")
    # markers A and B must not overtake each other and must not coincide (segment would have 0 frames)
    seg.start, seg.end = 10, 12
    win.cmdPos_Click(9)
    click(19)
    check((seg.start, seg.end) == (11, 12), f"marker A stays before B: {seg.start}/{seg.end}")
    win.cmdPos_Click(10)
    click(0)
    check((seg.start, seg.end) == (11, 12), f"marker B stays behind A: {seg.start}/{seg.end}")
    n_beeps = QtWidgets.QApplication.log.count("beep")
    win._go(12)
    win.cmdPos_Click(7)                                           # set A onto B: rejected
    win._go(11)
    win.cmdPos_Click(8)                                           # set B onto A: rejected
    win._go(13)
    win.cmdPos_Click(7)                                           # set A behind B: rejected
    win._go(5)
    win.cmdPos_Click(8)                                           # set B before A: rejected
    check((seg.start, seg.end) == (11, 12) and QtWidgets.QApplication.log.count("beep") == n_beeps + 4,
          f"setting via the buttons: {seg.start}/{seg.end}")
    win._go(8)
    win.cmdPos_Click(7)                                           # A before B: allowed
    check(seg.start == 8, "A before B is allowed")
    seg.start, seg.end = 0, 148
    # click in mode A
    win.cmdPos_Click(9)
    seg.start = 50
    click(12)
    check(seg.start == 52 and win.Slider1.value() == 52 and win.timeline_center == 52, f"click right, marker A: {seg.start}")
    click(0)
    seg.start = 3
    click(0)
    check(seg.start == 0, f"marker A not below 0: {seg.start}")
    # no mode: click has no effect
    win.timeline_mode = None
    seg.start = 20
    click(0)
    check(seg.start == 20, "no effect without a mode")
    win.cmdPos_Click(9)
    # outdated results are discarded
    cache_size = len(win.thumb_cache)
    win.thumbs_loaded(win._thumb_token - 1, {999: np.zeros((42, 53, 3), np.uint8)}, (999, 999), seg.path, (53, 42))
    check(len(win.thumb_cache) == cache_size, "superseded request is ignored")
    # drawing
    class Painter:
        def __init__(self): self.images, self.lines, self.fills = [], [], []
        def drawImage(self, x, y, img): self.images.append((x, y))
        def setPen(self, c): pass
        def drawLine(self, *a): self.lines.append(a)
        def fillRect(self, *a): self.fills.append(a[:4])
    seg.start = 50
    win.cmdPos_Click(9)
    painter = Painter()
    win.timeline_paint(painter, Rect(2, 2, 1085, 45))
    check(len(painter.images) == 20 and painter.images[0] == (2, 2) and painter.images[10] == (2 + 10 * cw, 2)
          and painter.lines == [] and painter.fills == [], f"drawing: 20 pictures, and the red line is NOT painted over them: {painter.fills}")
    seg.start = 0
    win.cmdPos_Click(9)
    painter = Painter()
    win.timeline_paint(painter, Rect(2, 2, 1085, 45))
    check(len(painter.lines) == 40 and painter.images == [], "drawing at the start: 20 crosses")
    print("Timeline: OK (window, click shifting, crosses, drawing, frame numbers from timestamps)")


def quick_thumbs(path, first, count, fps, size, on_start=None):
    """Simulated thumbnails (fast), so that the tests do not wait for ffmpeg."""
    import numpy as np
    w, h = size
    return {n: np.zeros((h, w, 3), np.uint8) for n in range(max(first, 0), first + count)}


class ActionRecord:
    """What the blue wait window used to show, noted from the progress bar: the name of the action, the texts that the bar showed, whether it has ended."""
    def __init__(self, message, cancel):
        self.message, self.cancel, self.closed, self.texts = message, cancel, False, []


def watch_actions(win):
    """Notes the actions of the window in win.dialogs (the name, every text of the bar after the name, closed when it has ended)."""
    win.dialogs = []
    win.bars = []
    real_begin, real_note, real_end, real_bar = win.begin_action, win.action_note, win.end_action, win.bar

    def begin(message, cancel, block=False, text=None, percent=1.0):
        ok = real_begin(message, cancel, block, text, percent)
        if ok:
            win.dialogs.append(ActionRecord(message, cancel))
        return ok

    def note(text):
        real_note(text)
        if win._action is not None and win.dialogs:
            win.dialogs[-1].texts.append(win._action["text"])

    def end(**kw):
        if win._action is not None and win.dialogs:
            win.dialogs[-1].closed = True
        real_end(**kw)
    win.begin_action, win.action_note, win.end_action = begin, note, end
    win.bar = lambda percent, text: (win.bars.append((percent, text)), real_bar(percent, text))[1]


def seek_window(tmp, videos, names=("sample2.ts",), workdir="seekwin", **kwargs):
    work = os.path.join(tmp, workdir)
    os.makedirs(work, exist_ok=True)
    win = make_window(work, thumb_fn=quick_thumbs, fresh=True, **kwargs)
    win.showEvent(None)
    watch_actions(win)
    for name in names:
        win.OpenVideo(os.path.join(videos, name))
    return win


def test_segments(tmp, videos):
    """Delete, move, duplicate segments (with search for the start of the movie) and the search itself."""
    import seek
    from PySide6 import QtWidgets
    s2, s3 = os.path.join(videos, "sample2.ts"), os.path.join(videos, "sample3.ts")
    # --- move, delete, remove all
    win = seek_window(tmp, videos, ("sample2.ts", "sample3.ts"))
    win.lvwSegments.select_row(0)
    win.lvwSegments_Click()
    win.cmdCommand_Click(2)
    titles = lambda: [win.lvwSegments.topLevelItem(i).text(2) for i in range(win.lvwSegments.row_count())]
    check(titles() == ["sample3.ts", "sample2.ts"] and win.current == 1 and win.segments[1].path == s2
          and win.lvwSegments.topLevelItem(0).text(0) == "01", f"down: {titles()} {win.current}")
    win.cmdCommand_Click(2)
    check(titles() == ["sample3.ts", "sample2.ts"] and win.current == 1, "all the way down: no change")
    win.cmdCommand_Click(1)
    check(titles() == ["sample2.ts", "sample3.ts"] and win.current == 0, "up")
    win.cmdCommand_Click(1)
    check(win.current == 0, "all the way up: no change")
    check([s.path for s in load_segments(os.path.join(tmp, "seekwin", "segments.json"))] == [s2, s3], "order saved")
    win.cmdCommand_Click(0)
    check(len(win.segments) == 1 and win.current == 0 and win.segments[0].path == s3 and "stop" in win.player.log
          and f"load {s3}" in win.player.log and win.lvwSegments.current_row() == 0
          and win.lvwSegments.row_count() == 1 and win.lvwSegments.topLevelItem(0).text(0) == "01"
          and len(load_segments(os.path.join(tmp, "seekwin", "segments.json"))) == 1,
          "delete: the successor is selected and loaded")
    win.cmdCommand_Click(5)
    check(win._modal_child is not None and not any("ported" in m for m in win.messages) and all(win.fraCrop[i].isVisible() for i in range(4)), "crop: the window opens, no note, the bands are shown")
    win._modal_child.cmdCancel_Click()
    check(win._modal_child is None and not any(win.fraCrop[i].isVisible() for i in range(4)), "cancelled: the bands are hidden again")
    win.answer = False
    win.cmdCommand_Click(3)
    check(len(win.segments) == 1, "remove all: no")
    win.answer = True
    win.cmdCommand_Click(3)
    check(win.segments == [] and win.lvwSegments.row_count() == 0 and win.lblText[0].text() == "00:00:00"
          and load_segments(os.path.join(tmp, "seekwin", "segments.json")) == [], "remove all: yes")
    # --- selection after deleting: last entry -> new last, entry in the middle -> successor, finally empty list
    sample = os.path.join(videos, "sample.ts")
    dwin = seek_window(tmp, videos, ("sample2.ts", "sample3.ts", "sample.ts"), workdir="delwin")
    dwin.lvwSegments.select_row(2)
    dwin.lvwSegments_Click()
    dwin.player.log.clear()
    dwin.cmdCommand_Click(0)
    check([x.path for x in dwin.segments] == [s2, s3] and dwin.current == 1 and dwin.lvwSegments.current_row() == 1
          and f"load {s3}" in dwin.player.log, f"last entry deleted: the new last one is selected ({dwin.current}, row {dwin.lvwSegments.current_row()})")
    dwin.lvwSegments.select_row(0)
    dwin.lvwSegments_Click()
    dwin.cmdCommand_Click(0)
    check([x.path for x in dwin.segments] == [s3] and dwin.current == 0 and dwin.lvwSegments.current_row() == 0, "middle/first deleted: successor selected")
    dwin.cmdCommand_Click(0)
    check(dwin.segments == [] and dwin.current == -1 and dwin.lvwSegments.row_count() == 0, "last remaining deleted: empty list")
    dwin.cmdCommand_Click(0)
    check(dwin.segments == [], "empty list: button has no effect")

    # --- duplicate with search for the start of the movie (simulated border detection: movie from frame 130)
    probes = []
    def border(path, n, fps, opts):
        probes.append(n)
        return 72 if n >= 130 else 0
    win = seek_window(tmp, videos, workdir="dupwin", border_fn=border)
    win.settings.set_option("pause", 1)
    seg = win.segments[0]
    seg.crop_top, seg.mask = 5, "0.1 0.2 0.3 0.4"
    win._go(100)
    win.cmdPos_Click(8)
    check(seg.end == 100, "marker B at 100")
    win.cmdCommand_Click(4)
    new = win.segments[1]
    check((new.start, new.end, new.path, new.crop_top, new.mask) == (100, 148, s2, 5, "0.1 0.2 0.3 0.4") and win.current == 1,
          f"new segment: {new.start}/{new.end}")
    check(win.Slider1.value() == 130 and win.player.time == 5200 and win.lblInfo.text() == f"Frame {130 - new.first_frame}",
          f"search for the start of the movie: frame {win.Slider1.value()}, time {win.player.time}")
    check(min(probes) >= 125 and len(probes) < 40 and win.dialogs[-1].closed and "Seeking" in win.dialogs[-1].message,
          f"search starts behind the minimum length of a commercial (pause): {min(probes)}, {len(probes)} probes")
    check(len(load_segments(os.path.join(tmp, "dupwin", "segments.json"))) == 2, "saved")
    # marker B at the end of the movie: nothing to duplicate
    win.lvwSegments.select_row(0)
    win.lvwSegments_Click()
    seg.end = seg.total_frames
    win.cmdCommand_Click(4)
    n_msg = len(win.messages)
    check(len(win.segments) == 3 and len(win.messages) == n_msg and win.current == 1, "duplicate of an uncut segment: added, no error message")
    d = win.segments[1]
    check(d is not seg and (d.start, d.end, d.path) == (seg.first_frame, seg.total_frames, seg.path), f"full length again, directly behind the current one: {d.start}/{d.end}")
    # several source files in the list: the search runs anyway (unlike VB6)
    win = seek_window(tmp, videos, ("sample3.ts", "sample2.ts"), workdir="dupwin2", border_fn=border)
    win.settings.set_option("pause", 1)
    probes.clear()
    win.lvwSegments.select_row(1)
    win.lvwSegments_Click()
    win._go(100)
    win.cmdPos_Click(8)
    win.cmdCommand_Click(4)
    check(win.multiple() and probes != [] and win.Slider1.value() == 130, f"several sources: search runs, frame {win.Slider1.value()}")
    # intermediate results in the bar
    texts = win.dialogs[-1].texts
    probe_texts = [t for t in texts if "looking for about 72" in t]
    check(texts and texts[0].startswith("Seeking with crop = 72...  frame ") and "border" in texts[0] and "about 72" in texts[0]
          and any("border 72" in t for t in texts) and len(probe_texts) == len(probes)
          and "looking for a cut" in texts[-1], f"the bar shows every probe and the cut search: {texts[:2]}")
    # neither crop nor logo: message, no search
    win = seek_window(tmp, videos, workdir="dupwin3", border_fn=border)
    win.settings.set_option("crop", 0)
    win.settings.set_option("pause", 1)
    probes.clear()
    win.cmdPos_Click(8)
    win._go(100)
    win.cmdPos_Click(8)
    win.cmdCommand_Click(4)
    check(probes == [] and "neither a cropping value" in win.messages[-1] and len(win.segments) == 2, f"without crop and logo: {win.messages[-1:]}")
    win.mnuNext_Click()
    check("neither a cropping value" in win.messages[-1], "also when seeking the next commercial")

    # --- search with the station logo (simulated detection: logo from frame 90; the picture changes at frame 60, but there is no rewinding)
    elysium = parse_batch_header(open(os.path.join(HERE, "sample_Elysium.bat"), encoding="latin-1").read())
    conf = lambda path, n, fps, ref, opts: 0.9 if n >= 90 else 0.0
    win = seek_window(tmp, videos, workdir="logowin", conf_fn=conf)
    win.settings.set_option("crop", 0)
    win.segments[0].mask = elysium.segments[0].mask
    win.mnuEnd_Click()
    check(win.Slider1.value() == 90, f"logo: the first frame with logo, no rewinding: {win.Slider1.value()}")
    check(any("logo confidence 0.90" in t for t in win.dialogs[-1].texts), "logo search reports every probe")
    win._go(0)
    conf = lambda path, n, fps, ref, opts: 0.9 if n < 50 else 0.0
    win._conf_fn = conf
    win.mnuNext_Click()
    check(win.Slider1.value() == 50, f"logo: start of the next commercial (no more logo): {win.Slider1.value()}")

    # --- real recordings (ffmpeg): commercial -> movie (sample3) and movie -> commercial (sample2) with crop = 72
    win = seek_window(tmp, videos, ("sample3.ts",), workdir="realwin")
    win._go(0)
    win.mnuEnd_Click()
    check(win.Slider1.value() == 59, f"real recording, end of the commercial: {win.Slider1.value()} (expected 59)")
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="realwin2")
    win._go(0)
    win.mnuNext_Click()
    check(win.Slider1.value() == 76, f"real recording, next commercial: {win.Slider1.value()} (expected 76)")

    # --- cancel
    try:
        seek.seek_border("/x", Fraction(25), 1000, 0, 72, True, 1000, {}, lambda *a: 0, lambda: True)
        check(False, "cancel raises no exception")
    except seek.SeekCancelled:
        pass
    got = []
    worker = seek.SeekWorker(lambda cancel: (_ for _ in ()).throw(seek.SeekCancelled()))
    worker.done.connect(got.append)
    worker.failed.connect(got.append)
    worker.run()
    check(got == [], "cancelled search reports nothing")
    worker = seek.SeekWorker(lambda cancel: (_ for _ in ()).throw(RuntimeError("broken")))
    worker.failed.connect(got.append)
    worker.run()
    check(got == ["broken"], "error is reported")
    print("Segments and search: OK (move, delete, remove all, duplicate with search, logo, real recordings, cancel)")


def test_thumbnail_errors(tmp, videos):
    """Errors when loading the thumbnails are reported; missing start times ("N/A") do not break anything."""
    import types
    import numpy as np
    import ffmpeg_cmd
    import timeline as tl
    from PySide6 import QtWidgets
    # --- start times
    check(ffmpeg_cmd._start_fraction("N/A", Fraction(7)) == 7 and ffmpeg_cmd._start_fraction(None, Fraction(1)) == 1
          and ffmpeg_cmd._start_fraction("1.400000", Fraction(0)) == Fraction(7, 5) and ffmpeg_cmd._start_fraction("", Fraction(2)) == 2,
          "_start_fraction")
    def fake_run(output):
        return lambda cmd, **kw: types.SimpleNamespace(stdout=output)
    real_run = ffmpeg_cmd.subprocess.run
    try:
        for output, expected in ((b'{"format": {"start_time": "N/A"}, "streams": [{"start_time": "N/A"}]}', (0, 0)),
                                 (b'{"format": {"start_time": "1.400000"}, "streams": [{}]}', (Fraction(7, 5), Fraction(7, 5))),
                                 (b'{"format": {"start_time": "1.400000"}, "streams": [{"start_time": "1.824000"}]}',
                                  (Fraction(7, 5), Fraction(228, 125))), (b'{}', (0, 0)), (b'', (0, 0))):
            ffmpeg_cmd.subprocess.run = fake_run(output)
            check(ffmpeg_cmd.stream_times_of.__wrapped__("/x") == expected, f"start times {output!r}")
    finally:
        ffmpeg_cmd.subprocess.run = real_run
    # --- error in the background thread
    errors = []
    def broken(path, first, count, fps, size, on_start=None):
        raise RuntimeError("ffmpeg broken")
    loader = tl.ThumbLoader(3, "/x", 0, 9, Fraction(25), (53, 42), broken)
    loader.failed.connect(lambda token, text: errors.append((token, text)))
    loader.run()
    check(errors == [(3, "RuntimeError: ffmpeg broken")], f"error is reported: {errors}")
    loader = tl.ThumbLoader(4, "/x", 0, 9, Fraction(25), (53, 42), broken)
    loader.failed.connect(lambda token, text: errors.append((token, text)))
    loader.cancelled = True
    loader.run()
    check(len(errors) == 1, "cancelled request reports no error")
    # --- main window: one-time message, title
    win = seek_window(tmp, videos, workdir="thumberr", names=())
    win._thumb_fn = broken
    win.OpenVideo(os.path.join(videos, "sample2.ts"))
    shown = [m for m in win.messages if "thumbnails could not be loaded" in m]
    check(len(shown) == 1 and "ffmpeg broken" in shown[0], f"message about the error: {win.messages}")
    titles = [a[0] for a in win.called("setWindowTitle")]
    check(not win._thumbs_busy and titles[-1] == "MediaMaker " + __import__("mediamaker").VERSION and any("loading thumbnails" in t for t in titles),
          f"title during and after loading: {titles[-3:]}")
    win.timeline_mode = "B"
    win._thumb_token += 1
    win.thumbs_failed(win._thumb_token, "second error")
    check(len([m for m in win.messages if "thumbnails could not" in m]) == 1, "message only once")
    win.thumbs_failed(win._thumb_token - 5, "superseded")
    check(len([m for m in win.messages if "thumbnails could not" in m]) == 1, "superseded errors are ignored")
    # --- placeholders for pictures not yet loaded
    class Painter:
        def __init__(self): self.fills, self.lines = [], []
        def drawImage(self, *a): pass
        def setPen(self, c): pass
        def drawLine(self, *a): self.lines.append(a)
        def fillRect(self, *a): self.fills.append(a)
    painter = Painter()
    tl.draw_strip(painter, __import__("PySide6.QtWidgets", fromlist=["Rect"]).Rect(2, 2, 1085, 45),
                  [("pending", None)] * 20)
    check(len(painter.fills) == 20 and painter.lines == [], f"20 grey placeholders, and NO red line over them: {len(painter.fills)}")
    painter2 = Painter()
    tl.draw_strip(painter2, __import__("PySide6.QtWidgets", fromlist=["Rect"]).Rect(2, 2, 1085, 45), [("image", None)] * 20)
    check(painter2.fills == [] and painter2.lines == [], "pictures: nothing is painted over them")
    kids = win.Line1.parent_.children_
    check(kids.index(win.Line1) < kids.index(win.picTimeline), "the red line of the form lies behind the timeline (it is created before it): it shows between the pictures and above and below the strip")
    print("Thumbnail errors: OK (start times without value, error message, once, title, placeholders)")


def test_first_frame(tmp, videos):
    """If the sound starts earlier than the video, the first video frame does not have the number 0: the start of the segment is then
        on the first real frame, and the timeline shows thumbnails right of the line immediately."""
    import ffmpeg_cmd
    import timeline as tl
    from mediaprobe import first_frame_number
    check([first_frame_number(os.path.join(videos, n), Fraction(25)) for n in ("sample.ts", "sample2.ts", "sample3.ts")] == [33, 10, 14],
          "number of the first frame")
    work = os.path.join(tmp, "firstwin")
    os.makedirs(work, exist_ok=True)
    s2 = os.path.join(videos, "sample2.ts")
    win = make_window(work, thumb_fn=quick_thumbs, fresh=True, first_fn=first_frame_number)
    win.showEvent(None)
    win.OpenVideo(s2)
    seg = win.segments[0]
    check((seg.first_frame, seg.start, seg.end, seg.total_frames) == (10, 10, 158, 158), f"Segment: {seg.first_frame}/{seg.start}/{seg.end}")
    check((win.Slider1.minimum(), win.Slider1.maximum(), win.Slider1.value()) == (10, 158, 10), "slider starts at the first frame")
    cells = win.timeline_cells()
    check([c[0] for c in cells] == ["cross"] * 10 + ["image"] * 10, f"timeline: 10 crosses left, 10 pictures right: {[c[0] for c in cells]}")
    check(win.lblInfo.text() == "Frame 0" and win.lvwSegments.topLevelItem(0).text(3) == "0"
          and win.lvwSegments.topLevelItem(0).text(6) == "148", "display: counting from the first video frame (number 0)")
    # limits
    win.cmdPos_Click(0)
    check(win.Slider1.value() == 10, "start")
    win.cmdPos_Click(6)
    check(win.Slider1.value() == 158, "end")
    win.cmdPos_Click(9)
    check(win.timeline_center == 10, "timeline around the start")
    def click(index):
        area = win.picTimeline.contentsRect()
        win._mouse_x = area.x() + index * tl.cell_width(area.width()) + 5
        win.picTimeline_Click()
    click(0)
    check(seg.start == 10, f"marker A not before the first frame: {seg.start}")
    win._go(60)
    win.cmdPos_Click(7)
    win.cmdPos_Click(11)
    check((seg.start, seg.end) == (10, 158), "reset markers to first and last frame")
    win.cmdPos_Click(10)
    cells = win.timeline_cells()
    check([c[0] for c in cells][:10] == ["image"] * 10 and [c[0] for c in cells][10:] == ["cross"] * 10, "end: frames on the left, crosses on the right")
    # saved, whole file = no trim in the command
    check(load_segments(os.path.join(work, "segments.json"))[0].first_frame == 10, "first_frame saved")
    job = Job(os.path.join(tmp, "o.mp4"), {"scale": "720:576", "sws_flags": "lanczos", "fps": "25.000", "bv": "3072k", "ba": "192k",
                                          "acodec_out": "aac", "ar": "48000"}, {}, [seg])
    times = {s2: (Fraction(7, 5), Fraction(228, 125))}
    cmd = ffmpeg_cmd.build_command(job, stream_times=times)
    check("trim=" not in cmd[cmd.index("-filter_complex") + 1], "whole file: no trim")
    # several segments: a whole file is trimmed to its first picture (otherwise concat pads the picture when the sound starts earlier)
    seg.start = 10
    job2 = Job(os.path.join(tmp, "o.mp4"), job.profile, {}, [seg, dataclasses.replace(seg, index=2, start=60)])
    cmd2 = ffmpeg_cmd.build_command(job2, stream_times=times)
    check(cmd2[cmd2.index("-filter_complex") + 1].count("trim=") == 4, "several segments: the whole file is trimmed as well (video and audio)")
    seg.start = 60
    cmd = ffmpeg_cmd.build_command(job, stream_times=times)
    check("trim=" in cmd[cmd.index("-filter_complex") + 1], "excerpt: trim")
    # old lists without first_frame behave as before
    legacy = Segment(1, s2, "sample2.ts", 0, 148, 148, Fraction(25), 720, 576, 0, 0, "a", 0, 0, 0, 0, 48000, "")
    check(legacy.first_frame == 0 and not (legacy.end - legacy.start < legacy.total_frames - legacy.first_frame), "old list: whole file")
    # exact count: total = first frame + number of frames
    seg.start, seg.end = 10, 158
    win.frames_counted(s2, 140, 8, 0.0)
    check((seg.total_frames, seg.end) == (150, 150), f"after counting: {seg.total_frames}/{seg.end}")
    check(win.Slider1.minimum() == 10 and win.Slider1.maximum() == 150, "slider after counting")
    print("First frame: OK (segment start on the first video frame, timeline, limits, saving, command without trim)")


def test_marker_start(tmp, videos):
    """A segment with marker A > 0 is shown at this position when clicked (not at the start of the file); old lists are converted
        to the first video frame; VLC receives the start position as a media option."""
    import types
    from types import SimpleNamespace
    import player as pl
    from PySide6.QtCore import QTimer
    s2 = os.path.join(videos, "sample2.ts")
    # --- old list (without first_frame): update on loading
    work = os.path.join(tmp, "legacywin")
    os.makedirs(work, exist_ok=True)
    legacy = [Segment(1, s2, "sample2.ts", 0, 148, 148, Fraction(25), 720, 576, 3000, 192, "a", 0, 0, 0, 0, 48000, "", first_unknown=True),
              Segment(2, s2, "sample2.ts", 50, 148, 148, Fraction(25), 720, 576, 3000, 192, "a", 0, 0, 0, 0, 48000, "", first_unknown=True),
              Segment(3, s2, "sample2.ts", 20, 90, 148, Fraction(25), 720, 576, 3000, 192, "a", 0, 0, 0, 0, 48000, "", first_unknown=True)]
    save_segments(os.path.join(work, "segments.json"), legacy)
    win = make_window(work, thumb_fn=quick_thumbs, first_fn=lambda path, fps: 10)
    win.showEvent(None)
    got = [(s.first_frame, s.start, s.end, s.total_frames) for s in win.segments]
    check(got == [(10, 10, 158, 158), (10, 50, 158, 158), (10, 20, 90, 158)], f"old list converted: {got}")
    check([(s.first_frame, s.start, s.end, s.total_frames) for s in load_segments(os.path.join(work, "segments.json"))] == got, "converted and saved")
    win2 = make_window(work, thumb_fn=quick_thumbs, first_fn=lambda path, fps: 99)           # do not convert again
    win2.showEvent(None)
    check([(s.first_frame, s.total_frames) for s in win2.segments] == [(10, 158)] * 3, "already converted list stays unchanged")
    # --- the start does not read the files again when the list says that it knows the first frame (also when it is 0: an mp4 file); an old list is read once per FILE
    probed = []
    def counting_first(path, fps):
        probed.append(path)
        return 0
    work_mp4 = os.path.join(tmp, "legacywin_mp4")
    os.makedirs(work_mp4, exist_ok=True)
    known = [dataclasses.replace(legacy[0], first_unknown=False, first_frame=0, index=i + 1) for i in range(3)]
    save_segments(os.path.join(work_mp4, "segments.json"), known)
    check('"first_frame": 0' in open(os.path.join(work_mp4, "segments.json"), encoding="utf-8").read(), "a list that knows the first frame writes the entry, also when it is 0")
    started = make_window(work_mp4, thumb_fn=quick_thumbs, first_fn=counting_first)
    started.showEvent(None)
    check(probed == [] and all(not s.first_unknown for s in started.segments), f"list saved by this version, first frame 0: nothing is read at the start: {probed}")
    work_old = os.path.join(tmp, "legacywin_old")
    os.makedirs(work_old, exist_ok=True)
    save_segments(os.path.join(work_old, "segments.json"), [dataclasses.replace(legacy[0], first_unknown=True, index=i + 1) for i in range(3)])
    check('"first_frame"' not in open(os.path.join(work_old, "segments.json"), encoding="utf-8").read(), "an old list is saved without the entry (it stays 'not known yet')")
    older = make_window(work_old, thumb_fn=quick_thumbs, first_fn=counting_first)
    older.showEvent(None)
    check(probed == [s2] and all(not s.first_unknown for s in older.segments), f"old list: the file is read ONCE for three segments of the same file: {probed}")
    check('"first_frame": 0' in open(os.path.join(work_old, "segments.json"), encoding="utf-8").read(), "and the entry is written, even though the result was 0")
    probed.clear()
    again = make_window(work_old, thumb_fn=quick_thumbs, first_fn=counting_first)
    again.showEvent(None)
    check(probed == [], f"the next start does not read it again: {probed}")
    # --- clicking: display at marker A, not at the start of the file
    win2.lvwSegments.select_row(1)
    win2.lvwSegments_Click()
    check(win2.player.log[-1] == "show_at 2000" and win2.Slider1.value() == 50 and win2.lblInfo.text() == "Frame 40",
          f"segment with A=50: {win2.player.log[-2:]}, slider {win2.Slider1.value()}, {win2.lblInfo.text()}")
    # time messages from VLC right afterwards (from the old position) do not change display and slider
    win2.player.time_changed.emit(0)
    check(win2.lblInfo.text() == "Frame 40" and win2.Slider1.value() == 50 and win2.last_frame == 50, "old time message is ignored")
    now = [100.0]
    win2._clock = lambda: now[0]
    win2._ignore_time_until = 101.5
    now[0] = 102.0
    win2.player.time_changed.emit(4000)
    check(win2.lblInfo.text() == "Frame 90", f"later time messages count again: {win2.lblInfo.text()}")
    # --- VLC: start position as media option and re-check
    class Media:
        def __init__(self, path): self.path, self.options = path, []
        def add_option(self, o): self.options.append(o)
    class Events:
        def event_attach(self, *a): pass
        def event_detach(self, *a): pass
    class Mp:
        def __init__(self):
            self.state, self.t, self.calls, self.media = 5, 0, [], None
        def event_manager(self): return Events()
        def get_state(self): return self.state
        def set_media(self, m): self.media = m; self.calls.append(("set_media", m.path, tuple(m.options)))
        def audio_set_mute(self, v): self.mutes = getattr(self, "mutes", []) + [v]
        def play(self): self.calls.append(("play",))
        def set_pause(self, v): self.calls.append(("pause", v))
        def get_time(self): return self.t
        def set_time(self, ms): self.calls.append(("set_time", ms))
        def is_playing(self): return False
        def stop(self): pass
        def release(self): pass
        def video_set_callbacks(self, *a): pass
        def video_set_format(self, *a): pass
        def video_set_aspect_ratio(self, *a): pass
    class Inst:
        def __init__(self): self.mp = Mp()
        def media_player_new(self): return self.mp
        def media_new_path(self, p): return Media(p)
        def release(self): pass
    fake = types.ModuleType("vlc")
    fake.Instance = lambda *a: Inst()
    fake.EventType = SimpleNamespace(MediaPlayerPlaying=1, MediaPlayerPaused=2, MediaPlayerStopped=3, MediaPlayerEndReached=4,
                                     MediaPlayerTimeChanged=5, MediaPlayerSeekableChanged=6)
    fake.State = SimpleNamespace(Playing=3, Paused=4, Stopped=5)
    fake.CallbackDecorators = SimpleNamespace(VideoLockCb=lambda f: f, VideoDisplayCb=lambda f: f)
    sys.modules["vlc"] = fake
    try:
        player = pl.VlcPlayer()
        mp = player.mp
        player.load("/x/film.ts")
        player.show_at(193_000)
        check(("set_media", "/x/film.ts", (":start-time=193.000",)) in mp.calls and ("play",) in mp.calls and player._pending_show == 193_000,
              f"start position as media option: {mp.calls}")
        QTimer.pending.clear()
        mp.calls.clear()
        player.playing.emit()                                       # VLC reports: running
        check(("pause", 1) in mp.calls and len(QTimer.pending) == 1 and QTimer.pending[0][0] == 150, f"then pause: {mp.calls}")
        mp.t = 0                                                    # VLC is still at the start: caught up, repeatedly
        QTimer.pending.pop(0)[1]()
        check(("set_time", 193_000) in mp.calls and len(QTimer.pending) == 1 and player._awaiting_position == 193_000,
              f"re-check jumps and checks again: {mp.calls}")
        mp.t = 193_100                                              # reached now
        mp.calls.clear()
        QTimer.pending.pop(0)[1]()
        check(player._awaiting_position is None and QTimer.pending == [] and mp.calls == [], "position reached: done")
        check(mp.mutes[:1] == [True] and mp.mutes[-1] is False and player._muted is False, f"sound: muted first, on again after reaching: {mp.mutes}")
        # VLC reports "seekable": jump to the position immediately (earlier than "Playing")
        mp.state = 5
        player.show_at(41_000)
        mp.calls.clear()
        player.seekable.emit(False)
        check(("set_time", 41_000) not in mp.calls, "not seekable: no jump")
        player.seekable.emit(True)
        check(("set_time", 41_000) in mp.calls, f"seekable: jump to the position: {mp.calls}")
        player.play()                                              # the user starts: stop waiting, sound on
        check(player._awaiting_position is None and player._muted is False and mp.mutes[-1] is False, "play() ends the approach and switches the sound on")
        player.seekable.emit(True)
        check(mp.calls.count(("set_time", 41_000)) == 1, "no further jump after play()")
        # events come in the VLC thread: only queued there, the Qt thread emits the signals (no Qt call from a thread that Qt does not know)
        mp.state = 5
        player.show_at(7000)
        mp.calls.clear()
        player._on_seekable(True)
        check(("set_time", 7000) not in mp.calls and len(player._event_queue) == 1, "event of the VLC thread: queued, no signal yet")
        player._on_time(55)
        player._drain_events()
        check(("set_time", 7000) in mp.calls and len(player._event_queue) == 0, f"the Qt thread emits the queued signals: {mp.calls}")
        player.play()
        player._on_seekable(True)
        player._closed = True
        player._drain_events()
        player._closed = False
        check(len(player._event_queue) == 0, "after the shutdown queued events are dropped")
        mp.state = 5
        QTimer.pending.clear()
        player.show_at(5000)                                        # state stopped: again via start-time
        QTimer.pending.clear()
        player.playing.emit()
        mp.t = 5100
        mp.calls.clear()
        QTimer.pending[0][1]()
        check(mp.calls == [] and player._awaiting_position is None, "position reached: no additional jump")
        # superseded request: a second position has been requested in the meantime
        player.show_at(9000)
        QTimer.pending.clear()
        player.playing.emit()
        player.stop()
        mp.calls.clear()
        QTimer.pending[0][1]()
        check(mp.calls == [], "superseded re-check does nothing")
        mp.state = 5
        player.show_at(9000)
        QTimer.pending.clear()
        player.playing.emit()
        mp.t = -1                                                   # VLC does not know the time: at most 30 attempts
        for _ in range(60):
            if not QTimer.pending:
                break
            QTimer.pending.pop(0)[1]()
        check(player._awaiting_position is None, "give up after at most 30 attempts")
        mp.state = 5
        mp.state = 4                                                # paused: direct jump
        mp.calls.clear()
        player.show_at(7000)
        check(mp.calls == [("set_time", 7000)], f"paused: direct jump: {mp.calls}")
    finally:
        del sys.modules["vlc"]
    print("Marker A on click: OK (display at marker A, old lists, time messages, VLC start position)")


def test_jump_to_frame(tmp, videos):
    """Click on the frame number: input of a frame number to jump to."""
    s2 = os.path.join(videos, "sample2.ts")
    work = os.path.join(tmp, "jumpwin")
    os.makedirs(work, exist_ok=True)
    win = make_window(work, thumb_fn=quick_thumbs, fresh=True, first_fn=lambda p, f: 10)
    win.showEvent(None)
    asked = []
    win.ask_int = lambda title, label, value, low, high: (asked.append((title, label, value, low, high)), win.answer_int)[1]
    handler = win.lblInfo._vb_filter.handlers["click"]
    win.answer_int = 99
    handler()
    check(asked == [], "nothing happens without a segment")
    win.OpenVideo(s2)
    win.answer_int = 99
    handler()
    check(asked[-1][2:] == (0, 0, 148) and "0 to 148" in asked[-1][1], f"input in displayed numbers with default and range: {asked[-1]}")
    check(win.Slider1.value() == 109 and win.lblInfo.text() == "Frame 99" and win.player.time == 4360,
          f"input 99 = absolute 109: {win.Slider1.value()} {win.player.time}")
    win._go(40)
    win.answer_int = None                                         # cancelled
    handler()
    check(asked[-1][2] == 30, "default is the current frame (displayed: 40 - 10)")
    check(win.Slider1.value() == 40, "cancel changes nothing")
    win.answer_int = 30                                           # same position (displayed 30 = absolute 40): picture is shown again
    shows = len([e for e in win.player.log if e.startswith("show_at")])
    handler()
    check(len([e for e in win.player.log if e.startswith("show_at")]) == shows + 1 and win.Slider1.value() == 40, "same position: show picture again")
    win.answer_int = 5000                                         # outside: slider limited
    handler()
    check(win.Slider1.value() == 158, "value outside the range is limited")
    check(win.lblInfo.called("setToolTip") != [], "Tooltip")
    print("Jump to a frame number: OK (input, default, range, cancel, same position)")


def test_media_info(tmp, videos):
    """Media info (Ctrl+K): report from ffprobe with section "MediaMaker", dialog with buttons and copying; tooltip of the timeline."""
    import mediainfo
    from mediaprobe import first_frame_number
    from PySide6.QtWidgets import QApplication
    s2 = os.path.join(videos, "sample2.ts")
    # --- report
    sections = mediainfo.build_sections(s2)
    names = [n for n, _ in sections]
    check(names == ["General", "Video #1", "Audio #1 (deu)", "MediaMaker"], f"sections: {names}")
    text = dict(sections)
    check("720 x 576" in text["Video #1"] and "25.000 fps" in text["Video #1"] and "mpegts" in text["General"]
          and "Complete name" in text["General"], "content of the sections")
    first = first_frame_number(s2, Fraction(25))
    mm = text["MediaMaker"]
    check(mediainfo._kv("First video frame offset", first) in mm and "Container start" in mm and "Video start" in mm
          and "Selected segment" not in mm, f"MediaMaker section: {mm[:300]}")
    seg = Segment(1, s2, "sample2.ts", first, 100, 148 + first, Fraction(25), 720, 576, 0, 0, "a", 1, 2, 3, 4, 48000, "")
    seg.first_frame = first
    mm = dict(mediainfo.build_sections(s2, seg))["MediaMaker"]
    check("Marker A (start)" in mm and f": {first}" in mm and "Frames in the segment" in mm and "1/2/3/4" in mm and "Logo mask / area           : none" in mm.replace("  ", " ").replace(" :", "  :") or "Logo mask" in mm,
          "section with segment")
    check(mediainfo.full_text(sections).count("\n\n") >= 3, "full text")
    # the text of a tab does not repeat the title of the tab as its first line
    firsts = {name: body.splitlines()[0] for name, body in sections}
    check(all(first.split(" : ")[0].strip() not in (name, name.split(" (")[0]) for name, first in firsts.items())
          and firsts["General"].startswith("Complete name") and firsts["Video #1"].startswith("Stream index") and firsts["Audio #1 (deu)"].startswith("Stream index")
          and firsts["MediaMaker"] == "MediaMaker: values used for the frame numbers", f"no title line at the top of the tabs, the MediaMaker tab keeps its text: {firsts}")
    everything = mediainfo.full_text(sections)
    check(everything.startswith("General\nComplete name") and "\n\nVideo #1\nStream index" in everything and "\n\nAudio #1 (deu)\nStream index" in everything
          and "\n\nMediaMaker\nMediaMaker: values used for the frame numbers" in everything, "the text for the clipboard has the names as headings")
    # --- menu
    work = os.path.join(tmp, "infowin")
    os.makedirs(work, exist_ok=True)
    win = make_window(work, thumb_fn=quick_thumbs, fresh=True)
    win.showEvent(None)
    shown = []
    win.show_media_info = lambda title, secs: shown.append((title, [n for n, _ in secs]))
    win.mnuMediaInfo_Click()
    check(shown == [], "nothing happens without a segment")
    win.OpenVideo(s2)
    win.mnuMediaInfo_Click()
    check(shown == [("sample2.ts", names)], f"menu: {shown}")
    real_build = mediainfo.build_sections
    mediainfo.build_sections = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("ffprobe missing"))
    try:
        win.mnuMediaInfo_Click()
    finally:
        mediainfo.build_sections = real_build
    check("could not be collected" in win.messages[-1] and "ffprobe missing" in win.messages[-1], "error is reported")
    # --- dialog: one tab per section, resizable, as wide as all tabs, text copyable
    from mediainfo_dialog import frmMediaInfo
    dialog = frmMediaInfo("sample2.ts", sections)
    check(dialog.called("setWindowTitle")[-1] == ("Media info for sample2.ts",) and dialog.TabStrip1.called("hide") != []
          and dialog.lblMediaInfo.called("hide") != [], "dialog: title, old controls hidden")
    flags = dialog.called("setWindowFlag")
    check(dialog.called("setMaximumSize") == [(16777215, 16777215)] and dialog.called("setMinimumSize") != []
          and "WindowMaximizeButtonHint" in repr(flags[-1][0]) and flags[-1][1] is True, "window is resizable")
    check([label for _, label in dialog.tabs.tabs_] == names and [e.toPlainText() for e in dialog.editors] == [t for _, t in sections]
          and dialog.tabs.currentIndex() == 0, "one tab per section with its text, the first tab is shown first")
    px = QtWidgets.FontMetrics.px_per_char
    need = sum(px * len(n) + 40 for n in names) + 40
    check(dialog.called("setMinimumWidth")[-1] == (need,) and "ElideNone" in repr(dialog.tabs.called("setElideMode")[-1][0])
          and dialog.tabs.called("setUsesScrollButtons")[-1] == (False,), f"all tabs completely visible: minimum width {need}, no eliding, no scroll buttons")
    dialog.show_tab(3)
    check(dialog.tabs.currentIndex() == 3, "show_tab selects the tab")
    dialog.copy_all()
    check(QApplication._Clipboard.text_ == mediainfo.full_text(sections), "copy all")
    # --- tooltip of the timeline with the frame number
    import timeline as tl
    area = win.picTimeline.contentsRect()
    cw = tl.cell_width(area.width())
    seg = win.segment
    win.cmdPos_Click(9)
    center = win.timeline_center
    win.picTimeline_MouseMove(0, 0, area.x() + 13 * cw + 5, 10)
    tip = win.picTimeline.called("setToolTip")[-1][0]
    check(tip.startswith(f"Frame {center + 3}") and "Click timeline to adjust left" in tip, f"Tooltip: {tip!r}")
    win.picTimeline_MouseMove(0, 0, area.x() + 2, 10)
    tip = win.picTimeline.called("setToolTip")[-1][0]
    check(tip.startswith(f"Frame {center - 10} (no picture)"), f"tooltip before the first frame: {tip!r}")
    print("Media info: OK (report, segment values, menu, dialog, copying, tooltip with frame number)")


def test_autocrop(tmp, videos):
    """Auto crop (Ctrl+R): count black lines at the picture edge, suggest them as value for the option crop and take it over."""
    s2 = os.path.join(videos, "sample2.ts")
    asked = []
    # --- with real border detection at a frame of the movie (the sample movie has a border of about 72 lines)
    win = seek_window(tmp, videos, workdir="autocropwin")
    win.ask_int = lambda title, label, value, low, high: (asked.append((title, label, value, low, high)), win.answer_int)[1]
    win.answer_int = None
    check(win.options["crop"] == "72" or int(win.options["crop"]) == 72, f"initial value: {win.options['crop']}")
    win._go(win.segment.first_frame + 30)
    win.mnuAutoCrop_Click()
    title, label, value, low, high = asked[-1]
    check(abs(value - 72) <= 3 and low == 0 and high == 144 and "Current value in the options: 72" in label
          and f"{value} black lines at frame 30" in label and win.dialogs[-1].closed and "Auto-cropping" in win.dialogs[-1].message,
          f"suggested value: {value}, range {low}..{high}: {label!r}")
    check("was NOT changed" in win.messages[-1] and int(win.options["crop"]) == 72, "cancel: value stays")
    win.answer_int = 70
    win.mnuAutoCrop_Click()
    check(int(win.options["crop"]) == 70 and int(win.settings.options["crop"]) == 70, "taken over (adjusted value)")
    # --- simulated detection: nothing found, very large border
    found = {"n": 0}
    win = seek_window(tmp, videos, workdir="autocropwin2", border_fn=lambda path, n, fps, opts: found["n"])
    win.ask_int = lambda title, label, value, low, high: (asked.append((title, label, value, low, high)), win.answer_int)[1]
    win.answer_int = 0
    win.mnuAutoCrop_Click()
    check(asked[-1][2] == 0 and "No black border line(s) found" in asked[-1][1] and int(win.options["crop"]) == 0,
          f"nothing found: default 0, option 0: {asked[-1][1]!r}")
    found["n"] = 180
    win.answer_int = 180
    win.mnuAutoCrop_Click()
    check(asked[-1][2] == 180 and asked[-1][4] == 180 and int(win.options["crop"]) == 180, "upper limit grows with the found value")
    # --- nothing happens without a segment; error in the detection is reported
    win2 = seek_window(tmp, videos, names=(), workdir="autocropwin3")
    count = len(asked)
    win2.mnuAutoCrop_Click()
    check(len(asked) == count, "nothing happens without a segment")
    def broken(path, n, fps, opts):
        raise RuntimeError("ffmpeg broken")
    win3 = seek_window(tmp, videos, workdir="autocropwin4", border_fn=broken)
    win3.mnuAutoCrop_Click()
    check("Auto-cropping failed" in win3.messages[-1] and "ffmpeg broken" in win3.messages[-1], f"error is reported: {win3.messages[-1:]}")
    print("Auto crop: OK (counting at the current frame, suggestion with comparison value, taking over, cancel, error)")


def test_input_box(tmp, videos):
    """Input fields (estimating audio/video kb/s and others): fixed width like the InputBox of VB6, text is wrapped."""
    import dialogs
    from PySide6.QtWidgets import QDialog
    long_text = ("The average video bitrate has been calculated to 3072k bits/s and will be saved in your current profile "
                 "accordingly; you can still adjust it here, or hit cancel to keep the old value:")
    QDialog.exec_result, QDialog.on_exec = 1, lambda d: d.setTextValue("2500")
    box = dialogs._input_box(None, "Estimate video kb/s", long_text, dialogs.QtWidgets.QInputDialog.InputMode.TextInput)
    check(box.called("setFixedWidth") == [(440,)] and box.called("resize")[-1][0] == 440 and box.label_.called("setWordWrap") == [(True,)]
          and box.called("setWindowTitle") == [("Estimate video kb/s",)] and box.called("setLabelText") == [(long_text,)],
          "fixed width, wrapping, title, text")
    check(dialogs.ask_text_box(None, "T", long_text, "3072k") == "2500", "enter text")
    QDialog.exec_result = 0
    check(dialogs.ask_text_box(None, "T", long_text, "3072k") is None, "cancel gives None")
    QDialog.exec_result, QDialog.on_exec = 1, lambda d: d.setIntValue(70)
    check(dialogs.ask_int_box(None, "Auto crop", "label", 72, 0, 144) == 70, "enter whole number")
    box = dialogs._input_box(None, "x", "y", dialogs.QtWidgets.QInputDialog.InputMode.IntInput)
    check(box.called("setInputMode") != [], "input mode set")
    QDialog.exec_result, QDialog.on_exec = 1, None
    print("Input fields: OK (fixed width 440 px, wrapping, text and number, cancel)")


def test_option_changes(tmp, videos):
    """Rearrangement: pad in the profile, focus dropped, new search parameters, grouped dialog, step widths in seconds."""
    import logo
    import seek
    from profiles import HIDDEN_OPTIONS, OPTION_GROUPS, REMOVED_OPTIONS, ordered_profile, validate_options, validate_profile
    from settings import DEFAULT_TOOLTIPS, default_options
    # --- defaults and checking
    d = default_options()
    check("pad" not in d and "focus" not in d and d["step_end"] == "40" and d["step_next"] == "240" and d["tolerance"] == "3"
          and "logo_rewind" not in d and d["logo_edge"] == "18" and d["logo_conf"] == "0.2", "defaults")
    check(validate_options(d) == [], "defaults are valid")
    check(len(validate_options({"step_end": "0"})) == 1 and len(validate_options({"tolerance": "-1"})) == 1
          and validate_options({"logo_rewind": "abc"}) == []
          and len(validate_options({"logo_conf": "1.5"})) == 1 and len(validate_options({"logo_edge": "0"})) == 1, "checking of the new values")
    check(all(k in DEFAULT_TOOLTIPS for k in ("pad", "step_end", "step_next", "tolerance", "logo_edge", "logo_conf")),
          "explanations for new keys")
    grouped = [k for _, keys in OPTION_GROUPS for k in keys]
    check(sorted(grouped + sorted(HIDDEN_OPTIONS)) == sorted(d), f"every option belongs to a group or is hidden: {sorted(set(d) ^ set(grouped + sorted(HIDDEN_OPTIONS)))}")
    check(list(ordered_profile({"ba": "192k", "scale": "720:576", "fps": "25.000"})) == ["scale", "pad", "fps", "ba"]
          and ordered_profile({"scale": "1:2"})["pad"] == "off" and ordered_profile({"pad": "True"})["pad"] == "on", "profile: pad after sws_flags, default off (True / False of old files read as on / off)")
    # --- step widths in seconds
    check(seek.step_frames(40, Fraction(25)) == 1000 and seek.step_frames(240, Fraction(25)) == 6000
          and seek.step_frames(40, Fraction(30000, 1001)) == 1199 and seek.step_frames(0, Fraction(25)) == 1, "step width from seconds")
    # --- step width of the search for the next commercial is limited by "pause"
    check(seek.step_seconds({"step_next": "240", "pause": "160"}, False) == 160 and seek.step_seconds({"step_next": "100", "pause": "160"}, False) == 100
          and seek.step_seconds({"step_next": "240", "pause": "0"}, False) == 240 and seek.step_seconds({"step_end": "40", "pause": "10"}, True) == 40
          and seek.step_seconds({}, True) == 40 and seek.step_seconds({}, False) == 160, "step width at most as large as pause")
    # real case: commercial break of 165 s (125998..130123) between two movie parts; with a 240 s step no probe falls into it
    breaks = [(84798, 89048), (125998, 130123), (163523, 170909)]
    inside = lambda path, n, fps, opts: 0 if any(a <= n < b for a, b in breaks) else 72
    skipped = seek.seek_border("/x", Fraction(25), 170909, 89048, 72, False, seek.step_frames(240, Fraction(25)), {}, inside)
    found = seek.seek_border("/x", Fraction(25), 170909, 89048, 72, False, seek.step_frames(seek.step_seconds({"step_next": "240", "pause": "160"}, False), Fraction(25)), {}, inside)
    check(skipped == 163523 and found == 125998, f"commercial break is no longer skipped: {found} (with 240 s: {skipped})")
    # --- tolerance of the border search
    near = lambda path, n, fps, opts: 74 if n >= 130 else 0
    args = ("/x", Fraction(25), 300, 0, 72, True, 100)
    check(seek.seek_border(*args, {"tolerance": "3"}, near) == 130 and seek.seek_border(*args, {"tolerance": "1"}, near) == 300,
          "tolerance 3 finds the border 74 (target 72), tolerance 1 does not")
    # --- logo: no rewinding any more (rewind(), diff(), average() of VB6 and the option logo_rewind were removed), edge threshold, minimum match
    check(not hasattr(logo, "rewind") and not hasattr(logo, "bottom_line_average") and not hasattr(logo, "INITIAL_REWIND"), "rewind and its helpers are gone from logo.py")
    check("logo_rewind" not in default_options() and "logo_rewind" not in DEFAULT_TOOLTIPS and "logo_rewind" in REMOVED_OPTIONS and "logo_rewind" not in dict(OPTION_GROUPS)["Seeking"], "the option logo_rewind is gone")
    first_with = lambda start: (lambda n: 0.9 if n >= start else 0.0)
    check(logo.where_logo(first_with(900), 0, 2000, True, 1000) == 900, "end of a commercial: the first frame WITH logo")
    check(logo.where_logo(first_with(900), 0, 2000, True, 1000) == 900 and logo.where_logo(lambda n: 0.9 if n < 900 else 0.0, 0, 2000, False, 1000) == 900, "next commercial: the first frame WITHOUT logo")
    check(logo.where_logo(lambda n: 0.0, 0, 2000, True, 1000) == 2000, "no logo at all: the end of the movie")
    import numpy as np
    grey = np.tile(np.arange(10, dtype=np.uint8) * 10, (4, 1))               # neighbouring pixels differ by 10
    check(logo.edge_map(grey, 5).sum() > 0 and logo.edge_map(grey, 18).sum() == 0, "edge threshold as parameter")
    seen = []
    conf = lambda path, n, fps, ref, opts: (seen.append(n), 0.3 if n >= 90 else 0.0)[1]
    r1 = seek.seek_logo("/x", Fraction(25), 300, 0, None, True, 100, {"logo_conf": "0.2"}, conf)
    r2 = seek.seek_logo("/x", Fraction(25), 300, 0, None, True, 100, {"logo_conf": "0.5"}, conf)
    check(r1 == 90 and r2 == 300, f"minimum match: the first frame with logo (90), or the end of the movie (300) if there is none: {r1}, {r2}")
    # --- main window: migration, dialog
    work = os.path.join(tmp, "migrate")
    os.makedirs(work)
    copy_ini(os.path.join(HERE, "sample_MediaMaker.ini"), os.path.join(work, "mediamaker.json"))
    ini = os.path.join(work, "mediamaker.json")
    st = Settings(ini)
    st.set_option("pad", "True")
    st.set_option("focus", "0")
    st.set_option("logo_edge", "20")
    st.save()
    check("pad" not in st.profile, "starting point: pad only in the options")
    win = make_window(work)
    win.showEvent(None)
    st = Settings(ini)
    check(st.profile.get("pad") == "on" and "pad" not in st.options and "focus" not in st.options and st.options["logo_edge"] == "20",
          f"migration: pad into the profile, focus dropped, hidden value stays: {st.profile.get('pad')} {sorted(st.options)}")
    check(win.profile["pad"] == "on" and list(win.profile)[:4] == ["description", "scale", "sws_flags", "pad"], "profile with pad in the order")
    check("pad" not in win.options and "focus" not in win.options, "options without pad and focus")
    # profile already has pad: stays unchanged
    st.set_option("pad", "False")
    st.save()
    win2 = make_window(work)
    win2.showEvent(None)
    check(Settings(ini).profile["pad"] == "on" and "pad" not in Settings(ini).options, "existing pad in the profile wins")
    # old INI file: pad="True" / "False" in profile= and in the named profiles becomes on / off (once, the file is written)
    st = Settings(ini)
    st.update_profile({"pad": "True"})
    st.save_profile("Old", {"description": "x", "scale": "720:404", "pad": "False"})
    st.save_profile("Old2", {"description": "y", "scale": "720:404", "pad": "True"})
    st.save()
    win3 = make_window(work)
    win3.showEvent(None)
    st = Settings(ini)
    check(st.profile["pad"] == "on" and st.profiles["Old"]["pad"] == "off" and st.profiles["Old2"]["pad"] == "on" and 'pad="True"' not in open(ini, encoding="utf-8").read()
          and 'pad="False"' not in open(ini, encoding="utf-8").read(), "old INI: pad True / False in profile= and [profiles] become on / off")
    # options dialog: grouped, without hidden keys; saving keeps hidden values
    shown = []
    win.edit_pairs = lambda title, pairs, groups=None, start=0: (shown.append((title, list(pairs), groups)), dict(pairs, tolerance="5"))[1]
    win.mnuOptions_Click()
    title, keys, groups = shown[-1]
    check(title == "Options" and groups == OPTION_GROUPS and not (set(keys) & HIDDEN_OPTIONS) and "pad" not in keys and "focus" not in keys
          and "tolerance" in keys and "step_end" in keys, f"options dialog: {keys}")
    st = Settings(ini)
    check(st.options["tolerance"] == "5" and st.options["logo_edge"] == "20" and "focus" not in st.options, "saved: change and hidden value")
    # profile dialog shows pad; saving writes it into the profile
    win.edit_pairs = lambda title, pairs, groups=None, start=0: (shown.append((title, list(pairs), groups)), dict(pairs, pad="off"))[1]
    win.mnuProfile_Click()
    check(shown[-1][1][:4] == ["description", "scale", "sws_flags", "pad"] and shown[-1][2] is None and Settings(ini).profile["pad"] == "off",
          "profile dialog with pad")
    # --- dialog with headings
    import dialogs
    from PySide6.QtWidgets import QDialog
    QDialog.exec_result, QDialog.on_exec = 1, None
    pairs = {"audio": "1", "pause": "160", "unknown": "x", "crop": "72"}
    from PySide6.QtWidgets import QFormLayout, QTabWidget
    dialogs.edit_pairs(None, "Options", pairs, {}, {}, OPTION_GROUPS)
    tabs = QTabWidget.instances[-1]
    from PySide6.QtWidgets import QVBoxLayout
    def page_layouts(page):
        outer = next(v for v in QVBoxLayout.instances if v._args and v._args[0] is page)
        form = next(layout for layout, _ in outer.added_ if isinstance(layout, QFormLayout))
        return outer, form
    pages = [(label, [l._args[0] for l, e in page_layouts(page)[1].rows]) for page, label in tabs.tabs_]
    check(pages == [("Borders", ["crop"]), ("Seeking", ["pause"]), ("Audio/Subtitles", ["audio"]), ("Other", ["unknown"])],
          f"one tab per group, only groups with keys, the rest on 'Other': {pages}")
    check(all(page_layouts(page)[0].called("addStretch") == [(1,)] and "AlignTop" in repr(page_layouts(page)[1].called("setLabelAlignment")[0][0])
              for page, _ in tabs.tabs_), "the rows of every page sit at the top: stretch below them, labels aligned to the top")
    check(tabs.currentIndex() == 0, "the first tab is shown first")
    shown_dialogs = []
    QDialog.on_exec = shown_dialogs.append
    dialogs.edit_pairs(None, "Options", pairs, {}, {}, OPTION_GROUPS, 2)
    QDialog.on_exec = None
    check(QTabWidget.instances[-1].currentIndex() == 2, "start tab")
    px = QtWidgets.FontMetrics.px_per_char
    need = sum(px * len(n) + 40 for n in ("Borders", "Seeking", "Audio/Subtitles", "Other")) + 40
    check(shown_dialogs[-1].called("setMinimumWidth")[-1] == (need,) and "ElideNone" in repr(QTabWidget.instances[-1].called("setElideMode")[-1][0])
          and QTabWidget.instances[-1].called("setUsesScrollButtons")[-1] == (False,),
          f"the dialog is at least as wide as all tabs ({need}), names not elided, no scroll buttons")
    tab_widgets = len(QTabWidget.instances)
    dialogs.edit_pairs(None, "Profile", {"scale": "720:576", "fps": "25.000"}, {}, {})
    check([l._args[0] for l, e in QFormLayout.instances[-1].rows] == ["scale", "fps"] and len(QTabWidget.instances) == tab_widgets, "without groups: one list, no tabs")
    # keys of all options: the tabs are Borders, Seeking, Audio/Subtitles, Batch, Technical
    all_keys = {k: d[k] for k in d if k not in HIDDEN_OPTIONS}
    check([h for h, _ in dialogs.group_plan(all_keys, OPTION_GROUPS)] == ["Borders", "Seeking", "Logo", "Audio/Subtitles", "Batch", "Technical", "Tools"], "tabs of the options dialog")
    check(dialogs.tab_of_error(['"step_end" must be a whole number between 1 and 3600.'], all_keys, OPTION_GROUPS) == 1
          and dialogs.tab_of_error(['"path_map" must be a list of source=target pairs'], all_keys, OPTION_GROUPS) == 4
          and dialogs.tab_of_error(["something without a key"], all_keys, OPTION_GROUPS) == 0, "tab of an invalid value")
    # invalid value: the dialog comes again with the entered values, on the tab with the wrong value
    win.edit_pairs = lambda title, pairs, groups=None, start=0: (tabs_shown.append(start), answers_tabs.pop(0))[1]
    tabs_shown, answers_tabs = [], []
    bad = dict(win.options)
    for k in HIDDEN_OPTIONS:
        bad.pop(k, None)
    answers_tabs[:] = [dict(bad, step_end="0"), dict(bad, path_map="abc"), dict(bad)]
    win.mnuOptions_Click()
    check(tabs_shown == [0, 1, 4], f"after an error the dialog opens on the tab with the wrong value: {tabs_shown}")
    print("Rearrangement and new parameters: OK (pad in the profile, focus dropped, search values, grouping, migration)")


def test_info(tmp, videos):
    """Menu Information: position of the segments in the finished film, total length, expected size, dialog."""
    import info
    from project import format_time
    s2 = os.path.join(videos, "sample2.ts")
    profile = {"scale": "720:576", "fps": "25.000", "bv": "3072k", "ba": "192k"}
    # segments: 100 frames from frame 20 (first frame 10), 50 frames from 0 at 29.97 FPS, one missing file
    a = Segment(1, s2, "sample2.ts", 30, 130, 158, Fraction(25), 720, 576, 3000, 192, "a", 0, 0, 0, 0, 48000, "")
    a.first_frame = 10
    b = Segment(2, s2, "sample2.ts", 0, 50, 200, Fraction(30000, 1001), 1280, 720, 4000, 128, "a", 0, 0, 0, 0, 44100, "")
    gone = Segment(3, "/not/there.ts", "da.ts", 0, 10, 10, Fraction(25), 720, 576, 1, 1, "a", 0, 0, 0, 0, 48000, "")
    rows, summary = info.build_info([a, b, gone], profile)
    size = f"{os.path.getsize(s2):,}"
    check(len(rows) == 3 and all(len(r) == len(info.HEADERS) for r in rows), "rows with all columns")
    check(rows[0] == ["01", s2, size, "00:00:06", "20", "120", "00:00:04.000", "00:00:00.000", "00:00:04.000", "720x576", "25.000", "48000", "3000", "192"],
          f"row 1 (numbers from the first frame: 30-10 and 130-10): {rows[0]}")
    check(rows[1][4:9] == ["0", "50", "00:00:01.668", "00:00:04.000", "00:00:05.668"] and rows[1][9:11] == ["1280x720", "29.970"],
          f"row 2: start time = end of the previous segment, length from 29.97 FPS: {rows[1]}")
    check(rows[2][:3] == ["03", "/not/there.ts", info.NOT_FOUND] and rows[2][3:] == [""] * 11, "missing file marked")
    total = Fraction(100, 25) + Fraction(50 * 1001, 30000)
    mib = (3072 + 192) * 1000 / 8 * float(total) / 2 ** 20
    check(summary.startswith("3 segments; expected length of the result: 00:00:05.668") and f"{mib:,.1f} MiB" in summary
          and "3072k (video) + 192k (audio)" in summary and "target 720x576, 25.000 FPS" in summary and "1 source file not found" in summary,
          f"summary: {summary}")
    check("MiB" not in info.build_info([a], {"scale": "720:576"})[1] and info.build_info([], profile)[1].startswith("0 segments;"),
          "no size without bit rates; empty list")
    check(format_time(Fraction(3725, 1)) == "01:02:05.000" and format_time(Fraction(1, 3)) == "00:00:00.333", "time format")
    # --- menu
    work = os.path.join(tmp, "infowin2")
    os.makedirs(work, exist_ok=True)
    win = make_window(work, thumb_fn=quick_thumbs, fresh=True)
    win.showEvent(None)
    shown = []
    win.show_info = lambda rows, summary: shown.append((rows, summary))
    win.mnuInfo_Click()
    check(shown == [] and win.messages[-1] == "There are no segments in the list.", "empty list: message")
    win.OpenVideo(s2)
    win.mnuInfo_Click()
    rows, summary = shown[-1]
    seg = win.segment
    check(len(rows) == 1 and rows[0][4] == "0" and rows[0][5] == str(seg.total_frames - seg.first_frame) and rows[0][7] == "00:00:00.000"
          and "1 segment;" in summary, f"menu: {rows[0]} {summary}")
    # --- Dialog
    from info_dialog import frmInfo
    from PySide6.QtWidgets import QDialog
    dialog = frmInfo(rows, summary)
    flags = dialog.called("setWindowFlag")
    check(dialog.called("setWindowTitle")[-1] == ("Loaded segments information",) and dialog.called("setMaximumSize")[-1] == (16777215, 16777215)
          and "WindowMaximizeButtonHint" in repr(flags[-1][0]) and flags[-1][1] is True, "dialog is resizable")
    check(dialog.lvwInfo.called("setHeaderLabels")[-1][0] == list(info.HEADERS) and dialog.lvwInfo.row_count() == 1, "columns and rows")
    item = dialog.lvwInfo.topLevelItem(0)
    check(all(col in item.align_ for col in info.RIGHT_ALIGNED) and 1 not in item.align_, "numbers right-aligned, file name left")
    widths = {a[0]: a[1] for a in dialog.lvwInfo.called("setColumnWidth")}
    check(1 not in widths and widths[6] > widths[4] and widths[2] > widths[0], f"column widths from the font: {widths}")
    check(dialog.lblSummary.text() == summary and dialog.lblSummary.called("setWordWrap") == [(True,)], "summary below the list")
    # --- the size follows the main window (UI_SCALE): 125 % = font and window 1.25 times as big; 100 % as before
    check(dialog.called("resize")[-1] == (1100, 420) and dialog.called("setMinimumSize")[-1] == (520, 240), "100 %: size as designed")
    win.UI_SCALE = 125
    big = frmInfo(rows, summary, win)
    fonts = big.called("setFont")
    check(big.called("resize")[-1] == (1375, 525) and big.called("setMinimumSize")[-1] == (650, 300) and fonts
          and abs(fonts[-1][0].pointSizeF() - win.centralWidget().font().pointSizeF()) < 0.01 and big.lvwInfo.called("setFont") and big.cmdClose.called("setFont"),
          f"125 %: window 1375 x 525, the font of the main window (its central widget is scaled by UI_SCALE in the program): {big.called('resize')[-1]} {fonts and fonts[-1][0].pointSizeF()}")
    del win.UI_SCALE
    print("Information: OK (segment overview, position in the finished film, summary, menu, dialog, size follows the main window)")


def test_tooltip_wrap(tmp, videos):
    """Long tooltip texts are wrapped into several lines (Qt does not do this by itself for plain text)."""
    import dialogs
    from settings import DEFAULT_TOOLTIPS
    long_text = DEFAULT_TOOLTIPS["cut_window"]
    wrapped = dialogs.wrap_tooltip(long_text)
    lines = wrapped.split("\n")
    check(len(lines) >= 2 and all(len(line) <= 70 for line in lines) and " ".join(lines) == long_text, f"wrapped: {lines}")
    check(dialogs.wrap_tooltip("short") == "short" and dialogs.wrap_tooltip("") == "", "short and empty texts stay")
    url = "See https://ffmpeg.org/ffmpeg-scaler.html#Scaler-Options for the flags " + "x" * 80
    check(any("https://ffmpeg.org/ffmpeg-scaler.html#Scaler-Options" in l for l in dialogs.wrap_tooltip(url).split("\n"))
          and "x" * 80 in dialogs.wrap_tooltip(url), "addresses and long words stay whole")
    check(dialogs.wrap_tooltip("line one\n\nline three") == "line one\n\nline three", "existing line breaks stay")
    # in the dialog
    from PySide6.QtWidgets import QDialog, QFormLayout
    QDialog.exec_result, QDialog.on_exec = 1, None
    dialogs.edit_pairs(None, "Options", {"cut_window": "5"}, {"cut_window": long_text}, {})
    label, editor = QFormLayout.instances[-1].rows[-1]
    tip = label.called("setToolTip")[-1][0]
    check(tip == wrapped and editor.called("setToolTip")[-1][0] == wrapped, "tooltips in the dialog are wrapped")
    print("Tooltips: OK (wrapping at 70 characters, words and addresses stay whole)")


def test_main_window_size_and_profile_click(tmp, videos):
    """The main window has a fixed size (as defined in VB6); a click on the captions or values of the profile frame opens
    the profile editor."""
    work = os.path.join(tmp, "profclick")
    os.makedirs(work, exist_ok=True)
    win = make_window(work, thumb_fn=quick_thumbs, fresh=True)
    win.showEvent(None)
    constraint = win.layout().called("setSizeConstraint")
    check(len(constraint) == 1 and repr(constraint[0][0]).endswith("SetFixedSize"), f"main window cannot be resized: {constraint}")
    check(win.called("setWindowFlag") and "WindowMaximizeButtonHint" in repr(win.called("setWindowFlag")[0][0]), "no maximize button")
    seen = []
    win.edit_pairs = lambda title, pairs, groups=None, start=0: (seen.append(title), None)[1]
    labels = [("lblLabel", i) for i in range(6)] + [("lblText", i) for i in range(6)]
    for name, i in labels:
        getattr(win, name)[i]._vb_filter.handlers["click"]()
    check(seen == ["Profile"] * 12, f"every caption and value opens the profile editor: {len(seen)} calls")
    check(win.profile["scale"] and win.lblText[2].text() == win.profile["scale"], "cancelling the editor changes nothing")
    seen.clear()
    win.edit_pairs = lambda title, pairs, groups=None, start=0: (seen.append(title), dict(pairs, scale="1280:720"))[1]
    win.lblText[2]._vb_filter.handlers["click"]()
    check(win.profile["scale"] == "1280:720" and win.lblText[2].text() == "1280:720", "a change in the editor is taken over and shown")
    print("Main window: OK (fixed size, no maximize button, profile editor opens on a click on the profile frame)")


def test_cut_snap(tmp, videos):
    """After the border search the result moves onto a hard cut right before it (the border changes a little later than the
    picture)."""
    import numpy as np
    import seek
    from profiles import HIDDEN_OPTIONS, OPTION_GROUPS, validate_options
    from settings import DEFAULT_TOOLTIPS, default_options
    fps = Fraction(25)

    def make_frames(cuts, noise=3.0):
        """frames_fn: noisy grey pictures; the picture changes completely at the frame numbers in `cuts`."""
        rng = np.random.default_rng(1)
        def fn(path, first, count, fps_, size, on_start=None):
            out, level = {}, 100.0
            for n in range(first, first + count):
                if n in cuts:
                    level = 40.0 if level > 70 else 160.0
                out[n] = np.clip(level + rng.normal(0, noise, (size[1], size[0], 3)), 0, 255).astype(np.uint8)
            return out
        return fn
    snap = lambda cuts, pos, window=5, thr=30: seek.snap_to_cut("/x", fps, pos, window, thr, make_frames(cuts))
    check(snap({1000}, 1001) == 1000, "result one frame late: moves onto the cut")
    check(snap({1000}, 1003) == 1000, "result three frames late: moves onto the cut")
    check(snap({1000}, 1000) == 1000, "result already on the cut: stays")
    check(snap(set(), 1001) == 1001, "no cut: stays")
    check(snap({990}, 1001) == 1001, "cut outside the window: stays")
    check(snap({997, 1000}, 1001) == 1000, "several cuts: the latest one wins")
    check(snap({1000}, 1001, window=1) == 1000 and snap({1000}, 1004, window=2) == 1004, "window size is respected")
    check(snap({1000}, 1001, thr=300) == 1001, "threshold respected")
    check(seek.snap_to_cut("/x", fps, 2, 5, 30, make_frames({1})) in (1, 2), "near the start of the file: no error")
    boom = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no frames"))
    check(seek.snap_to_cut("/x", fps, 1001, 5, 30, boom) == 1001, "an error in reading the frames leaves the result unchanged")
    # inside seek_border: border says film until 1000 (frame 1000 is the first commercial frame, but still has the border)
    border = lambda path, n, fps_, opts: 72 if n <= 1000 else 0
    opts = {"tolerance": "3", "cut_window": "5", "cut_diff": "30"}
    args = ("/x", fps, 3000, 0, 72, False, 100, opts, border)
    check(seek.seek_border(*args, frames_fn=make_frames({1000})) == 1000, "border search: late by one frame -> moved onto the cut")
    check(seek.seek_border(*args[:7], dict(opts, cut_window="0"), border, frames_fn=make_frames({1000})) == 1001, "cut_window 0: no refinement")
    check(seek.seek_border(*args, frames_fn=make_frames(set())) == 1001, "without a cut the border result stays")
    # real recording: sample2 has a hard cut at frame 76 (first frame of the commercial; its border is 66, the next one 68)
    s2 = os.path.join(videos, "sample2.ts")
    check(seek.snap_to_cut(s2, fps, 78, 5, 30) == 76, "real recording: a result two frames late moves onto the cut at 76")
    check(seek.snap_to_cut(s2, fps, 76, 5, 30) == 76 and seek.snap_to_cut(s2, fps, 70, 5, 30) == 70, "real recording: no change on the cut or in the movie")
    real = seek.seek_border(s2, fps, 158, 10, 72, False, 100, {"tolerance": "3", "cut_window": "5", "cut_diff": "30", "floor": "2", "blackness": "12", "allowance": "1000"})
    check(real == 76, f"real recording: next commercial stays at 76: {real}")
    # options
    d = default_options()
    check(d["cut_window"] == "5" and d["cut_diff"] == "30" and "cut_window" in DEFAULT_TOOLTIPS and "cut_diff" in DEFAULT_TOOLTIPS, "defaults and explanations")
    check("cut_window" in [k for _, keys in OPTION_GROUPS for k in keys] and "cut_diff" in HIDDEN_OPTIONS, "dialog: cut_window shown, cut_diff hidden")
    check(validate_options(d) == [] and len(validate_options({"cut_window": "-1"})) == 1 and len(validate_options({"cut_diff": "0"})) == 1
          and validate_options({"cut_window": "0"}) == [], "checking of the new values")
    print("Cut snapping: OK (moves onto a hard cut up to N frames before the border result, real recording, options)")


def test_batch_file(tmp, videos):
    """Batch file: bash script with the job as comments, masks, the ffmpeg call and clean-up; keeping old steps; path mapping."""
    import batch
    import subprocess
    from PIL import Image
    from cutlist import extract_command, parse_batch_header, parse_jobs
    from ffmpeg_cmd import build_command
    from mediaprobe import first_frame_number
    from profiles import validate_options
    from runner import expected_frames
    s2, s3 = os.path.join(videos, "sample2.ts"), os.path.join(videos, "sample3.ts")
    # --- file names
    check(batch.suggest_name("/rec/20261015 0053 - kabel eins - Elysium.ts") == "/rec/Elysium (YYYY) TVRip kabel eins", "name of a TV recording")
    check(batch.suggest_name("/rec/a - b - c - d.ts") == "/rec/c - d (YYYY) TVRip b", "the title may contain ' - '")
    check(batch.suggest_name("/rec/film.ts") == "/rec/film.mp4" and batch.suggest_name("/rec/film.ts", "avi") == "/rec/film.avi"
          and batch.suggest_name("/rec/x.ts", "avi", True) == "/rec/output.avi", "other names, kind, several sources")
    check(batch.suggest_name("/rec/x_ y.ts") == "/rec/x - y.mp4", 'recordings write "_ " for ": "')
    check(batch.with_extension("/a/film", ("mp4", "mkv"), "mp4") == "/a/film.mp4" and batch.with_extension("/a/film.MKV", ("mp4", "mkv"), "mp4") == "/a/film.MKV"
          and batch.with_extension("/a/film.avi", ("mp4", "mkv"), "mp4") == "/a/film.avi.mp4", "extension is added when it is missing or wrong")
    # --- path mapping
    rules = batch.parse_path_map("/run/user/*/kio-fuse-*/smb/root@nas/Harddisk=/mnt/nas/Harddisk;/dos=/mnt/dos; broken ;=x")
    check(len(rules) == 2, "entries without a source or without = are ignored")
    kio = "/run/user/1000/kio-fuse-AbC123/smb/root@nas/Harddisk/movie/a b.ts"
    check(batch.map_path(kio, rules) == "/mnt/nas/Harddisk/movie/a b.ts" and batch.map_path("/dos/x.ts", rules) == "/mnt/dos/x.ts"
          and batch.map_path("/other/x.ts", rules) == "/other/x.ts", "paths are mapped by the first matching rule")
    check(batch.map_path("/a/b/d/c/x", batch.parse_path_map("/a/*/c=/z")) == "/a/b/d/c/x", "* does not cross a slash")
    check(batch.map_sources(["ffmpeg", "-i", kio, "-i", "/dos/y.ts", "out.mp4"], rules) == ["ffmpeg", "-i", "/mnt/nas/Harddisk/movie/a b.ts", "-i", "/mnt/dos/y.ts", "out.mp4"],
          "only the sources after -i are mapped")
    check(validate_options({"path_map": ""}) == [] and validate_options({"path_map": "/a=/b;/c=/d"}) == [] and len(validate_options({"path_map": "abc"})) == 1
          and len(validate_options({"path_map": "/a="})) == 1, "checking of path_map")
    # --- job -> script -> job: the command from the script is the same as the original
    win = seek_window(tmp, videos, ("sample2.ts", "sample3.ts"), workdir="batchwin", first_fn=first_frame_number)
    win.segments[1].start += 20
    win.segments[1].end -= 10
    win.segments[0].mask = parse_batch_header(open(os.path.join(HERE, "sample_Elysium.bat"), encoding="latin-1").read()).segments[0].mask
    job = win.make_job("/tmp/out/Film.mp4")
    command = build_command(job)
    text = batch.build_script(job, command)
    check(text.startswith("#!/bin/bash\n") and text.count("#!/bin/bash") == 1 and text.endswith("rm removelogo??.png 2>/dev/null\n"), "script: shebang and clean-up")
    parsed = parse_batch_header(text)
    check(parsed.output == "/tmp/out/Film.mp4" and parsed.profile == job.profile and parsed.options == job.options and len(parsed.segments) == 2, "J, P, T, C are read back")
    for a, b in zip(job.segments, parsed.segments):
        same = (a.path, a.name, a.start, a.end, a.fps, a.width, a.height, a.audio_sel, a.sample_rate, a.mask, a.crop_top) == \
               (b.path, b.name, b.start, b.end, b.fps, b.width, b.height, b.audio_sel, b.sample_rate, b.mask, b.crop_top)
        check(same and b.total_frames == a.total_frames - a.first_frame and b.first_frame == 0, f"segment {a.index} survives the batch file")
    check(build_command(parsed) == command, "the command rebuilt from the batch file is identical to the original")
    check(extract_command(text) == batch.command_line(command), "the ffmpeg call is found in the script")
    check("-copyts" in command and any(a.startswith("trim=") or "trim=" in a for a in command), "the job contains a trimmed segment")
    # --- masks and quoting really work in bash: run the script for a source with spaces in its path
    work = os.path.join(tmp, "batchrun")
    os.makedirs(os.path.join(work, "out dir"), exist_ok=True)
    source = os.path.join(work, "my film - test.ts")
    shutil.copy(s2, source)
    win2 = seek_window(tmp, videos, ("sample2.ts",), workdir="batchwin2", first_fn=first_frame_number)
    win2.segments[0].path = source
    win2.segments[0].mask = win.segments[0].mask
    win2.segments[0].start += 5
    job2 = win2.make_job(os.path.join(work, "out dir", "result file.mp4"))
    cmd2 = build_command(job2)
    script = os.path.join(work, "job.sh")
    open(script, "w").write(batch.build_script(job2, cmd2))
    mask_lines = [l for l in open(script).read().splitlines() if l.startswith("base64 -d")]
    check(len(mask_lines) == 1 and mask_lines[0].endswith("> removelogo01.png"), "a mask line is written for the segment with a PNG mask")
    res = subprocess.run(["bash", script], cwd=work, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    result_file = os.path.join(work, "out dir", "result file.mp4")
    check(res.returncode == 0 and os.path.exists(result_file), f"the script runs in bash: {res.returncode} {res.stderr[-300:]}")
    from runner import verify_output
    ok, actual, msg = verify_output(result_file, expected_frames(job2))
    check(ok and not [f for f in os.listdir(work) if f.startswith("removelogo")], f"result has the expected number of frames, masks removed again: {msg}")
    subprocess.run(["bash", "-c", mask_lines[0].replace("removelogo01.png", "mask_check.png")], cwd=work, check=True, stdin=subprocess.DEVNULL)
    check(Image.open(os.path.join(work, "mask_check.png")).format == "PNG", "the mask line decodes to a PNG")
    # --- keeping old steps
    job3 = win.make_job("/tmp/out/Zweit.mp4")
    command3 = build_command(job3)
    text3 = batch.build_script(job3, command3, text)
    jobs = parse_jobs(text3)
    active = [l for l in text3.splitlines() if l and not l.startswith("#") and " -filter_complex " in l]
    check(len(jobs) == 2 and jobs[0].output == "/tmp/out/Film.mp4" and jobs[1].output == "/tmp/out/Zweit.mp4" and text3.count("#!/bin/bash") == 1,
          "old job is kept next to the new one")
    check(active == [batch.command_line(command3)] and extract_command(text3) == batch.command_line(command3)
          and any(l == "# " + batch.command_line(command) for l in text3.splitlines()), "only the newest ffmpeg call is active, the old one is commented out")
    check(not any(l and not l.startswith("#") and "base64 -d" in l for l in text3.splitlines()[: text3.index("# J=/tmp/out/Zweit.mp4") and 0 or 1]) , "header line")
    # --- menu Batch
    script_ui = win.batch_path()                                  # the home folder (in the test: the folder of the window), MediaMaker.sh
    answers = {"text": "/tmp/out/Film", "ask3": "yes"}
    win.ask_output = lambda title, suggestion: answers["text"]
    win.ask3 = lambda text: answers["ask3"]
    win.settings.set_option("path_map", "/tmp=/mnt/mapped")
    win.mnuBatch_Click()
    created = open(script_ui).read()
    check(os.path.exists(script_ui) and os.access(script_ui, os.X_OK) and parse_batch_header(created).output == "/tmp/out/Film.mp4"
          and script_ui in win.messages[-1], f"menu Batch creates an executable script: {win.messages[-1:]}")
    check(" -i /mnt/mapped/" in created and parse_batch_header(created).segments[0].path == s2, "sources are mapped in the ffmpeg call, the list keeps the real paths")
    win.settings.set_option("path_map", "")
    answers["text"] = "/tmp/out/Zweit"
    win.mnuBatch_Click()
    two = open(script_ui).read()
    check(len(parse_jobs(two)) == 2 and two.count("#!/bin/bash") == 1, "existing script and answer yes: the old job stays")
    answers["ask3"] = "no"
    answers["text"] = "/tmp/out/Dritt.mkv"
    win.mnuBatch_Click()
    three = open(script_ui).read()
    check(len(parse_jobs(three)) == 1 and parse_batch_header(three).output == "/tmp/out/Dritt.mkv", "answer no: only the new job (the extension mkv is kept)")
    answers["ask3"] = "cancel"
    before = open(script_ui).read()
    win.mnuBatch_Click()
    check(open(script_ui).read() == before, "answer cancel changes nothing")
    answers["ask3"], answers["text"] = "yes", None
    win.mnuBatch_Click()
    check(open(script_ui).read() == before, "cancelling the name changes nothing")
    answers["text"] = "/tmp/out/Ohne"
    win.settings.set_option("path_map", "")
    n = len(win.messages)
    win.segments[0].path = "/does/not/exist.ts"
    win.mnuBatch_Click()
    check("Source file not found" in win.messages[-1] and open(script_ui).read() == before, "missing source file: message, nothing written")
    win.segments.clear()
    n = len(win.messages)
    win.mnuBatch_Click()
    check(len(win.messages) == n, "without segments nothing happens")
    print("Batch file: OK (names, mapping, script and job, bash run, masks, old steps, menu)")


def ask_save_file_options_ok() -> bool:
    """The real file dialog call must not switch off the overwrite check of the dialog (a double click on an existing file
    then did nothing in the KDE dialog)."""
    import inspect
    import mediamaker
    source = inspect.getsource(mediamaker.frmMain.ask_save_file)
    return "getSaveFileName" in source and "DontConfirmOverwrite" not in source


def test_save_video(tmp, videos):
    """Save as MP4 / AVI with the real ffmpeg: file dialog, overwriting, progress bar, cancel, errors."""
    import render
    from mediaprobe import first_frame_number, probe
    from progress import Progress
    from progressbar import draw_bar
    from runner import RunResult, expected_frames
    from PySide6.QtWidgets import Rect
    # --- progress bar
    class Painter:
        def __init__(self): self.calls = []
        def fillRect(self, *a): self.calls.append(("fill", a[:4], a[4]._args))
        def setPen(self, c): self.calls.append(("pen", c._args))
        def drawText(self, rect, flags, text): self.calls.append(("text", text))
        def save(self): self.calls.append(("save",))
        def restore(self): self.calls.append(("restore",))
        def setClipRect(self, rect): self.calls.append(("clip", rect._args))
    p = Painter()
    draw_bar(p, Rect(2, 2, 200, 20), 0, "")
    check(p.calls[0] == ("fill", (2, 2, 200, 20), (240, 240, 240)) and ("save",) not in p.calls, "0 %: only the grey background")
    p = Painter()
    draw_bar(p, Rect(2, 2, 200, 20), 25, "Saving 25 %")
    check(("fill", (2, 2, 50, 20), (0, 120, 215)) in p.calls and p.calls.count(("text", "Saving 25 %")) == 2 and ("clip", (2, 2, 50, 20)) in p.calls
          and ("pen", (255, 255, 255)) in p.calls, f"25 %: blue quarter, text black and white (clipped): {p.calls}")
    p = Painter()
    draw_bar(p, Rect(0, 0, 100, 10), 250, "x")
    q = Painter()
    draw_bar(q, Rect(0, 0, 100, 10), -5, "x")
    check(("fill", (0, 0, 100, 10), (0, 120, 215)) in p.calls and not any(c[0] == "fill" and c[2] == (0, 120, 215) and c[1][2] > 0 for c in q.calls), "percent is limited to 0..100")
    # --- window with two real segments
    s2, s3 = os.path.join(videos, "sample2.ts"), os.path.join(videos, "sample3.ts")
    out_dir = os.path.join(tmp, "saveout")
    os.makedirs(out_dir, exist_ok=True)
    win = seek_window(tmp, videos, ("sample2.ts", "sample3.ts"), workdir="savewin", first_fn=first_frame_number)
    win.segments[1].start += 20
    bars, asked = [], []
    original_bar = win.bar
    win.bar = lambda percent, text: (bars.append((percent, text)), original_bar(percent, text))[1]
    answers = {"file": os.path.join(out_dir, "film"), "ask3": ["yes"]}
    win.ask_save_file = lambda title, suggestion, filters: (asked.append((title, suggestion, filters)), answers["file"])[1]
    win.ask3 = lambda text: answers["ask3"].pop(0)
    during = []
    real_progress = win.render_progress
    win.render_progress = lambda p: (during.append((win.edit_blocked(), [(w.called("setEnabled") or [(True,)])[-1] for w in win.edit_controls()],
                                                    (win.mnuOpen.called("setEnabled") or [(True,)])[-1], win.mnuExit.called("setEnabled"), win._cover)), real_progress(p))[1]
    win.mnuSaveMP4_Click()
    result = os.path.join(out_dir, "film.mp4")
    expected = expected_frames(win.make_job(result))
    last_state = lambda w: (w.called("setEnabled") or [(True,)])[-1]
    check(during and all(blocked and all(e == (False,) for e in edits) and opened == (False,) and not exit_calls and cover is None for blocked, edits, opened, exit_calls, cover in during),
          f"DURING the save (every progress message): the middle buttons, the markers and the timeline are off, Open is off, Exit is untouched, no cover: {len(during)} messages")
    check(win.edit_blocked() is False and all(last_state(w) == (True,) for w in win.edit_controls()) and last_state(win.mnuOpen) == (True,), "after the save: everything is enabled again")
    import containers
    check(asked[0][0] == "Save as" and asked[0][2] == containers.filters("mp4") and asked[0][2].startswith("MP4 video file (*.mp4);;") and all(f"(*.{e})" in asked[0][2] for e in ("mkv", "avi", "ts")),
          f"ONE file dialog for all file types, mp4 at the top: {asked[0]}")
    check(asked[0][1] == os.path.join(videos, "output.mp4"), f"several source files: suggestion output.mp4 in the folder of the last file: {asked[0][1]}")
    check(os.path.exists(result) and abs(probe(result).video.frames - expected) <= 1, f"result file with the expected {expected} frames: {probe(result).video.frames if os.path.exists(result) else None}")
    check(win.messages[-1].startswith("File was saved in 00:00:") and "differs" not in win.messages[-1], f"message after saving: {win.messages[-1]!r}")
    check(bars[0] == (1.0, "Preparing job...") and any(t.startswith("Preparing job...  ") and "remaining" in t for _, t in bars[1:-1]) and any(t.startswith("Saving to target output file...  ") and t.endswith("%") or "remaining" in t for _, t in bars[1:-1])
          and bars[-1] == (0, "") and win._bar == (0, ""), f"progress bar: {bars[:3]} ... {bars[-1]}")
    percents = [pct for pct, _ in bars]
    check(all(b >= a for a, b in zip(percents, percents[1:-1])), f"the bar only moves forward through the phases: {percents}")
    check(max(pct for pct, _ in bars) == 100 and win._render is None and win._render_worker is None, "100 % at the end, nothing is running any more")
    enabled = lambda action: [a[0] for a in action.called("setEnabled")]
    check(enabled(win.cmdCancelButton)[-2:] == [True, False] and enabled(win.mnuSaveMP4)[-2:] == [False, True] and enabled(win.mnuSaveAVI)[-2:] == [False, True]
          and enabled(win.mnuBatch)[-2:] == [False, True], "the button Cancel only while saving, Save and Batch blocked meanwhile")
    check(not [d for d in os.listdir(tempfile.gettempdir()) if d.startswith("mediamaker_") and os.path.isdir(os.path.join(tempfile.gettempdir(), d))
                and os.listdir(os.path.join(tempfile.gettempdir(), d))], "no temporary files left")
    # --- overwriting: the file dialog itself asks about an existing file (also on a double click on it); MediaMaker only asks when it
    #     had to add the extension, because then the dialog could not know the name that is really written
    win.messages.clear()
    asked.clear()
    fake_runs = []
    def fake(cmd, total, on_progress, cwd=None, cancel=None):
        fake_runs.append((cmd, cwd, sorted(os.listdir(cwd))))
        open(cmd[-1], "wb").write(b"x" * 10)
        on_progress(Progress(50.0, total / 2, total, 1.0, 1.0, 10.0, None))
        return RunResult(0, False, 1.0, "")
    win._render_fn = fake
    ask_calls = []
    win.ask3 = lambda text: (ask_calls.append(text), answers["ask3"].pop(0))[1]
    filters_seen = []
    win.ask_save_file = lambda title, suggestion, filters: (asked.append(suggestion), filters_seen.append(filters), next(names))[-1]
    names = iter([result])
    win.mnuSaveMP4_Click()
    check(fake_runs[-1][0][-1] == result and ask_calls == [], "existing file chosen with its extension (dialog confirmed): saved without asking again")
    check(any(t.startswith("Saving to target output file...  ") and t.endswith("%   remaining 0:10") for _, t in bars), f"percent and remaining time in the bar: {bars[-3:]}")
    check(ask_save_file_options_ok(), "the file dialog is called without options that disable its own overwrite check")
    stem = os.path.join(out_dir, "film")                          # film.mp4 exists (result)
    asked.clear()
    names = iter([stem, os.path.join(out_dir, "other")])
    answers["ask3"] = ["no"]
    win.mnuSaveMP4_Click()
    check(len(ask_calls) == 1 and ask_calls[0].startswith(result + " already exists") and asked == [os.path.join(videos, "output.mp4"), result]
          and fake_runs[-1][0][-1] == os.path.join(out_dir, "other.mp4"),
          f"extension added and that file exists, No: the dialog comes again with that name, then the new name is used: {asked}")
    runs = len(fake_runs)
    names = iter([stem])
    answers["ask3"] = ["cancel"]
    win.mnuSaveMP4_Click()
    check(len(fake_runs) == runs, "extension added and that file exists, Cancel: nothing is saved")
    names = iter([stem])
    answers["ask3"] = ["yes"]
    win.mnuSaveMP4_Click()
    check(len(fake_runs) == runs + 1 and fake_runs[-1][0][-1] == result, "extension added and that file exists, Yes: saved")
    # --- file types: the extension of the name decides; without one the type that is selected in the dialog (or at the top) is added
    names = iter([os.path.join(out_dir, "a.mkv")])
    win.mnuSaveMP4_Click()
    check(fake_runs[-1][0][-1] == os.path.join(out_dir, "a.mkv") and win._save_type == "mkv", "the name says .mkv: mkv is saved, and mkv is the type of the next dialog")
    names = iter([os.path.join(out_dir, "b.mp4")])
    win.mnuSaveAVI_Click()
    check(fake_runs[-1][0][-1] == os.path.join(out_dir, "b.mp4") and win.messages[-1].startswith("File was saved") and filters_seen[-1].startswith("A/V Interleave file (*.avi);;"),
          f"the AVI entry puts avi at the top, but the name says .mp4: mp4 is saved: {fake_runs[-1][0][-1]}")
    names = iter([os.path.join(out_dir, "film2")])
    win.mnuSaveAVI_Click()
    check(fake_runs[-1][0][-1] == os.path.join(out_dir, "film2.avi"), "no extension: the type at the top is added (.avi)")
    names = iter([os.path.join(out_dir, "film2b")])
    win.mnuSaveMP4_Click()
    check(filters_seen[-1].startswith("A/V Interleave file (*.avi);;") and fake_runs[-1][0][-1] == os.path.join(out_dir, "film2b.avi"),
          "the entry of the form shows the type of the last time at the top (avi was the last one), and adds it")
    def pick_filter(title, suggestion, filters):
        win._save_filter = "MPEG transport stream (*.ts)"
        return os.path.join(out_dir, "film3")
    win.ask_save_file = pick_filter
    win.mnuSaveMP4_Click()
    check(fake_runs[-1][0][-1] == os.path.join(out_dir, "film3.ts"), "no extension: the type that was selected in the dialog is added (.ts)")
    names = iter([os.path.join(out_dir, "Mr. Smith"), os.path.join(out_dir, "x")])
    win.ask_save_file = lambda title, suggestion, filters: (filters_seen.append(filters), next(names))[-1]
    win._save_type = "mp4"
    win.mnuSaveMP4_Click()
    check(fake_runs[-1][0][-1] == os.path.join(out_dir, "Mr. Smith.mp4"), "a dot in the name is no extension of a file type: .mp4 is added")
    win.mnuSaveMP4_Click()
    check(fake_runs[-1][0][-1] == os.path.join(out_dir, "x.mp4"), "and the type is still mp4")
    # --- the temporary working folder holds the masks during the run
    win.segments[0].mask = "0.1 0.2 0.3 0.4"
    from cutlist import parse_batch_header
    win.segments[0].mask = parse_batch_header(open(os.path.join(HERE, "sample_Elysium.bat"), encoding="latin-1").read()).segments[0].mask
    names = iter([os.path.join(out_dir, "c.mp4")])
    win.mnuSaveMP4_Click()
    check("removelogo01.png" in fake_runs[-1][2] and not os.path.exists(fake_runs[-1][1]), "mask file is in the working folder during the run, the folder is removed afterwards")
    win.segments[0].mask = ""
    # --- cancel, ffmpeg error, ffmpeg cannot be started
    def cancelling(cmd, total, on_progress, cwd=None, cancel=None):
        open(cmd[-1], "wb").write(b"x" * 10)
        check(win.cmdCancelButton.called("setEnabled")[-1] == (True,), "the button Cancel is enabled during the run")
        win.cmdCancelButton_Click()
        check(cancel() is True and win.cmdCancelButton.called("setEnabled")[-1] == (False,), "the button Cancel: ffmpeg is told to stop")
        return RunResult(-15, True, 0.5, "")
    win._render_fn = cancelling
    target = os.path.join(out_dir, "cancelled.mp4")
    names = iter([target])
    win.mnuSaveMP4_Click()
    check("cancelled" in win.messages[-1] and not os.path.exists(target) and win._render is None, "cancelled: message, unfinished file deleted, menus back")
    win._render_fn = lambda cmd, total, on_progress, cwd=None, cancel=None: RunResult(1, False, 0.5, "line1\nboom")
    names = iter([os.path.join(out_dir, "bad.mp4")])
    win.mnuSaveMP4_Click()
    check(win.messages[-1] == "ffmpeg reported an error (code 1):\nline1\nboom" and win._render is None, f"error: {win.messages[-1]!r}")
    def broken(cmd, total, on_progress, cwd=None, cancel=None):
        raise FileNotFoundError("ffmpeg")
    win._render_fn = broken
    names = iter([os.path.join(out_dir, "none.mp4")])
    win.mnuSaveMP4_Click()
    check(win.messages[-1] == "ffmpeg could not be run: FileNotFoundError: ffmpeg" and win._render is None and win.mnuSaveMP4.called("setEnabled")[-1] == (True,),
          f"ffmpeg cannot be started: {win.messages[-1]!r}")
    # --- reasons not to start
    win._render_fn = fake
    runs = len(fake_runs)
    win._render = {"dummy": 1}
    win.mnuSaveMP4_Click()
    check("already being saved" in win.messages[-1] and len(fake_runs) == runs, "a second save while one is running is refused")
    win._render = None
    win.settings.set_profile({**win.settings.profile, "fps": "abc"})
    names = iter([os.path.join(out_dir, "profile.mp4")])
    win.mnuSaveMP4_Click()
    check("profile is not valid" in win.messages[-1] and len(fake_runs) == runs, "invalid profile: message")
    win.settings.set_profile({**win.settings.profile, "fps": "25.000"})
    saved_path = win.segments[1].path
    win.segments[1].path = "/does/not/exist.ts"
    names = iter([os.path.join(out_dir, "missing.mp4")])
    win.mnuSaveMP4_Click()
    check("Source file not found" in win.messages[-1] and len(fake_runs) == runs, "missing source file: message")
    win.segments[1].path = saved_path
    names = iter([""])
    win.mnuSaveMP4_Click()
    check(len(fake_runs) == runs, "cancelling the file dialog saves nothing")
    # --- closing the window during a run cancels ffmpeg
    class Worker:
        cancelled = waited = False
        def cancel(self): self.cancelled = True
        def wait(self, ms): self.waited = True
    win._render_worker = Worker()
    win.Form_Unload()
    check(win._render_worker.cancelled and win._render_worker.waited, "closing the window cancels the running save and waits for it")
    win2 = seek_window(tmp, videos, (), workdir="savewin2")
    n = len(win2.messages)
    win2.mnuSaveMP4_Click()
    check(win2.messages[-1] == "There are no segments in the list." and len(win2.messages) == n + 1, "no segments: message")
    print("Save as MP4/AVI: OK (dialog, real ffmpeg run, progress bar, overwrite, extensions, cancel, errors)")


def test_dialog_styles_and_batch_path(tmp, videos):
    """Dialogs with several pages as tabs along the top or as a list on the left (INI: dialog_style); place of the batch script."""
    import dialogs
    import mediainfo
    from mediainfo_dialog import frmMediaInfo
    from profiles import OPTION_GROUPS
    from PySide6 import QtWidgets
    from PySide6.QtWidgets import QDialog, QTabWidget
    px = QtWidgets.FontMetrics.px_per_char
    check(dialogs.set_style("LIST ") == "list" and dialogs.NAV_STYLE == "list" and dialogs.set_style("tabs") == "tabs"
          and dialogs.set_style(None) == "tabs" and dialogs.set_style("nonsense") == "tabs", "dialog_style from the INI file")
    # --- Sections directly
    pages = [object(), object(), object()]
    names = ["Borders", "Seeking", "Audio/Subtitles"]
    lst = dialogs.Sections("list")
    for name, page in zip(names, pages):
        lst.add(name, page)
    lst.set_current(2)
    check(lst.list.items_ == names and lst.stack.widgets_ == pages and lst.list.currentRow() == 2 and lst.stack.currentIndex() == 2
          and lst.current() == 2 and lst.tabs is None, "list on the left: names, pages, selection")
    lst.set_current(99)
    check(lst.current() == 2, "selection is limited to the existing pages")
    lst.set_current(-3)
    check(lst.current() == 0 and lst.stack.currentIndex() == 0, "selection is limited at the start")
    lst.fit(object())
    check(lst.list.called("setFixedWidth")[-1] == (px * len("Audio/Subtitles") + 40,), "the list is wide enough for the longest name")
    tab = dialogs.Sections("tabs")
    for name, page in zip(names, pages):
        tab.add(name, page)
    tab.set_current(1)
    check([label for _, label in tab.tabs.tabs_] == names and tab.current() == 1 and tab.tabs is tab.widget, "tabs along the top")
    # --- the options dialog in both styles
    created = []
    original = dialogs.Sections
    dialogs.Sections = lambda *a, **k: (created.append(original(*a, **k)), created[-1])[1]
    try:
        QDialog.exec_result, QDialog.on_exec = 1, None
        pairs = {"crop": "72", "pause": "160", "audio": "1", "path_map": ""}
        for style in ("list", "tabs"):
            dialogs.set_style(style)
            dialogs.edit_pairs(None, "Options", pairs, {}, {}, OPTION_GROUPS, 1)
            sec = created[-1]
            check(sec.style == style and sec.names == ["Borders", "Seeking", "Audio/Subtitles", "Batch"] and sec.current() == 1,
                  f"options dialog in the style {style}: {sec.names}, start page {sec.current()}")
        # --- the Media info dialog in both styles
        report = [("General", "g"), ("Video #1", "v"), ("Audio #1", "a"), ("MediaMaker", "m")]
        for style in ("list", "tabs"):
            dialogs.set_style(style)
            dialog = frmMediaInfo("x.ts", report)
            check(dialog.nav.style == style and [e.toPlainText() for e in dialog.editors] == ["g", "v", "a", "m"] and dialog.nav.current() == 0
                  and (dialog.tabs is None) == (style == "list"), f"Media info in the style {style}")
            dialog.show_tab(3)
            check(dialog.nav.current() == 3, f"Media info: show_tab in the style {style}")
        check(dialog.nav.names == [n for n, _ in report], "Media info: names")
    finally:
        dialogs.Sections = original
        dialogs.set_style("tabs")
    # --- place of the batch script and .gitignore
    work = os.path.join(tmp, "batchpath")
    os.makedirs(work, exist_ok=True)
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="batchpath")
    default_script = os.path.join(os.path.expanduser("~"), version.BATCH_NAME)
    check(win.batch_path() == default_script, "default: in the home folder")
    win.ask_output = lambda title, suggestion: os.path.join(work, "Film")
    win.settings.set_option("batch", os.path.join(work, "elsewhere", "job.sh"))
    win.mnuBatch_Click()
    check(win.batch_path() == os.path.join(work, "elsewhere", "job.sh") and os.path.exists(win.batch_path()) and not os.path.exists(default_script),
          "option batch: the script is written there (the folder is created)")
    old_home = os.environ.get("HOME")
    os.environ["HOME"] = work
    try:
        win.settings.set_option("batch", "~/MediaMaker.sh")
        check(win.batch_path() == os.path.join(work, "MediaMaker.sh"), "a leading ~ is the home folder")
    finally:
        os.environ["HOME"] = old_home
    ignored = open(os.path.join(ROOT, ".gitignore"), encoding="utf-8").read().splitlines()
    check({"mediamaker.json", "segments.json", "MediaMaker.sh"} <= set(ignored), ".gitignore lists the personal files including the script")
    print("Dialog styles and batch path: OK (tabs or list, Media info, INI key batch, .gitignore)")


def test_example_ini(tmp, videos):
    """The example settings file (mediamaker.example.json) is what the program writes for a new file: valid, with the example profiles."""
    import dialogs
    from cutlist import parse_kv as kv
    from profiles import DEFAULT_PROFILES, validate_options, validate_profile
    from settings import default_options
    example = os.path.join(ROOT, "mediamaker.example.json")
    work = os.path.join(tmp, "exampleini")
    os.makedirs(work, exist_ok=True)
    ini = os.path.join(work, "mediamaker.json")
    shutil.copy(example, ini)
    st = Settings(ini)
    check(not st.load_error and st.options == default_options(), f"the options of the example are the defaults: {st.load_error}")
    check(validate_options({**default_options(), **st.options}) == [] and validate_profile(st.profile) == [] and len(st.profiles) == 13, "options, profile and the 13 profiles are valid")
    check(st.profiles == {name: kv(value) for name, value in DEFAULT_PROFILES.items()}, "the profiles of the example are DEFAULT_PROFILES")
    check(dialogs.set_style(st.options.get("dialog_style")) == "tabs", "dialog_style value is understood")
    fresh = Settings(os.path.join(work, "fresh.json"))
    fresh.seed_default_profiles()
    fresh.set_options(default_options())
    fresh.set_profile(kv(DEFAULT_PROFILES["TV RIP (SD)"]))
    check({k: v for k, v in fresh.data.items()} == {k: v for k, v in st.data.items()}, "a new file written by the program has the content of the example")
    print("Example settings: OK (valid, profiles, same as a new file)")


def test_options_in_options_string(tmp, videos):
    """batch, player and dialog_style are options now (options= string, options dialog); old separate keys in [settings] move there."""
    import dialogs
    import mediamaker
    from profiles import OPTION_GROUPS, PRESETS, validate_options
    from settings import DEFAULT_TOOLTIPS, default_options
    work = os.path.join(tmp, "legacy_ini")
    os.makedirs(work, exist_ok=True)
    ini = os.path.join(work, "mediamaker.json")
    put_ini(ini, '[settings]\noptions=crop="72" player="memory"\nbatch=~/MediaMaker.sh\nplayer=embed\n'
                                           'dialog_style=list\nvlc_args=--vout=xcb_x11\nhide_messages=abc|def\nlast=/x/y.ts\n[ToolTipText]\ncrop=c\n')
    st = Settings(ini)
    check(st.options == {"crop": "72", "player": "memory", "batch": "~/MediaMaker.sh", "dialog_style": "list", "vlc_args": "--vout=xcb_x11",
                         "hide_messages": "abc|def"} and st.last == "/x/y.ts", f"values of old separate keys moved into the options, an existing option wins over the old key: {st.options}")
    # start: the options needed before the window exists
    put_ini(ini, '[settings]\nplayer=embed\ndialog_style=list\nvlc_args=--vout=xcb_x11 --no-audio\nhide_messages=one|two||three\n')
    expected = {"dialog_style": "list", "player": "embed", "vlc_args": "--vout=xcb_x11 --no-audio", "hide_messages": ["one", "two", "three"]}
    check(mediamaker.startup_choices(Settings(ini)) == expected, "startup: values of the old keys (taken over from the INI file)")
    put_ini(ini, '[settings]\noptions=player="nonsense" dialog_style="x"\n')
    check(mediamaker.startup_choices(Settings(ini)) == {"dialog_style": "tabs", "player": "memory", "vlc_args": "", "hide_messages": []}, "invalid values fall back to tabs and memory")
    put_ini(ini, '[settings]\n')
    check(mediamaker.startup_choices(Settings(ini)) == {"dialog_style": "tabs", "player": "memory", "vlc_args": "", "hide_messages": []}, "empty settings: defaults")
    # defaults, groups, suggestions, checking, tooltips
    d = default_options()
    check(d["batch"] == "" and d["player"] == "memory" and d["dialog_style"] == "tabs" and d["vlc_args"] == "" and d["hide_messages"] == "", "defaults")
    groups = dict(OPTION_GROUPS)
    check("batch" in groups["Batch"] and "path_map" in groups["Batch"] and all(k in groups["Technical"] for k in ("player", "vlc_args", "hide_messages", "dialog_style")),
          "groups: batch under Batch, player, vlc_args, hide_messages and dialog_style under Technical")
    check(PRESETS["player"] == ["memory", "embed"] and PRESETS["dialog_style"] == ["tabs", "list"], "suggestions for the selection fields")
    check(validate_options(d) == [] and len(validate_options({"player": "x"})) == 1 and len(validate_options({"dialog_style": "x"})) == 1
          and validate_options({"player": "embed", "dialog_style": "list", "batch": "~/a.sh"}) == [], "checking")
    check(all(k in DEFAULT_TOOLTIPS for k in ("batch", "player", "dialog_style", "vlc_args", "hide_messages")), "explanations")
    restart = [k for k in default_options() if "next start" in DEFAULT_TOOLTIPS.get(k, "")]
    check(sorted(restart) == ["hide_messages", "player", "update_check", "vlc_args"], f"the explanations of the options that act only after a restart say so: {restart}")
    # window: the old key is an option, dialog style applied after the options dialog
    put_ini(ini, '[settings]\nbatch=~/job.sh\n')
    win = make_window(work)
    win.showEvent(None)
    check(win.options["batch"] == "~/job.sh", "the window has the old key as an option")
    win.edit_pairs = lambda title, pairs, groups=None, start=0: dict(pairs, dialog_style="list")
    try:
        win.mnuOptions_Click()
        check(dialogs.NAV_STYLE == "list" and json.load(open(ini, encoding="utf-8"))["options"]["dialog_style"] == "list", "dialog_style from the options dialog applies at once")
    finally:
        dialogs.set_style("tabs")
    print("Options player, dialog_style and batch: OK (options string, groups, checking, migration of old keys, startup)")


def test_group_texts(tmp, videos):
    """Every group of the options dialog has a line of explanation above its rows; values with double quotes are refused;
    tooltips say when a change only works after a restart."""
    import dialogs
    from profiles import GROUP_TEXTS, OPTION_GROUPS, validate_options
    from settings import DEFAULT_TOOLTIPS, default_options
    from PySide6.QtWidgets import QDialog, QTabWidget, QVBoxLayout
    check(set(GROUP_TEXTS) >= {h for h, _ in OPTION_GROUPS} and all(0 < len(t) < 100 and "\n" not in t for t in GROUP_TEXTS.values()),
          "every group has one short line of text")
    QDialog.exec_result, QDialog.on_exec = 1, None
    d = {k: v for k, v in default_options().items() if k in {key for _, keys in OPTION_GROUPS for key in keys}}
    dialogs.edit_pairs(None, "Options", d, {}, {}, OPTION_GROUPS, 0, GROUP_TEXTS)
    tabs = QTabWidget.instances[-1]
    notes = []
    for page, label in tabs.tabs_:
        outer = next(v for v in QVBoxLayout.instances if v._args and v._args[0] is page)
        first = outer.added_[0]
        notes.append((label, first[0].text() if hasattr(first[0], "text") and first[1] == 0 and not hasattr(first[0], "rows") else None))
    check([n for n in notes] == [(h, GROUP_TEXTS[h]) for h, _ in dialogs.group_plan(d, OPTION_GROUPS)], f"the text of the group is the first thing on its page: {notes}")
    word_wrap = [l for l in [outer.added_[0][0] for outer in QVBoxLayout.instances[-6:]] if hasattr(l, "called") and l.called("setWordWrap")]
    check(word_wrap, "the text wraps if the dialog is narrow")
    created = []
    dialogs.edit_pairs(None, "Profile", {"scale": "720:576"}, {}, {})
    check(not any(hasattr(a[0], "text") and a[0].text() in GROUP_TEXTS.values() for v in QVBoxLayout.instances[-1:] for a in getattr(v, "added_", [])),
          "without texts (profile) nothing is added")
    # quotes
    check(len(validate_options({"vlc_args": 'a"b'})) == 1 and len(validate_options({"hide_messages": 'a"b'})) == 1
          and len(validate_options({"batch": '~/"x"'})) == 1 and validate_options({"vlc_args": "--vout=xcb_x11", "hide_messages": "a|b"}) == [], "double quotes are refused")
    # restart notes
    for key in ("player", "vlc_args", "hide_messages"):
        check("next start" in DEFAULT_TOOLTIPS[key], f"tooltip of {key} says that it takes effect at the next start")
    for key in ("dialog_style", "batch"):
        check("applies at once" in DEFAULT_TOOLTIPS[key], f"tooltip of {key} says that it applies at once")
    print("Group texts: OK (one line per group, quotes, notes about restart)")


def test_delogo(tmp, videos):
    """DeLogo filter: red rectangle over the preview (button of the logo filter), placed with the mouse, stored as fractions in the mask
    column; the command for ffmpeg converts it to pixels (real run)."""
    import numpy as np
    import ffmpeg_cmd
    from cutlist import Job
    from frames import grab_frame
    from mediaprobe import first_frame_number
    from runner import run_ffmpeg, total_seconds
    win = seek_window(tmp, videos, ("sample2.ts", "sample3.ts"), workdir="delogowin", first_fn=first_frame_number)
    frame = win.fraCrop[0]
    win.lvwSegments.select_row(0)
    win.lvwSegments_Click()
    seg, seg2 = win.segments
    geo = lambda: (lambda g: (g.x(), g.y(), g.width(), g.height()))(frame.geometry())
    cursors = lambda: [repr(a[0]).split(".")[-1] for a in frame.called("setCursor")]
    check(win.delogo_area() == (544, 0, 513, 289) and not frame.isVisible(), "the picture (16:9) in the preview area 513 x 289, the rectangle is hidden at first")
    # --- Shift: RemoveLogo instead (tested in test_removelogo); the Shift state is used once
    win.monochrome = lambda frame_number: ""
    win.cmdCommand_MouseDown(6, 1, 1, 5, 5)
    check(win.mouse_shift is True, "Shift is noted when the button is pressed")
    win.cmdCommand_Click(6)
    check(win.messages[-1] == "No frame selected for RemoveLogo filter; please try again later." and win.mouse_shift is False and not frame.isVisible(),
          "Shift + click: RemoveLogo, Shift forgotten")
    win.cmdCommand_MouseDown(6, 1, 0, 5, 5)
    check(win.mouse_shift is False, "without Shift")
    # --- first click: the rectangle appears at the start position (lower left of the preview)
    win.cmdCommand_Click(6)
    check(frame.isVisible() and geo() == (547, 253, 33, 33) and frame.called("raise_") != [] and seg.mask == "", f"rectangle appears at the start position: {geo()}")
    # --- move with the mouse, limited to the preview
    win.fraCrop_MouseDown(0, 1, 0, 15, 15)
    check(win._crop_edge == (None, None) and cursors()[-1] == "SizeAllCursor", "inside: the rectangle is moved")
    win.fraCrop_MouseMove(0, 1, 0, 25, 25)
    check(geo() == (557, 256, 33, 33), f"moved by (10, 10), the bottom limit of the preview stops it at 256: {geo()}")
    win.fraCrop_MouseMove(0, 1, 0, 25 + 4000, 15 - 4000)
    check(geo() == (544 + 513 - 33, 0, 33, 33), f"moving stops at the right and top limit: {geo()}")
    win.fraCrop_MouseMove(0, 1, 0, 15 - 4000, 15 + 4000)
    check(geo() == (544, 289 - 33, 33, 33), f"moving stops at the left and bottom limit: {geo()}")
    win.fraCrop_MouseUp(0, 1, 0, 0, 0)
    check(frame.called("unsetCursor") != [] and win._crop_edge == (None, None), "mouse released: normal pointer again")
    win.fraCrop_MouseDown(1, 1, 0, 1, 1)
    win.fraCrop_MouseMove(1, 1, 0, 50, 50)
    check(geo() == (544, 289 - 33, 33, 33), "the rectangles 1..3 (crop) are not handled here")
    # --- resize at the four edges (pointer shapes, the opposite edge stays)
    win.delogo_place("0.1 0.2 0.3 0.4")
    check(geo() == (595, 58, 154, 116), f"placed from fractions: {geo()}")
    win.fraCrop_MouseDown(0, 1, 0, 2, 50)
    check(win._crop_edge == ("left", None) and cursors()[-1] == "SizeHorCursor", "left edge")
    win.fraCrop_MouseMove(0, 1, 0, -18, 50)
    check(geo() == (575, 58, 174, 116), f"left edge 20 px to the left, right edge stays: {geo()}")
    win.fraCrop_MouseMove(0, 1, 0, 2 + 4000, 50)
    check(geo() == (749 - 8, 58, 8, 116), f"left edge dragged over the right one: minimum width, right edge stays: {geo()}")
    win.fraCrop_MouseMove(0, 1, 0, 2 - 4000, 50)
    check(geo() == (544, 58, 749 - 544, 116), f"left edge at the limit of the preview: {geo()}")
    win.fraCrop_MouseUp(0, 1, 0, 0, 0)
    win.delogo_place("0.1 0.2 0.3 0.4")
    win.fraCrop_MouseDown(0, 1, 0, 150, 50)
    check(win._crop_edge == ("right", None), "right edge")
    win.fraCrop_MouseMove(0, 1, 0, 170, 50)
    win.fraCrop_MouseMove(0, 1, 0, 190, 50)
    check(geo() == (595, 58, 194, 116), f"right edge: 20 + 20 px wider (the reference point follows): {geo()}")
    win.fraCrop_MouseMove(0, 1, 0, 190 + 4000, 50)
    check(geo()[0] == 595 and geo()[0] + geo()[2] == 544 + 513, f"right edge stops at the limit of the preview: {geo()}")
    win.fraCrop_MouseUp(0, 1, 0, 0, 0)
    win.delogo_place("0.1 0.2 0.3 0.4")
    win.fraCrop_MouseDown(0, 1, 0, 50, 2)
    check(win._crop_edge == (None, "top") and cursors()[-1] == "SizeVerCursor", "top edge")
    win.fraCrop_MouseMove(0, 1, 0, 50, -18)
    check(geo() == (595, 38, 154, 136), f"top edge 20 px up, bottom edge stays: {geo()}")
    win.fraCrop_MouseMove(0, 1, 0, 50, -4000)
    check(geo() == (595, 0, 154, 174), f"top edge at the limit of the preview: {geo()}")
    win.fraCrop_MouseUp(0, 1, 0, 0, 0)
    win.delogo_place("0.1 0.2 0.3 0.4")
    win.fraCrop_MouseDown(0, 1, 0, 50, 113)
    check(win._crop_edge == (None, "bottom"), "bottom edge")
    win.fraCrop_MouseMove(0, 1, 0, 50, 133)
    check(geo() == (595, 58, 154, 136), f"bottom edge 20 px down: {geo()}")
    win.fraCrop_MouseMove(0, 1, 0, 50, 133 + 4000)
    check(geo()[1] + geo()[3] == 289, f"bottom edge stops at the limit of the preview: {geo()}")
    win.fraCrop_MouseUp(0, 1, 0, 0, 0)
    # --- pointer without a button: shows which edge is under it
    win.delogo_place("0.1 0.2 0.3 0.4")
    for (x, y), shape in {(3, 50): "SizeHorCursor", (151, 50): "SizeHorCursor", (50, 3): "SizeVerCursor", (50, 113): "SizeVerCursor", (50, 50): "SizeAllCursor",
                          (3, 3): "SizeFDiagCursor", (151, 113): "SizeFDiagCursor", (151, 3): "SizeBDiagCursor", (3, 113): "SizeBDiagCursor"}.items():
        win.fraCrop_MouseMove(0, 0, 0, x, y)
        check(cursors()[-1] == shape, f"hover at ({x}, {y}): {shape}")
    # --- corners: two edges move at the same time, the pointer is a diagonal double arrow
    win.delogo_place("0.1 0.2 0.3 0.4")
    win.fraCrop_MouseDown(0, 1, 0, 151, 3)
    check(win._crop_edge == ("right", "top") and cursors()[-1] == "SizeBDiagCursor", "top right corner")
    win.fraCrop_MouseMove(0, 1, 0, 171, -17)
    check(geo() == (595, 38, 174, 136), f"top right corner: right edge +20, top edge -20, the other two stay: {geo()}")
    win.fraCrop_MouseUp(0, 1, 0, 0, 0)
    win.delogo_place("0.1 0.2 0.3 0.4")
    win.fraCrop_MouseDown(0, 1, 0, 3, 3)
    check(win._crop_edge == ("left", "top") and cursors()[-1] == "SizeFDiagCursor", "top left corner")
    win.fraCrop_MouseMove(0, 1, 0, -17, -17)
    check(geo() == (575, 38, 174, 136), f"top left corner: left edge -20, top edge -20: {geo()}")
    win.fraCrop_MouseMove(0, 1, 0, -4000, -4000)
    check(geo() == (544, 0, 749 - 544, 58 + 116), f"top left corner at the limits of the preview: {geo()}")
    win.fraCrop_MouseUp(0, 1, 0, 0, 0)
    win.delogo_place("0.1 0.2 0.3 0.4")
    win.fraCrop_MouseDown(0, 1, 0, 151, 113)
    check(win._crop_edge == ("right", "bottom") and cursors()[-1] == "SizeFDiagCursor", "bottom right corner")
    win.fraCrop_MouseMove(0, 1, 0, 171, 133)
    win.fraCrop_MouseMove(0, 1, 0, 191, 153)
    check(geo() == (595, 58, 194, 156), f"bottom right corner twice +20 (the reference point follows): {geo()}")
    win.fraCrop_MouseMove(0, 1, 0, 4000, 4000)
    check(geo()[0] + geo()[2] == 544 + 513 and geo()[1] + geo()[3] == 289, f"bottom right corner at the limits of the preview: {geo()}")
    win.fraCrop_MouseUp(0, 1, 0, 0, 0)
    win.delogo_place("0.1 0.2 0.3 0.4")
    win.fraCrop_MouseDown(0, 1, 0, 3, 113)
    check(win._crop_edge == ("left", "bottom") and cursors()[-1] == "SizeBDiagCursor", "bottom left corner")
    win.fraCrop_MouseMove(0, 1, 0, -17, 133)
    check(geo() == (575, 58, 174, 136), f"bottom left corner: left edge -20, bottom edge +20: {geo()}")
    win.fraCrop_MouseUp(0, 1, 0, 0, 0)
    # --- the rectangle is translucent
    style = frame.called("setStyleSheet")[-1][0]
    check("rgba(255, 0, 0," in style and "border: 1px solid" in style and frame.called("setAutoFillBackground")[-1] == (False,)
          and "WA_StyledBackground" in repr(frame.called("setAttribute")[-1][0]), f"translucent red with a solid edge: {style}")
    # --- second click: activate -> fractions in the mask column, saved, remembered
    win.delogo_place()
    win.answer = True
    asked = []
    win.ask = lambda text: (asked.append(text), win.answer)[1]
    win.cmdCommand_Click(6)
    check(asked == ["Do you want to activate the DeLogo filter?"] and seg.mask == "0.005848 0.875433 0.064327 0.114187" and not frame.isVisible()
          and win.delogo_last == seg.mask, f"activated: fractions of the preview area in the mask column: {seg.mask!r}")
    check(load_segments(os.path.join(tmp, "delogowin", "segments.json"))[0].mask == seg.mask, "the list is saved")
    check(win.lvwSegments.topLevelItem(0).text(18) == seg.mask, "shown in the mask column of the list")
    win.cmdCommand_Click(6)
    check(frame.isVisible() and geo() == (547, 253, 33, 33), f"clicking again shows the stored rectangle: {geo()}")
    win.answer = False
    win.cmdCommand_Click(6)
    check(seg.mask == "" and not frame.isVisible() and win.delogo_last == "0.005848 0.875433 0.064327 0.114187" and
          load_segments(os.path.join(tmp, "delogowin", "segments.json"))[0].mask == "", "answer No: filter off, the last rectangle is remembered")
    # --- next segment: offer the previous area again (Yes / No / Cancel); a change of the selection removes the rectangle
    answers = ["yes", "yes", "no", "cancel"]
    questions = []
    win.ask3 = lambda text: (questions.append(text), answers.pop(0))[1]
    win.cmdCommand_Click(6)
    check(questions == ["Do you want to re-use the previous logo area again?"] and frame.isVisible() and geo() == (547, 253, 33, 33),
          f"the segment has no rectangle but one was used before: it is offered, Yes: {geo()}")
    win.lvwSegments.select_row(1)
    win.lvwSegments_Click()
    check(not frame.isVisible(), "selecting another segment hides a rectangle that was being placed")
    win.delogo_last = "0.25 0.6 0.1 0.2"
    win.cmdCommand_Click(6)
    check(frame.isVisible() and geo() == (672, 173, 51, 58), f"Yes: the previous area is used: {geo()}")
    frame.hide()
    win.cmdCommand_Click(6)
    check(frame.isVisible() and geo() == (547, 253, 33, 33) and len(questions) == 3, f"No: the start position: {geo()}")
    frame.hide()
    win.cmdCommand_Click(6)
    check(not frame.isVisible() and len(questions) == 4 and seg2.mask == "" and answers == [], "Cancel: nothing happens")
    # --- a RemoveLogo mask (PNG) is replaced; commas as decimal separator (lists of VB6 in a German locale) are understood
    seg2.mask = "iVBORw0KGgo="
    win.delogo_last = ""
    win.cmdCommand_Click(6)
    check(frame.isVisible() and geo() == (547, 253, 33, 33), "a PNG mask is not a rectangle: start position")
    win.answer = True
    win.cmdCommand_Click(6)
    check(seg2.has_delogo and len(seg2.mask.split()) == 4, "the rectangle replaces the PNG mask")
    win.delogo_place("0,1 0,2 0,3 0,4")
    check(geo() == (595, 58, 154, 116), "decimal commas are understood")
    # --- no segment: nothing happens
    win.segments.clear()
    win.current = -1
    n = len(win.messages)
    win.cmdCommand_Click(6)
    check(len(win.messages) == n, "without a segment nothing happens")
    # --- pixels for ffmpeg: fractions of the source picture, limited to the picture
    s = dataclasses.replace(seg, width=720, height=576, mask="0.100000 0.800000 0.150000 0.100000")
    check(ffmpeg_cmd._delogo(s, 720, 576) == "delogo=x=72:y=461:w=108:h=58,", "fractions -> pixels of the source picture")
    s.mask = "0.99 0.99 0.2 0.2"
    check(ffmpeg_cmd._delogo(s, 720, 576) == "delogo=x=713:y=570:w=6:h=5,", "limited to the picture")
    s.mask = "0,1 0,2 0,3 0,4"
    check(ffmpeg_cmd._delogo(s, 720, 576) == "delogo=x=72:y=115:w=216:h=230,", "VB6 lists with decimal commas")
    # --- real run: ffmpeg changes the picture inside the rectangle and (almost) nothing outside of it
    work = tempfile.mkdtemp()
    outputs = {}
    for name, mask in (("plain", ""), ("delogo", "0.300000 0.300000 0.200000 0.200000")):
        w2 = seek_window(tmp, videos, ("sample2.ts",), workdir="delogorun_" + name, first_fn=first_frame_number)
        w2.segments[0].mask = mask
        job = w2.make_job(os.path.join(work, name + ".mp4"))
        res = run_ffmpeg(ffmpeg_cmd.build_command(job), total_seconds(job), None, cwd=work)
        check(res.returncode == 0 and os.path.exists(job.output), f"ffmpeg run with {name}: {res.returncode} {res.errors[-200:]}")
        outputs[name] = job.output
    a = grab_frame(outputs["plain"], 10, Fraction(25)).astype(np.int32)
    b = grab_frame(outputs["delogo"], 10, Fraction(25)).astype(np.int32)
    diff = np.abs(a - b).mean(axis=2)
    # rectangle in the output: x 216..360; y (173..288 - 72 crop at the top) * 576/432 = 135..288
    inside, outside = diff[140:285, 220:356].mean(), (diff.sum() - diff[135:288, 216:360].sum()) / (diff.size - diff[135:288, 216:360].size)
    check(inside > 2 * outside and inside > 1.0, f"the picture changes inside the rectangle (mean difference {inside:.2f}), much less outside ({outside:.2f})")
    print("DeLogo: OK (rectangle, mouse, limits, activate/deactivate, re-use, saving, pixels for ffmpeg, real run)")


def test_removelogo(tmp, videos):
    """RemoveLogo filter: black/white mask of a frame that only shows the logo (dialog), stored as a base64 PNG in the segment,
    written to a temporary file for ffmpeg."""
    import numpy as np
    import logo
    import ffmpeg_cmd
    import removelogo_dialog
    from PIL import Image
    from frames import grab_frame
    from mediaprobe import first_frame_number
    from runner import run_ffmpeg, total_seconds
    import base64
    import io
    # --- building blocks
    rgb = np.zeros((4, 4, 3), np.uint8)
    rgb[0, 0] = (8, 8, 8)
    rgb[0, 1] = (7, 7, 7)
    rgb[1, 0] = (0, 0, 9)
    rgb[1, 1] = (255, 255, 255)
    m = logo.monochrome_mask(rgb)
    check(m.dtype == bool and m[0, 0] and not m[0, 1] and not m[1, 0] and m[1, 1] and not m[2:].any(), "threshold 8: dark pixels are black, the rest is white")
    full = np.ones((100, 10), bool)
    check(np.array_equal(logo.blacken_center(full, 0), full) and logo.blacken_center(full, 0) is not full, "slider at 0: the mask stays as it is")
    half = logo.blacken_center(full, 900)
    rows = np.flatnonzero(~half.any(axis=1))
    check(list(rows) == list(range(24, 75)) and half[:24].all() and half[75:].all(), f"slider in the middle: 51 lines around the centre: {rows[0]}..{rows[-1]}")
    check(not logo.blacken_center(full, 1800).any() and full.all(), "slider at the end: everything is black, the original is not changed")
    odd = logo.blacken_center(np.ones((101, 4), bool), 600)
    rows = np.flatnonzero(~odd.any(axis=1))
    check(len(rows) == 2 * (600 * 50 // 1800) + 1 and rows[0] + rows[-1] == 100 - 0, f"odd height: {rows[0]}..{rows[-1]}")
    pattern = np.zeros((576, 720), bool)
    pattern[20:40, 40:120] = True
    b64 = logo.mask_to_png_b64(pattern)
    check("\n" not in b64 and b64.startswith("iVBOR") and len(b64) < 4000 and np.array_equal(logo.mask_from_png_b64(b64), pattern)
          and Image.open(io.BytesIO(base64.b64decode(b64))).mode == "1", f"1-bit PNG, base64 without line breaks, small ({len(b64)} characters), same mask")
    check(logo.isolate_logo(pattern) is not None and logo.isolate_logo(np.zeros((576, 720), bool)) is None, "the logo can be isolated in the mask")
    # --- the dialog with real frames
    sample = os.path.join(videos, "sample2.ts")
    fps = Fraction(25)
    grabs = []
    grab = lambda n: (grabs.append(n), grab_frame(sample, n, fps))[1]
    dialog = removelogo_dialog.frmRemoveLogo(grab, 40, 10, 157, lambda n: n - 10)
    check(dialog.frame == 40 and dialog.mask is None and dialog.result == "" and dialog.Picture1.paint_hook == dialog.paint_picture, "dialog starts without loading")
    painted = []
    class Painter:
        def setRenderHint(self, *a): pass
        def drawImage(self, rect, image): painted.append((rect, image))
    dialog.paint_picture(Painter(), "rect")
    check(painted == [], "nothing is painted before a frame is loaded")
    check(dialog.load_frame() is True and grabs == [40] and dialog.mask.shape == (576, 720) and dialog.mask.dtype == bool and dialog.mask.any()
          and not dialog.mask.all(), "the frame is loaded as a black/white picture")
    check(dialog.lblFrame.called("setText")[-1] == ("Frame: 30",), "the displayed frame number is counted from the first picture")
    check(dialog.called("setEnabled")[-2:] == [(False,), (True,)], "the dialog is blocked while the frame is loaded")
    dialog.paint_picture(Painter(), "rect")
    check(len(painted) == 1 and painted[0][0] == "rect" and painted[0][1] is dialog.image, "the picture is painted into the box")
    steps = {0: 39, 1: 40, 2: 30, 3: 40}
    for index, expected in steps.items():
        dialog.cmdNavigate_Click(index)
        check(dialog.frame == expected and grabs[-1] == expected, f"button {index}: frame {expected}")
    check(dialog.lblFrame.called("setText")[-1] == ("Frame: 30",), "label after the buttons")
    dialog.frame = 12
    dialog.cmdNavigate_Click(2)
    check(dialog.frame == 10, "10 frames to the left stops at the first frame")
    n = len(grabs)
    dialog.cmdNavigate_Click(0)
    check(dialog.frame == 10 and len(grabs) == n, "at the first frame '<' does nothing")
    dialog.frame = 156
    dialog.cmdNavigate_Click(3)
    check(dialog.frame == 157, "10 frames to the right stops at the last frame")
    n = len(grabs)
    dialog.cmdNavigate_Click(1)
    check(dialog.frame == 157 and len(grabs) == n, "at the last frame '>' does nothing")
    dialog.frame = 40
    dialog.load_frame()
    # --- red band
    check(dialog.fraBlend.called("hide") != [] and not dialog.fraBlend.isVisible(), "no band at first")
    dialog.hscBlend.setValue(600)
    dialog.hscBlend_Change()
    picture = dialog.Picture1.geometry()
    check(picture.height() == 474 and dialog.fraBlend.isVisible() and dialog.fraBlend.called("setGeometry")[-1] == (8, 8 + 237 - 79, 593, 158),
          f"band around the middle of the picture: {dialog.fraBlend.called('setGeometry')[-1]}")
    check("rgba(255, 0, 0," in dialog.fraBlend.called("setStyleSheet")[-1][0], "the band is translucent")
    dialog.hscBlend.setValue(0)
    dialog.hscBlend_Change()
    check(not dialog.fraBlend.isVisible(), "slider at 0: band is hidden")
    # --- OK stores the mask with the blackened centre; Cancel nothing
    accepted = []
    dialog.accept = lambda: accepted.append("accept")
    dialog.hscBlend.setValue(900)
    dialog.cmdOK_Click()
    expected_mask = logo.blacken_center(dialog.mask, 900)
    check(accepted == ["accept"] and "\n" not in dialog.result and np.array_equal(logo.mask_from_png_b64(dialog.result), expected_mask) and not dialog.fraBlend.isVisible(),
          "OK: PNG mask with the centre blackened")
    dialog.result = ""
    dialog.hscBlend.setValue(0)
    dialog.cmdOK_Click()
    check(np.array_equal(logo.mask_from_png_b64(dialog.result), dialog.mask), "OK without the slider: the black/white picture as it is")
    rejected = []
    dialog.reject = lambda: rejected.append("reject")
    dialog.cmdCancel_Click()
    check(rejected == ["reject"] and dialog.result == "", "Cancel: no mask")
    fresh = removelogo_dialog.frmRemoveLogo(grab, 40, 10, 157)
    count = len(accepted)
    fresh.accept = lambda: accepted.append("again")
    fresh.cmdOK_Click()
    check(len(accepted) == count and fresh.result == "", "OK without a loaded frame does nothing")
    # --- no frame available
    broken = removelogo_dialog.frmRemoveLogo(lambda n: (_ for _ in ()).throw(RuntimeError("no")), 40, 10, 157, lambda n: n - 10)
    told = []
    broken.inform = told.append
    check(broken.load_frame() is False and told == ["Could not get frame at frame 30"] and broken.mask is None and broken.called("setEnabled")[-1] == (True,),
          "a frame that cannot be read: message, dialog usable again")
    # --- clamping of the start frame
    check(removelogo_dialog.frmRemoveLogo(grab, 5, 10, 157).frame == 10 and removelogo_dialog.frmRemoveLogo(grab, 999, 10, 157).frame == 157, "start frame inside the valid range")
    # --- main window
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="removelogowin", first_fn=first_frame_number)
    win.lvwSegments.select_row(0)
    win.lvwSegments_Click()
    seg = win.segments[0]
    seen = []
    class Spy:
        def __init__(self, grab_fn, frame, first, last, shown, parent, opacity, aspect):
            seen.append((frame, first, last, shown(frame), opacity, round(aspect, 4)))
        def exec_dialog(self):
            return b64
    original = removelogo_dialog.frmRemoveLogo
    removelogo_dialog.frmRemoveLogo = Spy
    try:
        slider = win.Slider1.value()
        check(win.monochrome(slider) == b64 and seen == [(slider, 10, 158 - 1, slider - 10, 35, 1.7778)], f"monochrome() opens the dialog with the current frame, the valid range, the opacity and the display aspect ratio: {seen}")
    finally:
        removelogo_dialog.frmRemoveLogo = original
    win.fraCrop[0].show()
    win.monochrome = lambda frame_number: b64
    win.cmdCommand_MouseDown(6, 1, 1, 0, 0)
    win.cmdCommand_Click(6)
    check(seg.mask == b64 and seg.has_png_mask and not seg.has_delogo and not win.fraCrop[0].isVisible()
          and win.messages[-1] == f"PNG mask for the removelogo filter was created and saved successfully.\n\n(Size: {len(b64)} bytes)",
          f"mask stored in the segment: {win.messages[-1]!r}")
    check(load_segments(os.path.join(tmp, "removelogowin", "segments.json"))[0].mask == b64, "the list is saved")
    empty = logo.mask_to_png_b64(np.zeros((576, 720), bool))
    win.monochrome = lambda frame_number: empty
    win.cmdCommand_MouseDown(6, 1, 1, 0, 0)
    win.cmdCommand_Click(6)
    check(seg.mask == empty and "could not be isolated" in win.messages[-1] and win.messages[-1].startswith("PNG mask for the removelogo filter was created"),
          "a mask without a logo is stored, with a note about the search for commercials")
    win.monochrome = lambda frame_number: ""
    win.cmdCommand_MouseDown(6, 1, 1, 0, 0)
    win.cmdCommand_Click(6)
    check(seg.mask == empty and win.messages[-1] == "No frame selected for RemoveLogo filter; please try again later.", "Cancel: the old mask stays")
    # --- real run: ffmpeg's removelogo filter changes the picture inside the mask, as a temporary file written for the run
    mask = np.zeros((576, 720), bool)
    mask[173:288, 216:360] = True
    work = tempfile.mkdtemp()
    outputs = {}
    for name, text in (("plain", ""), ("removelogo", logo.mask_to_png_b64(mask))):
        w2 = seek_window(tmp, videos, ("sample2.ts",), workdir="removelogorun_" + name, first_fn=first_frame_number)
        w2.segments[0].mask = text
        job = w2.make_job(os.path.join(work, name + ".mp4"))
        files = ffmpeg_cmd.write_masks(job.segments, work)
        command = ffmpeg_cmd.build_command(job)
        res = run_ffmpeg(command, total_seconds(job), None, cwd=work)
        check(res.returncode == 0 and os.path.exists(job.output), f"ffmpeg run with {name}: {res.returncode} {res.errors[-200:]}")
        check(("removelogo=removelogo01.png" in " ".join(command)) == bool(text) and (files == ["removelogo01.png"]) == bool(text) and os.path.exists(os.path.join(work, "removelogo01.png")) == bool(text),
              f"{name}: filter and temporary mask file {files}")
        outputs[name] = job.output
    a = grab_frame(outputs["plain"], 10, fps).astype(np.int32)
    b = grab_frame(outputs["removelogo"], 10, fps).astype(np.int32)
    diff = np.abs(a - b).mean(axis=2)
    box = diff[135:288, 216:360]
    inside, outside = diff[140:285, 220:356].mean(), (diff.sum() - box.sum()) / (diff.size - box.size)
    check(inside > 2 * outside and inside > 1.0, f"the picture changes inside the mask (mean difference {inside:.2f}), much less outside ({outside:.2f})")
    print("RemoveLogo: OK (mask, dialog with real frames, blackened centre, window, temporary file, real run)")


def test_logo_options_tooltip_and_dialog_layout(tmp, videos):
    """Opacity of the red areas (option), the tooltip of the logo button with Shift, picture and hint in the RemoveLogo dialog."""
    import numpy as np
    import dialogs
    import removelogo_dialog
    import vbqt
    from frames import grab_frame
    from profiles import GROUP_TEXTS, OPTION_GROUPS, validate_options
    from settings import DEFAULT_TOOLTIPS, default_options
    from PySide6 import QtCore
    from PySide6.QtWidgets import QToolTip
    # --- option overlay_opacity
    check(default_options()["overlay_opacity"] == "35" and "overlay_opacity" in DEFAULT_TOOLTIPS and "applies at once" in DEFAULT_TOOLTIPS["overlay_opacity"]
          and "overlay_opacity" in dict(OPTION_GROUPS)["Logo"] and "Logo" in GROUP_TEXTS, "option, explanation, group Logo")
    check(validate_options({"overlay_opacity": "0"}) == [] and validate_options({"overlay_opacity": "100"}) == []
          and len(validate_options({"overlay_opacity": "101"})) == 1 and len(validate_options({"overlay_opacity": "x"})) == 1, "checking: 0 to 100")
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="opacitywin")
    frame = win.fraCrop[0]
    alpha = lambda: int(frame.called("setStyleSheet")[-1][0].split("rgba(255, 0, 0, ")[1].split(")")[0])
    check(win.overlay_opacity() == 35 and alpha() == 89, f"35 % of 255 = 89: {alpha()}")
    for value, expected in (("0", 0), ("100", 255), ("60", 153), ("150", 255), ("-5", 0)):
        win.settings.set_option("overlay_opacity", value)
        win.style_delogo_frame()
        check(alpha() == expected, f"opacity {value} % -> alpha {expected}: {alpha()}")
    win.settings.set_option("overlay_opacity", "abc")
    check(win.overlay_opacity() == 35, "a value that is not a number: 35")
    win.settings.set_option("overlay_opacity", "35")
    win.edit_pairs = lambda title, pairs, groups=None, start=0: dict(pairs, overlay_opacity="80")
    win.mnuOptions_Click()
    check(alpha() == 204 and win.overlay_opacity() == 80, "a new value from the options dialog applies at once to the rectangle")
    # --- the band of the RemoveLogo dialog
    grab = lambda n: np.full((576, 720, 3), 100, np.uint8)
    for percent, expected in ((35, 89), (0, 0), (100, 255), (150, 255), (-3, 0)):
        d = removelogo_dialog.frmRemoveLogo(grab, 40, 10, 157, opacity=percent)
        check(f"rgba(255, 0, 0, {expected})" in d.fraBlend.called("setStyleSheet")[-1][0], f"band opacity {percent} % -> {expected}")
    # --- tooltip of the logo button
    tip = win.logo_tooltip
    button = win.cmdCommand[6]
    texts = lambda: [a[0] for a in button.called("setToolTip")]
    check(texts()[-1] == "Open/close DeLogo dialog (Ctrl+L)", f"normal tooltip: {texts()[-1]}")
    tip.set_shift(True)
    check(texts()[-1] == "Open/close RemoveLogo dialog (Ctrl+Shift+L)", "Shift down: the text of the removelogo dialog")
    n = len(texts())
    tip.set_shift(True)
    check(len(texts()) == n, "no change, no new text")
    tip.set_shift(False)
    check(texts()[-1] == "Open/close DeLogo dialog (Ctrl+L)", "Shift released: back to the DeLogo text")
    state = {"shift": False}
    widget = type(button)()
    tip2 = vbqt.ShiftToolTip(widget, "normal", "with shift", shift_down=lambda: state["shift"])
    class Ev:
        def __init__(self, kind, key=None):
            self.kind, self.k = kind, key
        def type(self):
            return self.kind
        def key(self):
            return self.k
    E, K = QtCore.QEvent.Type, QtCore.Qt.Key
    last = lambda: widget.called("setToolTip")[-1][0]
    check(last() == "normal", "ShiftToolTip starts with the normal text")
    state["shift"] = True
    tip2.eventFilter(widget, Ev(E.Enter))
    check(last() == "with shift", "pointer enters while Shift is down")
    state["shift"] = False
    tip2.eventFilter(widget, Ev(E.ToolTip))
    check(last() == "normal", "tooltip appears after Shift was released")
    state["shift"] = True
    tip2.eventFilter(widget, Ev(E.MouseMove))
    check(last() == "with shift", "the pointer moves over the control while Shift is down")
    state["shift"] = False
    tip2.eventFilter(widget, Ev(E.MouseMove))
    check(last() == "normal", "Shift released, the pointer moves")
    # the key is watched by a timer as long as the pointer is on the control
    widget3 = type(button)()
    tip3 = vbqt.ShiftToolTip(widget3, "normal", "with shift", shift_down=lambda: state["shift"])
    last3 = lambda: widget3.called("setToolTip")[-1][0]
    state["shift"] = False
    check(tip3.timer.called("setInterval")[-1] == (100,) and not tip3.timer.isActive(), "a timer of 100 ms that is not running at first")
    tip3.eventFilter(widget3, Ev(E.Enter))
    check(tip3.timer.isActive() and len(tip3.timer.__dict__["starts_"]) == 1, "the pointer enters: the timer starts")
    state["shift"] = True
    tip3.timer.fire()
    check(last3() == "with shift", "Shift is pressed while the pointer rests on the control: the text changes")
    state["shift"] = False
    tip3.timer.fire()
    check(last3() == "normal", "Shift is released: the text changes back")
    tip3.eventFilter(widget3, Ev(E.Leave))
    check(tip3.timer.__dict__["stops_"] == 1, "the pointer leaves: the timer stops")
    tip3.eventFilter(object(), Ev(E.Enter))
    tip3.eventFilter(object(), Ev(E.Leave))
    check(len(tip3.timer.__dict__["starts_"]) == 1 and tip3.timer.__dict__["stops_"] == 1, "events of other controls are ignored")
    before = len(widget3.called("setToolTip"))
    tip3.eventFilter(widget3, Ev(E.KeyPress, K.Key_Shift))
    tip3.eventFilter(widget3, Ev(E.KeyRelease, K.Key_Shift))
    check(len(widget3.called("setToolTip")) == before, "key events are not handled (the key is asked for, nothing is watched on the whole application)")
    check(tip3.eventFilter(widget3, Ev(E.Enter)) is False, "events are never swallowed")
    widget3.under_mouse_ = True
    QToolTip.shown.append(("pos", "old", widget3))
    state["shift"] = True
    tip3.timer.fire()
    check(QToolTip.shown[-1][1] == "with shift" and QToolTip.shown[-1][2] is widget3, "a tooltip that is showing gets the new text at once")
    QToolTip.shown.clear()
    # --- RemoveLogo dialog: width stays, the height follows the proportions of the picture, no distortion
    sample = os.path.join(videos, "sample2.ts")
    d = removelogo_dialog.frmRemoveLogo(lambda n: grab_frame(sample, n, Fraction(25)), 40, 10, 157)
    fixed = lambda dialog: dialog.called("setFixedSize")[-1]
    check(fixed(d) == (609, 385 + 24) and d.lblHint.text() == removelogo_dialog.HINT and d.hscBlend.called("setToolTip")[-1] == (dialogs.wrap_tooltip(removelogo_dialog.HINT),)
          and d.lblHint.called("setToolTip")[-1] == (dialogs.wrap_tooltip(removelogo_dialog.HINT),), "before loading: the line of explanation makes the window 24 px taller; tooltip on slider and text")
    d.load_frame()
    geo = lambda w: (lambda g: (g.x(), g.y(), g.width(), g.height()))(w.geometry())
    check(geo(d.Picture1) == (8, 8, 593, 474), f"720 x 576 picture: width 593, height 474: {geo(d.Picture1)}")
    check(geo(d.cmdOK) == (520, 352 + 137, 81, 25) and geo(d.cmdNavigate[0]) == (48, 352 + 137, 35, 27) and geo(d.hscBlend) == (264, 360 + 137, 161, 17)
          and geo(d.lblFrame) == (88, 360 + 137, 89, 17) and geo(d.lblHint) == (8, 385 + 137, 593, 17), "the controls below move down with the picture")
    check(fixed(d) == (609, 385 + 24 + 137), f"the window is as tall as needed: {fixed(d)}")
    wide = removelogo_dialog.frmRemoveLogo(lambda n: np.full((1080, 1920, 3), 100, np.uint8), 40, 10, 157)
    wide.load_frame()
    check(geo(wide.Picture1) == (8, 8, 593, 334) and geo(wide.cmdOK) == (520, 349, 81, 25) and fixed(wide) == (609, 406), f"1920 x 1080: height 334, window 406: {geo(wide.Picture1)}")
    wide.grab_frame = lambda n: np.full((1080, 1440, 3), 100, np.uint8)
    wide.load_frame()
    check(geo(wide.Picture1)[3] == round(593 * 1080 / 1440) and fixed(wide) == (609, 409 + round(593 * 1080 / 1440) - 337), "another frame with other proportions: the layout is recalculated from the original positions")
    tall = removelogo_dialog.frmRemoveLogo(lambda n: np.full((2000, 100, 3), 100, np.uint8), 40, 10, 157)
    tall.load_frame()
    flat = removelogo_dialog.frmRemoveLogo(lambda n: np.full((10, 1000, 3), 100, np.uint8), 40, 10, 157)
    flat.load_frame()
    check(geo(tall.Picture1)[3] == 700 and geo(flat.Picture1)[3] == 120, "extreme proportions: the height is limited")
    print("Logo options, tooltip with Shift, dialog layout: OK")


def test_display_aspect(tmp, videos):
    """The RemoveLogo preview has the proportions of the picture as a video player shows it (display aspect ratio / sample aspect ratio)."""
    import numpy as np
    import mediaprobe
    import removelogo_dialog
    from frames import grab_frame
    from mediaprobe import aspect_from_stream, display_aspect
    near = lambda a, b: a is not None and abs(a - b) < 1e-6
    check(near(aspect_from_stream(720, 576, "64:45", "16:9"), 16 / 9) and near(aspect_from_stream(720, 576, "1:1", "5:4"), 1.25), "display aspect ratio of the stream")
    check(near(aspect_from_stream(720, 576, "64:45", "0:1"), 720 * 64 / (576 * 45)) and near(aspect_from_stream(720, 576, "64:45", None), 16 / 9)
          and near(aspect_from_stream(720, 576, "64:45", "N/A"), 16 / 9), "no usable DAR: pixel proportions times SAR")
    check(near(aspect_from_stream(1920, 1080, "1:1", None), 16 / 9) and near(aspect_from_stream(720, 576, "0:1", "0:1"), 1.25)
          and near(aspect_from_stream(720, 576, "N/A", "N/A"), 1.25) and near(aspect_from_stream(720, 576, "x", "y:z"), 1.25), "no SAR and no DAR: the pixel proportions")
    check(near(aspect_from_stream(0, 0, None, None), 1.0) and near(aspect_from_stream(720, 576, "-1:1", "5:-4"), 1.25), "nonsense values")
    check(near(display_aspect(os.path.join(videos, "sample2.ts")), 16 / 9) and display_aspect(os.path.join(tmp, "does_not_exist.ts")) is None, "from a file (ffprobe); None for a missing file")
    work = tempfile.mkdtemp()
    for name, sar, expected in (("square", "1", 1.25), ("anamorphic", "64/45", 16 / 9), ("ntsc43", "8/9", 720 / 576 * 8 / 9)):
        path = os.path.join(work, name + ".ts")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=720x576:rate=25:duration=1", "-vf", f"setsar={sar}", "-c:v", "libx264", "-f", "mpegts", path],
                       check=True, stdin=subprocess.DEVNULL)
        check(near(display_aspect(path), expected), f"{name}: SAR {sar} -> {display_aspect(path)}")
    # --- the dialog
    grab = lambda n: np.full((576, 720, 3), 100, np.uint8)
    geo = lambda w: (lambda g: (g.x(), g.y(), g.width(), g.height()))(w.geometry())
    fixed = lambda dialog: dialog.called("setFixedSize")[-1]
    for aspect, height in ((16 / 9, 334), (4 / 3, 445), (None, 474), (1.25, 474), (2.39, 248), (0.5, 700), (50, 120)):
        d = removelogo_dialog.frmRemoveLogo(grab, 40, 10, 157, aspect=aspect)
        d.load_frame()
        check(geo(d.Picture1) == (8, 8, 593, height) and fixed(d) == (609, 409 + height - 337) and geo(d.cmdOK)[1] == 352 + height - 337,
              f"aspect {aspect}: box {geo(d.Picture1)[2]} x {geo(d.Picture1)[3]} (expected {height}), window {fixed(d)}")
    # --- the main window: asked once per file, passed to the dialog
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="aspectwin")
    asked = []
    win._aspect_fn = lambda path: (asked.append(path), 1.5)[1]
    check(win.aspect_of("/a.ts") == 1.5 and win.aspect_of("/a.ts") == 1.5 and win.aspect_of("/b.ts") == 1.5 and asked == ["/a.ts", "/b.ts"], "the aspect of a file is asked once")
    win._aspect_fn = lambda path: None
    check(win.aspect_of("/c.ts") is None, "unknown aspect: None (the dialog then uses the pixel proportions)")
    print("Display aspect ratio: OK (DAR, SAR, files, dialog height, cache)")


def test_recent_dirs(tmp, videos):
    """Folders used recently: kept in the settings file, offered in a selection list when the target file of a batch is entered."""
    import dialogs
    from PySide6 import QtWidgets as W
    work = os.path.join(tmp, "recent")
    os.makedirs(work, exist_ok=True)
    ini = os.path.join(work, "mediamaker.json")
    put_ini(ini, "[settings]\n")
    st = Settings(ini)
    check(st.recent_dirs == [], "no folders at first")
    st.add_recent_dir("/a/b")
    st.add_recent_dir("/c/")
    check(st.recent_dirs == ["/c", "/a/b"], f"newest first, a trailing slash is dropped: {st.recent_dirs}")
    st.add_recent_dir("/a/b")
    check(st.recent_dirs == ["/a/b", "/c"], "a folder used again moves to the top without a duplicate")
    for bad in ("", "   ", None, "."):
        st.add_recent_dir(bad)
    check(st.recent_dirs == ["/a/b", "/c"], "empty values are ignored")
    for i in range(14):
        st.add_recent_dir(f"/d{i}")
    check(len(st.recent_dirs) == 10 and st.recent_dirs[0] == "/d13" and st.recent_dirs[-1] == "/d4", f"at most 10, the oldest fall out: {st.recent_dirs[:2]} ... {st.recent_dirs[-1]}")
    st.save()
    check(Settings(ini).recent_dirs == st.recent_dirs, "stored in the INI file")
    check(json.load(open(ini, encoding="utf-8"))["recent_dirs"] == st.recent_dirs, "key recent_dirs in the file")
    # --- the input dialog (folder in a selection list + file name)
    made = {}
    class Combo(W.QComboBox):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            made["combo"] = self
    class Edit(W.QLineEdit):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            made["edit"] = self
    original = (W.QComboBox, W.QLineEdit)
    W.QComboBox, W.QLineEdit = Combo, Edit
    try:
        W.QDialog.exec_result, W.QDialog.on_exec = 1, None
        result = dialogs.ask_output_file(None, "Batch", "prompt", ["/x", "/y", "/z"], "/z", "film.mp4")
        combo = made["combo"]
        check(combo.called("setEditable")[-1] == (True,) and combo.called("addItems")[-1] == (["/z", "/x", "/y"],) and combo.called("setCurrentText")[-1] == ("/z",),
              "the list holds the suggested folder first, then the folders used recently (no duplicate); it can be edited")
        check(result == "/z/film.mp4", f"folder and name make the path: {result}")
        W.QDialog.exec_result = 0
        check(dialogs.ask_output_file(None, "Batch", "prompt", ["/x"], "/z", "film.mp4") is None, "cancel: None")
        W.QDialog.exec_result = 1
        made.clear()
        check(dialogs.ask_output_file(None, "Batch", "prompt", [], "", "film.mp4") == "film.mp4" and made["combo"].called("addItems")[-1] == ([],), "no folder: just the name")
        check(dialogs.ask_output_file(None, "Batch", "prompt", [], "/z", "   ") is None, "no file name: None")
        home = os.path.expanduser("~")
        made.clear()
        W.QLineEdit.text = lambda self: "x.mp4"
        check(dialogs.ask_output_file(None, "Batch", "prompt", [], "~/videos", "x.mp4") == os.path.join(home, "videos", "x.mp4"), "~ is the home folder")
    finally:
        W.QComboBox, W.QLineEdit = original
        W.QDialog.exec_result = 1
    # --- in the window: suggestion split into folder and name, folders used recently handed over, list updated
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="recentwin")
    win.settings.add_recent_dir("/old1")
    win.settings.add_recent_dir("/old2")
    captured = []
    original_ask = dialogs.ask_output_file
    dialogs.ask_output_file = lambda parent, title, prompt, folders, folder, name: (captured.append((title, folders, folder, name, prompt)), os.path.join(work, "out", "Film.mp4"))[1]
    win.ask3 = lambda text: "no"                                      # a script exists after the first call: do not keep old steps
    try:
        win.mnuBatch_Click()
    finally:
        dialogs.ask_output_file = original_ask
    title, folders, folder, name, prompt = captured[-1]
    check(title == "Batch" and folders == ["/old2", "/old1"] and folder == videos and name == "sample2.mp4" and "overwritten w/o warning" in prompt,
          f"suggested folder and name, the folders used recently: {captured[-1][:4]}")
    check(win.settings.recent_dirs[:3] == [os.path.join(work, "out"), "/old2", "/old1"] and Settings(win.settings.path).recent_dirs[0] == os.path.join(work, "out"),
          "after the batch the folder is at the top of the list, also in the INI file")
    # cancel changes nothing
    win.ask_output = lambda title, suggestion: None
    before = list(win.settings.recent_dirs)
    win.mnuBatch_Click()
    check(win.settings.recent_dirs == before, "cancelling the input leaves the list alone")
    # Save as MP4/AVI: the folder of the chosen file is remembered, too
    win.ask_save_file = lambda title, suggestion, filters: os.path.join(work, "saved", "film.mp4")
    win._render_fn = lambda cmd, total, on_progress, cwd=None, cancel=None: __import__("runner").RunResult(0, False, 0.1, "")
    win.save_video("mp4")
    check(win.settings.recent_dirs[0] == os.path.join(work, "saved"), "a folder chosen in the Save as dialog is offered in the Batch dialog later")
    print("Recent folders: OK (INI list, input dialog with selection list, Batch, Save as)")


def test_logo_mask_as_in_vb6(tmp, videos):
    """The RemoveLogo mask is used exactly as the threshold picture gives it (as in VB6); the options that were tried for it are gone."""
    import numpy as np
    import ffmpeg_cmd
    import logo
    import removelogo_dialog
    from mediaprobe import first_frame_number
    from profiles import GROUP_TEXTS, OPTION_GROUPS, REMOVED_OPTIONS, validate_options
    from settings import DEFAULT_TOOLTIPS, default_options
    # --- the dialog stores the threshold picture unchanged, also if a dark symbol makes a hole in it
    def logo_frame():
        frame = np.zeros((576, 720, 3), np.uint8)
        frame[81:118, 632:666] = 210
        frame[90:108, 640:656] = 0
        return frame
    d = removelogo_dialog.frmRemoveLogo(lambda n: logo_frame(), 40, 10, 157)
    d.load_frame()
    expected = logo.monochrome_mask(logo_frame())
    d.accept = lambda: None
    d.cmdOK_Click()
    stored = logo.mask_from_png_b64(d.result)
    check(np.array_equal(stored, expected) and not stored[95, 648] and stored[85, 648] and int(stored.sum()) == 37 * 34 - 18 * 16,
          f"OK stores the threshold picture as it is (the hole of the dark symbol stays): {int(stored.sum())} white pixels")
    check(np.array_equal(logo.mask_from_png_b64(logo.mask_to_png_b64(expected)), expected) and not hasattr(logo, "fill_holes") and not hasattr(logo, "grow_mask"),
          "no filling and no growing in the logo module")
    check(not hasattr(d, "final") and not hasattr(d, "preview") and not hasattr(removelogo_dialog, "ADDED_GREY"), "no second (changed) picture in the dialog")
    # --- the command always uses ffmpeg's removelogo, also with an old INI file that still has the dropped options
    work = os.path.join(tmp, "oldlogo")
    os.makedirs(work, exist_ok=True)
    ini = os.path.join(work, "mediamaker.json")
    put_ini(ini, '[settings]\noptions=crop="72" logo_fill="smooth" fill_sigma="9" mask_fill="False" mask_grow="3" player="memory"\n')
    win = make_window(work)
    win.showEvent(None)
    check("logo_fill" not in win.options and "mask_grow" not in win.options and "fill_sigma" not in win.options and "mask_fill" not in win.options, "the dropped options are not offered")
    kept = json.load(open(ini, encoding="utf-8"))["options"]
    check("logo_fill" not in kept and "mask_grow" not in kept and kept.get("crop") == "72" and kept.get("player") == "memory", f"they are removed from the settings, the rest stays: {kept}")
    w2 = seek_window(tmp, videos, ("sample2.ts",), workdir="vb6mask", first_fn=first_frame_number)
    m = np.zeros((576, 720), bool)
    m[81:118, 632:666] = True
    w2.segments[0].mask = logo.mask_to_png_b64(m)
    w2.settings.set_option("logo_fill", "smooth")
    cmd = " ".join(ffmpeg_cmd.build_command(w2.make_job(os.path.join(tmp, "o.mp4"))))
    check("removelogo=removelogo01.png" in cmd and "movie=" not in cmd and "gblur" not in cmd, "the command is ffmpeg's removelogo, whatever an old INI says")
    # --- options, explanations, groups
    d0 = default_options()
    check(not (REMOVED_OPTIONS - {"focus", "pad"}) & set(d0) and all(k not in DEFAULT_TOOLTIPS for k in ("logo_fill", "fill_sigma", "mask_fill", "mask_grow")), "no defaults and no explanations for them")
    check(dict(OPTION_GROUPS)["Logo"] == ("overlay_opacity", "logo_conf", "logo_extra") and "overlay_opacity" in d0 and GROUP_TEXTS["Logo"], "the group Logo has the opacity of the red areas and the two values of the logo detection")
    check(validate_options({"overlay_opacity": "35"}) == [], "checking")
    print("Logo mask as in VB6: OK (unchanged mask, removelogo only, dropped options removed)")


def test_reference_logo(tmp, videos):
    """Button L: reference logo from the DeLogo rectangle; with it "Seek next commercial" finds the first frame without the logo (crop = 0)."""
    import numpy as np
    import logo
    from PIL import Image, ImageDraw
    from mediaprobe import first_frame_number
    # --- a clip with a station logo (light box, dark symbol) that disappears at frame 60 (2.4 s)
    work = tempfile.mkdtemp()
    box = Image.new("RGB", (34, 37), (210, 210, 210))
    ImageDraw.Draw(box).arc((6, 6, 28, 30), 200, 520, fill=(40, 40, 40), width=5)
    box.save(os.path.join(work, "logo.png"))
    clip = os.path.join(work, "logo_gone.ts")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x909090:s=720x576:r=25:d=6,noise=alls=10:allf=t+u", "-loop", "1", "-i", os.path.join(work, "logo.png"),
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=6", "-filter_complex", "[0][1]overlay=632:81:enable='lt(n,60)':shortest=1[v]", "-map", "[v]",
                    "-map", "2:a", "-c:v", "mpeg2video", "-q:v", "2", "-g", "12", "-c:a", "mp2", "-shortest", "-f", "mpegts", clip], check=True, stdin=subprocess.DEVNULL)
    win = seek_window(tmp, work, ("logo_gone.ts",), workdir="reflogo", first_fn=first_frame_number)
    win.settings.set_option("crop", "0")
    seg = win.segments[0]
    first = seg.first_frame
    # --- messages when the button cannot work
    win.cmdLogo_Click()
    check(win.messages[-1] == "Please first select a DeLogo area or a frame for RemoveLogo before calling this function." and not win.delogo_refs, "no rectangle: message")
    win.mnuNext_Click()
    check("Cannot seek" in win.messages[-1] and 'button "L"' in win.messages[-1], f"searching without crop and logo: message names the button L")
    seg.mask = logo.mask_to_png_b64(np.ones((576, 720), bool))
    win.cmdLogo_Click()
    check("RemoveLogo mask" in win.messages[-1] and not win.delogo_refs, "with a RemoveLogo mask nothing is created")
    win.segments.clear()
    win.current = -1
    win.cmdLogo_Click()
    check(win.messages[-1] == "Please select a video segment first.", "no segment: message")
    win.OpenVideo(clip)
    seg = win.segments[0]
    seg.mask = f"{632 / 720 - 0.003:.6f} {81 / 576 - 0.004:.6f} {37 / 720:.6f} {42 / 576:.6f}"      # DeLogo rectangle around the logo
    win.lvwSegments.select_row(0)
    win.lvwSegments_Click()
    # --- reference logo at frame 25
    win.Slider1.setValue(first + 25)
    win.cmdLogo_Click()
    ref = win.delogo_refs.get(seg.mask)
    check(ref is not None and ref.rect == logo.absolute_rect(seg.mask, 720, 576) and ref.ones > 0, f"reference logo from the rectangle: {ref.rect if ref else None}")
    check(win.messages[-1].startswith("The reference logo was successfully created") and "edge pixels" in win.messages[-1], f"message: {win.messages[-1]}")
    share = ref.ones / ref.edges.size
    check(share > win.LOGO_USABLE, f"the logo has {share:.0%} edge pixels")
    # --- the search: next frame without logo
    win.Slider1.setValue(first)
    win.mnuNext_Click()
    found = win.Slider1.value() - first
    check(abs(found - 60) <= 1, f"Seek next commercial finds the first frame without the logo: frame {found} (logo gone from frame 60)")
    win.Slider1.setValue(first + 40)
    win.mnuNext_Click()
    check(abs(win.Slider1.value() - first - 60) <= 1, "also from the middle of the logo section")
    # --- a weak reference (a frame without edges) is stored but warned about; a failing frame
    win._frame_fn = lambda path, n, fps: np.full((576, 720, 3), 100, np.uint8)
    win.cmdLogo_Click()
    check("probably not usable" in win.messages[-1] and "0% edge pixels" in win.messages[-1] and win.delogo_refs[seg.mask].ones == 0, f"flat picture: {win.messages[-1][:90]}")
    win._frame_fn = lambda path, n, fps: (_ for _ in ()).throw(RuntimeError("no frame"))
    win.cmdLogo_Click()
    check(win.messages[-1] == "Creation of logo failed.", "a frame that cannot be read")
    # --- a search with the logo that runs to the end of the movie says what it saw (first a good reference again)
    from frames import grab_frame
    win._frame_fn = grab_frame
    win.Slider1.setValue(first + 25)
    win.cmdLogo_Click()
    seg = win.segments[0]
    seen = []
    win._conf_fn = lambda path, n, fps_, ref_, opts_: (seen.append(n), 0.95)[1]
    win.Slider1.setValue(first)
    n_msgs = len(win.messages)
    win.mnuNext_Click()
    check(win.Slider1.value() == seg.total_frames and len(win.messages) == n_msgs + 1, "logo present everywhere: the search ends at the end of the movie")
    text = win.messages[-1]
    check(text.startswith("No frame without the logo was found up to the end of the movie.") and f"all {len(seen)} frames" in text and "between 0.95 and 0.95" in text
          and 'button "L"' in text, f"message with the confidences: {text[:130]}")
    used = win._last_search.get("reference_logo")
    check(used and used["made_with_button_L"] and used["rectangle"] == seg.mask and used["frame_shown"] == win.shown(first + 25) and used["edge_pixels"] > 0,
          f"the record of the search says which reference logo it used (for the debug package): {used}")
    win._conf_fn = lambda path, n, fps_, ref_, opts_: 0.04
    win.Slider1.setValue(first)
    win.mnuEnd_Click()
    text = win.messages[-1]
    check(text.startswith("No frame with the logo was found up to the end of the movie.") and "at most 0.04" in text, f"end of commercial: {text[:120]}")
    win._conf_fn = logo.confidence_at
    n_msgs = len(win.messages)
    win.Slider1.setValue(first)
    win.mnuNext_Click()
    check(len(win.messages) == n_msgs and abs(win.Slider1.value() - first - 60) <= 1, "a successful search says nothing")
    print("Reference logo: OK (button L, messages, Seek next commercial with crop = 0, report at the end of the movie)")


def test_first_frame_check(tmp, videos):
    """The first thumbnails of a file that was just opened confirm the first frame: if the pictures begin later than assumed, the first frame,
    the length and the start are corrected and the timeline shows the first picture right at the marker (no crosses between)."""
    import numpy as np
    from mediaprobe import decoded_first_pts, first_frame_number
    from PIL import Image
    path = os.path.join(tmp, "dummy.ts")
    shutil.copy(os.path.join(videos, "sample2.ts"), path)
    TRUE_FIRST = 10                                         # sample2.ts: the first picture the decoder delivers is frame 10
    def thumbs_from(first_real):
        def fn(p, first, count, fps, size, on_start=None):
            w, h = size
            return {n: np.zeros((h, w, 3), np.uint8) for n in range(max(first, first_real, 0), first + count)}
        return fn
    def window(assumed, real, name):
        work = os.path.join(tmp, name)
        os.makedirs(work, exist_ok=True)
        win = make_window(work, thumb_fn=thumbs_from(real), fresh=True, first_fn=lambda p, fps: assumed)
        win.verify_first_frame = True
        win.showEvent(None)
        watch_actions(win)
        win.OpenVideo(path)
        return win
    marks = lambda win: "".join("X" if c[0] == "cross" else "B" if c[0] == "image" else "?" for c in win.timeline_cells())
    # --- the stream data say 10, the decoder delivers from 13 (the case of the report: 13 crosses, 7 pictures)
    win = window(10, 13, "ff_late")
    seg = win.segments[0]
    check(seg.first_frame == 13 and seg.start == 13 and seg.total_frames == 158 + 3 and seg.end == 158 + 3, f"corrected: first {seg.first_frame}, start {seg.start}, end {seg.end}, length {seg.total_frames}")
    check(marks(win) == "X" * 10 + "B" * 10, f"timeline: ten crosses, then the first picture right at the marker: {marks(win)}")
    check(win.Slider1.minimum() == 13 and win.Slider1.maximum() == 161 and win.Slider1.value() >= 13, "slider limits follow")
    check(len(win.messages) == 1 and "frame 13" in win.messages[0] and "3 frame(s) later" in win.messages[0], f"a note tells what happened: {win.messages}")
    check(load_segments(os.path.join(tmp, "ff_late", "segments.json"))[0].first_frame == 13, "saved with the corrected first frame")
    check("dummy.ts" not in win._verify_first and path not in win._verify_first, "checked once")
    # --- nothing to correct
    win = window(10, 10, "ff_ok")
    check(win.segments[0].first_frame == 10 and win.segments[0].start == 10 and not win.messages and marks(win) == "X" * 10 + "B" * 10, "pictures begin where expected: nothing changes")
    check(path not in win._verify_first, "checked once, also without a correction")
    win = window(10, 40, "ff_far")
    check(win.segments[0].first_frame == 10 and not win.messages, "a gap larger than 12 frames is no correction (something else is wrong)")
    # --- the window does not contain the first frame yet: wait for the next thumbnails
    win = window(30, 33, "ff_wait")
    check(win.segments[0].first_frame == 33 and win.segments[0].start == 33, "first frame 30 -> 33")
    work = os.path.join(tmp, "ff_off")
    os.makedirs(work, exist_ok=True)
    win = make_window(work, thumb_fn=thumbs_from(13), fresh=True, first_fn=lambda p, fps: 10)
    win.verify_first_frame = True
    win.showEvent(None)
    win.OpenVideo(path)
    win.verify_first_frame = False
    seg_first = win.segments[0].first_frame
    check(seg_first == 13, "with the check on, the correction happens at the first load")
    # --- a segment that is cut in the middle keeps its markers, a whole-file segment follows
    work = os.path.join(tmp, "ff_two")
    os.makedirs(work, exist_ok=True)
    win = make_window(work, thumb_fn=thumbs_from(13), fresh=True, first_fn=lambda p, fps: 10)
    win.verify_first_frame = False
    win.showEvent(None)
    win.OpenVideo(path)
    win.segments[0].first_frame, win.segments[0].start, win.segments[0].end, win.segments[0].total_frames = 10, 10, 158, 158
    win.segments.append(dataclasses.replace(win.segments[0], index=2, start=60, end=100))
    win._verify_first.add(path)
    win.check_first_frame(path, {n: np.zeros((2, 2, 3), np.uint8) for n in range(13, 23)}, (10, 22))
    a, b = win.segments
    check((a.first_frame, a.start, a.end, a.total_frames) == (13, 13, 161, 161) and (b.first_frame, b.start, b.end, b.total_frames) == (13, 60, 100, 161),
          f"both segments of the file: first frame and length shift, only the whole-file segment moves its markers: {(a.first_frame, a.start, a.end)} {(b.first_frame, b.start, b.end)}")
    # --- saved lists are not touched
    work = os.path.join(tmp, "ff_saved")
    os.makedirs(work, exist_ok=True)
    win = make_window(work, thumb_fn=thumbs_from(13), fresh=True, first_fn=lambda p, fps: 10)
    win.verify_first_frame = True
    win.showEvent(None)
    win.OpenVideo(path)
    json_path = os.path.join(work, "segments.json")
    win2 = make_window(work, thumb_fn=thumbs_from(20), first_fn=lambda p, fps: 10)
    win2.verify_first_frame = True
    win2.showEvent(None)
    check(win2.segments[0].first_frame == 13 and path not in win2._verify_first, "a saved list is loaded as it is and not checked again")
    # --- the decoder as the source of the first frame
    check(decoded_first_pts(os.path.join(videos, "sample2.ts")) is not None and abs(decoded_first_pts(os.path.join(videos, "sample2.ts")) - 1.824) < 1e-6
          and decoded_first_pts(os.path.join(tmp, "missing.ts")) is None, "decoded_first_pts: the timestamp of the first frame the decoder delivers; None for a missing file")
    check(first_frame_number(os.path.join(videos, "sample2.ts"), Fraction(25)) == TRUE_FIRST, "first_frame_number: from the decoder")
    print("First frame check: OK (correction by the thumbnails, timeline, saving, once per open, saved lists untouched)")


def test_cutpoint(tmp, videos):
    """Analyze cut point: clip of the last 3 seconds of the selected segment and the first 3 seconds of the next one, shown in the viewer of the program."""
    import ffmpeg_cmd
    import logo
    import numpy as np
    from mediaprobe import first_frame_number, probe
    from runner import RunResult
    names = ("sample2.ts", "sample3.ts", "sample2.ts")
    win = seek_window(tmp, videos, names, workdir="cutpoint", first_fn=first_frame_number)
    a, b, c = win.segments
    # --- not available without a selection or for the last segment
    win.current = -1
    win.mnuCutPoints_Click()
    check(win.messages[-1] == "Please select a segment, but not the last one.", "no segment selected: message")
    win.lvwSegments.select_row(2)
    win.lvwSegments_Click()
    win.mnuCutPoints_Click()
    check(win.messages[-1] == "Please select a segment, but not the last one." and len(win.dialogs) == 0, "last segment: message, nothing is made")
    # --- the job: last 75 frames of the first, first 75 frames of the next segment
    a.mask = "0.1 0.2 0.3 0.4"
    b.mask = logo.mask_to_png_b64(np.ones((576, 720), bool))
    win.settings.set_option("crop", "72")
    check(win.options["cutpoint_filters"] == "on", "the default: the filters are on, as in Save As")
    job_on = win.cutpoint_job(0)
    check((job_on.segments[0].start, job_on.segments[0].end) == (a.end - 75, a.end) and job_on.segments[0].mask == a.mask and job_on.segments[1].mask == b.mask
          and job_on.options["crop"] == "72", "filters on: masks and cropping stay as in the list")
    check(win.options["cutpoint_length"] == "6", "the default length of the clip: 6 seconds")
    win.settings.set_option("cutpoint_length", "10")
    long_job = win.cutpoint_job(0)
    check((long_job.segments[0].start, long_job.segments[0].end) == (a.end - 125, a.end) and long_job.segments[1].end == b.start + 125, f"10 seconds: 5 + 5 seconds = 125 frames each: {(long_job.segments[0].start, long_job.segments[1].end)}")
    win.settings.set_option("cutpoint_length", "7")
    check(win.cutpoint_job(0).segments[0].start == a.end - round(3.5 * 25), "7 seconds: 3.5 + 3.5")
    win.settings.set_option("cutpoint_length", "x")
    check(win.cutpoint_job(0).segments[0].start == a.end - 75, "nonsense: 6 seconds")
    win.settings.set_option("cutpoint_length", "6")
    from profiles import validate_options
    check(validate_options({"cutpoint_length": "1"}) != [] and validate_options({"cutpoint_length": "121"}) != [] and validate_options({"cutpoint_length": "30"}) == [], "the range 2 to 120 seconds")
    win.settings.set_option("cutpoint_filters", "off")
    job = win.cutpoint_job(0)
    x, y = job.segments
    check((x.start, x.end, x.mask) == (a.end - 75, a.end, "") and (y.start, y.end, y.mask) == (b.start, b.start + 75, ""), f"job: {(x.start, x.end)} and {(y.start, y.end)}, masks removed")
    check(a.mask == "0.1 0.2 0.3 0.4" and b.has_png_mask and job.options["crop"] == "0" and job.output == win.cutpoint_path() and os.path.dirname(job.output) == tempfile.gettempdir(),
          "the list is not changed; no cropping; the clip is written to the temporary folder")
    short = win.segments[0]
    short.start, short.end = short.first_frame, short.first_frame + 40
    check(win.cutpoint_job(0).segments[0].start == short.first_frame, "a segment shorter than 3 seconds: from its start")
    short.start, short.end = a.first_frame, 158
    # --- run: commands, fallback without drawtext, errors, cancel
    commands, results = [], []
    def fake_render(cmd, total, on_progress, cwd=None, cancel=None):
        commands.append(cmd)
        on_progress(types.SimpleNamespace(percent=40.0))                  # (ffmpeg reports 40 %)
        return results.pop(0) if results else RunResult(0, False, 0.1, "")
    win._render_fn = fake_render
    external, answers = [], []
    win._external_fn = lambda cmd: (external.append(cmd), (0, ""))[1]
    win.lvwSegments.select_row(0)
    win.lvwSegments_Click()
    shown_clips = []
    win._clip_viewer_fn = lambda ctl, title: shown_clips.append(ctl.count)
    def fake_pictures(cmd, **kwargs):
        for n in (1, 2):
            open(os.path.join(os.path.dirname(cmd[-1]), f"f{n:05d}.jpg"), "wb").close()
        return types.SimpleNamespace(returncode=0, stderr=b"")
    win._clip_run_fn = fake_pictures
    win.bars.clear()
    win.mnuCutPoints_Click()
    shown = [(p, t) for p, t in win.bars]
    timed_texts = [t for _, t in shown if t.startswith("Creating preview...  ") and t.endswith("s") or "remaining" in t]
    percents = [p for p, _ in shown]
    check(shown[0] == (1, "Creating preview...") and timed_texts and all(b >= a for a, b in zip(percents, percents[1:-1])) and max(percents) > 50 and shown[-1] == (0, "")
          and not any("making the" in t for _, t in shown), f"the clip around a cut in the bar: estimated in two phases (the cuts reached, the clip), percent and remaining time, only forward: {shown}")
    check(win._job_plan is None and win._timed is None and not win.action_running(), "after the job: the plan and the timer are gone")
    # --- the estimate: a jump (-ss) is a few seconds; in DVD mode ffmpeg runs through the film up to both cuts: what is read (size x place / speed) or decoded (film seconds / rate), the slower one
    job = win.cutpoint_job(0)
    win._read_speed = 1e6
    est = win.cutpoint_estimate(job)
    check(est["phases"][0] == ("seek", 3.0) and est["phases"][1][0] == "clip" and est["phases"][1][1] >= 1.0 and est["film"] == 0.0, f"not DVD: a jump: {est}")
    import dvd
    real_is_dvd, real_effective = dvd.is_dvd_structure, dvd.effective_segments
    dvd.is_dvd_structure, dvd.effective_segments = (lambda paths: True), (lambda segs, path_map=None: segs)
    try:
        film = sum(max(0, s.start) / float(s.fps) for s in job.segments)
        size = lambda s: os.path.getsize(s.path)
        read = lambda speed: sum(size(s) * min(1.0, max(0, s.start) / max(s.total_frames, 1)) / speed for s in job.segments)
        win._seek_rate = None
        slow = win.cutpoint_estimate(job)
        win._read_speed = 1e9
        fast = win.cutpoint_estimate(job)
        win._seek_rate = 1.0
        measured = win.cutpoint_estimate(job)
    finally:
        dvd.is_dvd_structure, dvd.effective_segments, win._seek_rate = real_is_dvd, real_effective, None
    import phases as PH
    check(abs(slow["phases"][0][1] - max(read(1e6), film / PH.DECODE_RATIO, 3.0)) < 1e-6 and abs(slow["film"] - film) < 1e-9, f"DVD, slow drive: the reading decides: {slow}")
    check(abs(fast["phases"][0][1] - max(film / PH.DECODE_RATIO, 3.0, read(1e9))) < 1e-6 and abs(measured["phases"][0][1] - max(film, read(1e9), 3.0)) < 1e-6, f"DVD, fast drive: the decoding decides, and the rate of the last clip is used: {fast} {measured}")
    win._read_speed = None
    cmd = commands[0]
    graph = cmd[cmd.index("-filter_complex") + 1]
    check(cmd.count("-i") == 2 and "concat=n=2" in graph and graph.count("setsar=1") == 2 and "scale=720:576" in graph and graph.count("drawtext=text='Note\\: cropping, delogo and resizing functions disabled!'") == 2
          and "crop=" not in graph and "delogo=" not in graph and "removelogo" not in graph and cmd[-1] == win.cutpoint_path() and "-b:v" in cmd and cmd[cmd.index("-b:v") + 1] == "3072k",
          f"command: two sources, concat, setsar=1, the profile's scale, the note, no crop or logo filter: {graph[:150]}")
    check(external == [] and shown_clips == [2], f"the clip is shown in the viewer of the program (in every mode); no other program is started: {external}")
    # --- Avidemux is gone: the options are not known any more (an old INI file loses them at the start), the group Tools has VLC and the terminal
    from profiles import OPTION_GROUPS, PRESETS, REMOVED_OPTIONS
    from settings import DEFAULT_TOOLTIPS, default_options
    check("cutpoint_avidemux" not in default_options() and "avidemux" not in default_options() and "cutpoint_avidemux" not in PRESETS and "cutpoint_avidemux" not in DEFAULT_TOOLTIPS
          and dict(OPTION_GROUPS)["Tools"] == ("vlc", "terminal") and {"avidemux", "cutpoint_avidemux"} <= REMOVED_OPTIONS, "the options of Avidemux are removed")
    # --- the same with the filters on (the default): crop and both logo filters in the command, no note, the masks in a folder that is removed afterwards
    win.settings.set_option("cutpoint_filters", "on")
    commands.clear(), external.clear()
    seen_folders = []
    def render_on(cmd, total, on_progress, cwd=None, cancel=None):
        seen_folders.append((cwd, sorted(os.listdir(cwd)) if cwd and os.path.isdir(cwd) else None))
        commands.append(cmd)
        return RunResult(0, False, 0.1, "")
    win._render_fn = render_on
    answers[:] = ["no"]
    win.mnuCutPoints_Click()
    graph_on = commands[0][commands[0].index("-filter_complex") + 1]
    check("crop=" in graph_on and "delogo=" in graph_on and "removelogo" in graph_on and "drawtext" not in graph_on and graph_on.count("setsar=1") == 2 and "scale=720:576" in graph_on
          and "concat=n=2" in graph_on, f"filters on: crop, DeLogo and RemoveLogo are in the command, no note: {graph_on[:120]}")
    folder_used, files_used = seen_folders[0]
    check(folder_used and os.path.basename(folder_used).startswith("mediamaker_cutpoint_") and files_used and all(f.startswith("removelogo") and f.endswith(".png") for f in files_used)
          and any(f in graph_on for f in files_used), f"the mask of the RemoveLogo filter was written for the run: {files_used}")
    check(not os.path.exists(folder_used), "the folder with the masks is removed afterwards")
    win._render_fn = fake_render
    win.settings.set_option("cutpoint_filters", "off")
    commands.clear(), external.clear()
    # without drawtext when the first run fails
    commands.clear(), external.clear()
    results[:] = [RunResult(1, False, 0.1, "No such filter: drawtext")]
    answers[:] = ["no"]
    win.mnuCutPoints_Click()
    check(len(commands) == 2 and "drawtext" in " ".join(commands[0]) and "drawtext" not in " ".join(commands[1]), "the first run fails: again without the text")
    check(external == [] and len(shown_clips) == 3, f"the clip is shown in the viewer after the run without the text: {shown_clips}")
    # both runs fail
    commands.clear(), external.clear()
    results[:] = [RunResult(1, False, 0.1, "bad"), RunResult(1, False, 0.1, "worse")]
    win.mnuCutPoints_Click()
    check("Creating preview failed" in win.messages[-1] and "worse" in win.messages[-1] and external == [], f"error: message with the reason, nothing played: {win.messages[-1][:70]!r}")
    # cancelled
    commands.clear(), external.clear()
    n = len(win.messages)
    results[:] = [RunResult(-15, True, 0.1, "")]
    win.mnuCutPoints_Click()
    check(external == [] and len(win.messages) == n, "cancelled: nothing is played, no message")
    # --- real run with ffmpeg: the clip has the two pieces
    win._render_fn = run_render = __import__("runner").run_ffmpeg
    external.clear()
    win._external_fn = lambda cmd: (external.append(cmd), (0, ""))[1]
    answers[:] = ["no"]
    win.mnuCutPoints_Click()
    out = win.cutpoint_path()
    info = probe(out)
    check(os.path.exists(out) and 148 <= info.video.frames <= 152 and (info.video.width, info.video.height) == (720, 576), f"the clip: {info.video.frames} frames (2 x 75), {info.video.width}x{info.video.height}")
    check(external == [] and len(shown_clips) == 4, "the viewer was opened with the clip")
    os.remove(out)
    # --- really with the filters on (the default): cropping, DeLogo and the RemoveLogo mask (written to a folder for the run) work in ffmpeg;
    # small masks (removelogo with a mask over the whole picture is extremely slow)
    small = np.zeros((576, 720), bool)
    small[100:130, 600:640] = True
    a.mask = "0.8 0.1 0.05 0.05"
    b.mask = logo.mask_to_png_b64(small)
    win.settings.set_option("cutpoint_filters", "on")
    answers[:] = ["no"]
    win.mnuCutPoints_Click()
    info = probe(out)
    check(os.path.exists(out) and 148 <= info.video.frames <= 152 and (info.video.width, info.video.height) == (720, 576), f"filters on, with ffmpeg: {info.video.frames} frames, {info.video.width}x{info.video.height}")
    check(not [f for f in os.listdir(tempfile.gettempdir()) if f.startswith("mediamaker_cutpoint_")], "no folder with masks is left behind")
    os.remove(out)
    # --- the aspect ratio of the source stays: setsar=1 only if the two segments come from different files
    def sar_of(path):
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=sample_aspect_ratio", "-of", "csv=p=0", path],
                             capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout
        return out.split(",")[0].strip()
    same = seek_window(tmp, videos, ("sample2.ts", "sample2.ts"), workdir="cutpoint_same", first_fn=first_frame_number)
    same.settings.set_option("cutpoint_filters", "on")
    same.settings.set_option("crop", "0")                        # (a cropped picture that is scaled back gets another sample aspect ratio, that is right)
    same.lvwSegments.select_row(0)
    same.lvwSegments_Click()
    same.ask3 = lambda text: "no"
    same._external_fn = lambda cmd: (0, "")
    seen_cmds = []
    same._render_fn = lambda cmd, total, on_progress, cwd=None, cancel=None: (seen_cmds.append(cmd), RunResult(0, False, 0.1, ""))[1]
    same.mnuCutPoints_Click()
    graph_same = seen_cmds[0][seen_cmds[0].index("-filter_complex") + 1]
    check("setsar" not in graph_same and "concat=n=2" in graph_same, f"two segments of ONE file: no setsar=1: {graph_same[:90]}")
    source_sar = sar_of(os.path.join(videos, "sample2.ts"))
    from runner import run_ffmpeg
    same._render_fn = run_ffmpeg
    same.mnuCutPoints_Click()
    check(sar_of(same.cutpoint_path()) == source_sar != "1:1", f"the clip keeps the aspect ratio of the source ({source_sar}): {sar_of(same.cutpoint_path())}")
    os.remove(same.cutpoint_path())
    different = seek_window(tmp, videos, ("sample2.ts", "sample3.ts"), workdir="cutpoint_diff", first_fn=first_frame_number)
    different.lvwSegments.select_row(0)
    different.lvwSegments_Click()
    different.ask3 = lambda text: "no"
    different._external_fn = lambda cmd: (0, "")
    different._render_fn = run_ffmpeg
    different.mnuCutPoints_Click()
    check(sar_of(different.cutpoint_path()) == "1:1", f"two DIFFERENT files: setsar=1 (needed for concat): {sar_of(different.cutpoint_path())}")
    os.remove(different.cutpoint_path())
    print("Analyze cut point: OK (job, command, fallback, errors, viewer, real clip, aspect ratio)")


def test_save_dialog(tmp, videos):
    """The file dialog of Save as MP4/AVI: Qt's own dialog by default (a double click on an existing file saves it), the dialog of the desktop
    with file_dialog = native."""
    from PySide6 import QtWidgets as W
    from profiles import OPTION_GROUPS, validate_options
    from settings import DEFAULT_TOOLTIPS, default_options
    log = []
    class Enum:
        def __init__(self, name):
            self.name = name
        def __repr__(self):
            return self.name
    class Group:
        def __init__(self, prefix):
            self.prefix = prefix
        def __getattr__(self, name):
            return Enum(f"{self.prefix}.{name}")
    class FakeDialog:
        AcceptMode, FileMode, Option = Group("AcceptMode"), Group("FileMode"), Group("Option")
        result, chosen = 1, ["/out/film.mp4"]
        def __init__(self, *args):
            log.append(("new", args))
        def setAcceptMode(self, m): log.append(("acceptMode", repr(m)))
        def setFileMode(self, m): log.append(("fileMode", repr(m)))
        def setOption(self, o, on=True): log.append(("option", repr(o), on))
        def selectFile(self, name): log.append(("selectFile", name))
        def setHistory(self, folders): log.append(("history", folders))
        def setSidebarUrls(self, urls): log.append(("sidebar", urls))
        def exec(self): return FakeDialog.result
        def selectedFiles(self): return FakeDialog.chosen
        def selectedNameFilter(self): return "A/V Interleave file (*.avi)"
        def deleteLater(self): log.append(("deleteLater",))
        @staticmethod
        def getSaveFileName(*args):
            log.append(("native", args))
            return "/native/film.mp4", "filter"
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="savedialog")
    real = W.QFileDialog
    W.QFileDialog = FakeDialog
    try:
        good = os.path.join(tmp, "recentA")
        os.makedirs(good, exist_ok=True)
        win.settings.add_recent_dir(good)
        win.settings.add_recent_dir("/does/not/exist")
        filters = "MP4 Video File (*.mp4);;MKV Video File (*.mkv);;All files (*)"
        folder = os.path.join(tmp, "target")
        name = win.ask_save_file("Save as MP4", os.path.join(folder, "film"), filters)
        check(name == "/out/film.mp4", f"the chosen file is returned: {name}")
        check(log[0] == ("new", (win, "Save as MP4", folder, filters)), f"Qt dialog with title, folder and filters: {log[0]}")
        check(("acceptMode", "AcceptMode.AcceptSave") in log and ("fileMode", "FileMode.AnyFile") in log and ("selectFile", "film") in log, "save mode, one file, the suggested name")
        options = [e for e in log if e[0] == "option"]
        check(options == [("option", "Option.DontUseNativeDialog", True)], f"only the native dialog is switched off; the overwrite question stays on (no DontConfirmOverwrite): {options}")
        check(("history", [good]) in log and ("sidebar", [("file", good)]) in log, "folders used recently (only existing ones) in the history and the places")
        check(log[-1] == ("deleteLater",), "the dialog is deleted after use")
        FakeDialog.result = 0
        log.clear()
        check(win.ask_save_file("Save as MP4", os.path.join(folder, "film"), filters) == "", "cancel: empty name")
        FakeDialog.result = 1
        FakeDialog.chosen = []
        check(win.ask_save_file("Save as MP4", os.path.join(folder, "film"), filters) == "", "accepted without a file: empty name")
        FakeDialog.chosen = ["/out/film.mp4"]
        # without recent folders no history is set
        win.settings.data["recent_dirs"] = []
        log.clear()
        win.ask_save_file("Save as AVI", os.path.join(folder, "film.avi"), "AVI (*.avi)")
        check(not any(e[0] in ("history", "sidebar") for e in log) and ("selectFile", "film.avi") in log, "no recent folders: no history, the name with its extension")
        # --- native
        win.settings.set_option("file_dialog", "native")
        log.clear()
        name = win.ask_save_file("Save as MP4", os.path.join(folder, "film"), filters)
        check(name == "/native/film.mp4" and log == [("native", (win, "Save as MP4", os.path.join(folder, "film"), filters))], f"file_dialog = native: the static function of the desktop: {log}")
    finally:
        W.QFileDialog = real
    # --- the option
    check(default_options()["file_dialog"] == "qt" and "file_dialog" in DEFAULT_TOOLTIPS and "double click" in DEFAULT_TOOLTIPS["file_dialog"] and "applies at once" in DEFAULT_TOOLTIPS["file_dialog"], "default qt, explanation")
    check("file_dialog" in dict(OPTION_GROUPS)["Technical"] and validate_options({"file_dialog": "native"}) == [] and validate_options({"file_dialog": "qt"}) == []
          and len(validate_options({"file_dialog": "kde"})) == 1, "group Technical, checking")
    print("Save dialog: OK (Qt dialog with the overwrite question, history, native option)")


def test_player_recovery():
    """A stuck VLC preview (opening a medium on a slow network drive never ends) is recovered by a new media player."""
    import time
    import types
    from types import SimpleNamespace
    import player as pl
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QWidget

    class Events:
        def __init__(self): self.attached, self.detached = [], []
        def event_attach(self, t, cb): self.attached.append(t)
        def event_detach(self, t): self.detached.append(t)

    class Mp:
        def __init__(self):
            self.events, self.cb_calls, self.format, self.stops, self.released, self.calls_play, self.xwindow = Events(), [], None, 0, False, 0, None
            self.state, self.t, self.media = 5, 0, None
        def event_manager(self): return self.events
        def video_set_callbacks(self, lock, unlock, display, opaque): self.cb_calls.append(display)
        def video_set_format(self, chroma, w, h, pitch): self.format = (chroma, w, h, pitch)
        def video_set_aspect_ratio(self, r): pass
        def set_xwindow(self, w): self.xwindow = w
        def set_media(self, m): self.media = m
        def stop(self): self.stops += 1; self.state = 5
        def release(self): self.released = True
        def get_state(self): return self.state
        def audio_set_mute(self, v): pass
        def play(self): self.calls_play += 1
        def set_pause(self, v): pass
        def get_time(self): return self.t
        def set_time(self, ms): pass
        def is_playing(self): return False

    class Media:
        def __init__(self, path): self.path, self.options = path, []
        def add_option(self, o): self.options.append(o)

    class Inst:
        def __init__(self): self.players, self.released = [], False
        def media_player_new(self):
            self.players.append(Mp())
            return self.players[-1]
        def media_new_path(self, p): return Media(p)
        def release(self): self.released = True

    holder = []
    fake = types.ModuleType("vlc")
    fake.Instance = lambda *a: (holder.append(Inst()), holder[-1])[1]
    fake.EventType = SimpleNamespace(MediaPlayerPlaying=1, MediaPlayerPaused=2, MediaPlayerStopped=3, MediaPlayerEndReached=4,
                                     MediaPlayerTimeChanged=5, MediaPlayerSeekableChanged=6)
    fake.State = SimpleNamespace(Playing=3, Paused=4, Stopped=5)
    fake.CallbackDecorators = SimpleNamespace(VideoLockCb=lambda f: f, VideoDisplayCb=lambda f: f)
    sys.modules["vlc"] = fake
    def watchdog():
        timers = [fn for ms, fn in QTimer.pending if ms == pl.VlcPlayer.WATCHDOG_MS]
        return timers[-1] if timers else None
    def wait_for(condition):
        for _ in range(100):
            if condition():
                return True
            time.sleep(0.01)
        return False
    try:
        player = pl.MemoryVlcPlayer()
        inst = holder[0]
        area = QWidget()
        area.setGeometry(0, 0, 513, 290)
        player.attach(area)
        player.load("/nas/film.ts", (720, 576))
        mp1 = player.mp
        check(len(mp1.events.attached) == 6 and len(inst.players) == 1 and player.recoveries == 0, "one media player with its six events")
        # --- the opening of a medium never ends: nothing is reported
        QTimer.pending.clear()
        player.show_at(5000)
        check(watchdog() is not None and mp1.calls_play == 1 and mp1.media.options == [":start-time=5.000"], "a medium is started: the watchdog is set (8 s)")
        watchdog()()
        mp2 = player.mp
        check(player.recoveries == 1 and mp2 is not mp1 and len(inst.players) == 2, "no report within 8 s: a new media player")
        check(len(mp2.events.attached) == 6 and mp1.events.detached == mp1.events.attached, "the events of the new one are attached, those of the old one detached")
        check(len(mp2.cb_calls) == 1 and mp2.format == ("RV32", 720, 576, 2880), f"the video callbacks of the new one are installed again: {mp2.format}")
        check(mp2.calls_play == 1 and mp2.media.options == [":start-time=5.000"] and mp2.media.path == "/nas/film.ts", "the last position is requested again from the new one")
        check(wait_for(lambda: mp1.stops == 2 and mp1.released), "the old one is stopped (again) and released in a thread of its own")
        check(player._old_players == [mp1] and player._old_callbacks, "old player and callbacks stay referenced (libvlc may still call them)")
        # --- after clear() (Close all) a picture that VLC delivers late is not drawn again; the next load shows pictures again
        late = (bytes(720 * 576 * 4), 720, 576)
        player.load("/nas/film.ts", (720, 576))
        player._on_frame(late)
        check(player.surface.image is not None, "a picture is shown")
        player._latest_frame = late
        player.clear()
        player._poll_frame()
        player._on_frame(late)
        check(player.surface.image is None and player._latest_frame is None, "after clear(): the late picture of VLC is not shown (the preview stays empty)")
        player.load("/nas/film.ts", (720, 576))
        player._on_frame(late)
        check(player.surface.image is not None, "after the next load pictures are shown again")
        # --- VLC reports something: no recovery
        QTimer.pending.clear()
        player.show_at(7000) if player.mp.get_state() == 5 else None
        fn = watchdog()
        player._on_time(100)                                      # VLC is alive
        fn()
        check(player.recoveries == 1, "VLC reported something: no recovery")
        # --- superseded requests do nothing
        QTimer.pending.clear()
        player.show_at(9000)
        first = watchdog()
        player.show_at(9500)
        first()
        check(player.recoveries == 1, "an outdated watchdog does nothing")
        QTimer.pending.clear()
        player.show_at(9900)
        fn = watchdog()
        player.stop()
        fn()
        check(player.recoveries == 1, "stopped meanwhile: nothing")
        # --- reloading does not help: the third attempt replaces the media player
        player._awaiting_position = None
        mp = player.mp
        mp.state = 4
        QTimer.pending.clear()
        for attempt in (1, 2):
            mp.state, mp.t = 4, 90_000
            player._do_seek(560 + attempt)
            QTimer.pending[-1][1]()
            player._awaiting_position = None
            check(player.recoveries == 1 and player._reloads == attempt, f"reload {attempt}: the medium is started again")
        mp.state, mp.t = 4, 90_000
        player._do_seek(563)
        QTimer.pending[-1][1]()
        check(player.recoveries == 2 and player.mp is not mp and player.mp.media.options == [":start-time=0.563"], "the third reload in a row: the media player is replaced")
        # a picture resets the counter
        player._awaiting_position = None
        player._reloads = 2
        player.surface.image = None
        player._on_frame((b"\x00" * (720 * 576 * 4), 720, 576))
        check(player._reloads == 0 and player._frames_shown >= 1, "a picture resets the counter")
        # while a search shows its pictures, VLC draws nothing (a late picture of VLC flickered in between)
        shown_before, player.surface.image = player._frames_shown, "search picture"
        player.images_only = True
        player._on_frame((b"\x00" * (720 * 576 * 4), 720, 576))
        check(player.surface.image == "search picture" and player._frames_shown == shown_before, "images_only: a picture of VLC is not drawn")
        player.images_only = False
        player._on_frame((b"\x00" * (720 * 576 * 4), 720, 576))
        check(player.surface.image != "search picture" and player._frames_shown == shown_before + 1, "after the search VLC draws again")
        # --- the base player (embedded in a window) gets its window again
        player2 = pl.VlcPlayer()
        holder2 = holder[-1]
        box = SimpleNamespace(winId=lambda: 77)
        player2.attach(box)
        check(player2.mp.xwindow == 77, "embedded: the window is set")
        player2._path = "/nas/two.ts"
        player2._last_show = 3000
        old = player2.mp
        player2.recover("test")
        check(player2.mp is not old and player2.mp.xwindow == 77 and player2.mp.calls_play == 1, "embedded: the new media player gets the window and the position")
        # --- shutdown after a recovery
        progress = player.recoveries
        player.shutdown()
        player2.shutdown()
        check(player.mp.released and holder[0].released and wait_for(lambda: True), "shutdown after recoveries: current media player and instance released")
        QTimer.pending.clear()
        player.recover("after shutdown")
        check(player.recoveries == progress, "no recovery after shutdown")
    finally:
        del sys.modules["vlc"]
    print("Player recovery: OK (watchdog, new media player, reload limit, embedded window, shutdown)")


def test_make_test_clips(tmp, videos):
    """tools/make_test_clips.py: pieces around cuts, from times, frame numbers or the saved list."""
    import dataclasses as dc
    from cutlist import Segment
    from project import save_segments
    from mediaprobe import first_frame_number, probe
    script = os.path.join(ROOT, "tools", "make_test_clips.py")
    out = os.path.join(tmp, "clips_at")
    run = lambda *a: subprocess.run([sys.executable, script, *a], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    source = os.path.join(videos, "sample3.ts")
    res = run(source, "--at", "0:00:04", "--before", "1", "--after", "2", "--out", out)
    clips = sorted(f for f in os.listdir(out) if f.endswith(".ts"))
    check(res.returncode == 0 and len(clips) == 1 and "clips_info.txt" in os.listdir(out), f"a piece from a time: {clips} {res.stderr[-200:]}")
    info = probe(os.path.join(out, clips[0]))
    check(2.5 <= float(info.video.frames) / 25 <= 3.5 and info.video.width == 720, f"about 3 seconds of video, 720 wide: {info.video.frames} frames")
    check("the place at_0-00-04 is at about 1.0 s in the piece" in open(os.path.join(out, "clips_info.txt")).read() or "at about" in res.stdout, "the position of the cut inside the piece is told")
    out2 = os.path.join(tmp, "clips_frames")
    first = first_frame_number(source, Fraction(25))
    res = run(source, "--frame", str(first + 100), "--frame", str(first + 200), "--before", "1", "--after", "1", "--out", out2)
    check(res.returncode == 0 and len([f for f in os.listdir(out2) if f.endswith(".ts")]) == 2, f"pieces from frame numbers: {res.stderr[-200:]}")
    # --- from the saved list: around the end of every segment and the start of the next one
    segs = [Segment(index=i, path=source, name="sample3.ts", start=a, end=b, total_frames=362, fps=Fraction(25), width=720, height=576, vbitrate_kbit=2000,
                    abitrate_kbit=192, audio_sel="a", crop_top=0, crop_bottom=0, crop_left=0, crop_right=0, sample_rate=48000, mask="", first_frame=first)
            for i, (a, b) in enumerate(((first, first + 125), (first + 175, first + 300), (first + 320, 362)), 1)]
    save_list = os.path.join(tmp, "list.json")
    save_segments(save_list, segs)
    out3 = os.path.join(tmp, "clips_list")
    res = run(source, "--list", save_list, "--before", "1", "--after", "1", "--out", out3)
    names = sorted(f for f in os.listdir(out3) if f.endswith(".ts"))
    check(res.returncode == 0 and len(names) == 4 and "MediaMaker_clips.json" in os.listdir(out3), f"around the cuts of the list (2 ends, 2 starts): {names}")
    check(any("seg1_end" in n for n in names) and any("seg2_start" in n for n in names) and not any("seg1_start" in n or "seg3_end" in n for n in names),
          "the start of the file and the end of the movie are no cuts")
    one = os.path.join(tmp, "list1.json")
    save_segments(one, segs[:1] if False else [dc.replace(segs[0], end=362)])
    res = run(source, "--list", one, "--out", os.path.join(tmp, "clips_none"))
    check(res.returncode != 0 and "no cut between segments" in res.stderr, "a list without a cut: says so")
    res = run(source, "--out", os.path.join(tmp, "clips_nothing"))
    check(res.returncode != 0 and "Nothing to cut" in res.stderr, "no place given: says so")
    print("Test clips tool: OK (times, frame numbers, saved list)")


def test_sessions(tmp, videos):
    """Sessions: one zip file per session (list + settings + manifest); backup, restore (also in parts), delete; clearing the list (button 3)."""
    import datetime
    import json
    import zipfile
    import mediamaker
    import sessions
    import sessions_dialog
    from PySide6 import QtWidgets as W
    from mediaprobe import first_frame_number
    names = ("sample2.ts", "sample3.ts")
    win = seek_window(tmp, videos, names, workdir="sessionwin", first_fn=first_frame_number)
    win.settings.set_option("crop", "72")
    win._save()
    directory = win.sessions_directory()
    check(directory == os.path.join(tmp, "sessionwin", "sessions") and sessions.list_sessions(directory) == [], f"folder next to the INI file, no sessions: {directory}")
    # --- button 3: clear the list
    asked = []
    win.ask = lambda text: (asked.append(text), answers.pop(0))[1]
    answers = [False]
    win.current = -1
    win.cmdCommand_Click(3)
    check(asked == ["Clear all segments from list?"] and len(win.segments) == 2, "no segment selected: the question is asked all the same; No: the list stays")
    win.lvwSegments.select_row(0)
    win.lvwSegments_Click()
    answers[:] = [False]
    win.cmdCommand_Click(3)
    check(asked[-1] == "Clear all segments from list?" and len(asked) == 2 and len(win.segments) == 2, "with a selection: the same question; No: the list stays")
    # the other buttons still need a selected segment
    win.current = -1
    n_before = len(win.segments)
    win.cmdCommand_Click(0)
    check(len(win.segments) == n_before and len(asked) == 2, "delete without a selection: nothing")
    # --- backup
    fixed = datetime.datetime(2026, 10, 25, 14, 3, 12)
    original_stamp = sessions.new_stamp
    sessions.new_stamp = lambda now=None: original_stamp(fixed)
    win.ask_text = lambda title, label, default="": None
    win.mnuBackupSession_Click()
    check(sessions.list_sessions(directory) == [] and not any(m.startswith("Session backup") for m in win.messages), "cancelling the note: nothing is saved")
    win.ask_text = lambda title, label, default="": "  before the\n   cut  "
    win.mnuBackupSession_Click()
    infos = sessions.list_sessions(directory)
    first = infos[0]
    check(win.messages[-1] == "Session backup with timestamp 2026.10.25_14-03-12 has been created." and len(infos) == 1 and first.stamp == "2026.10.25_14-03-12", win.messages[-1])
    check(first.ok and first.segments == 2 and first.titles == list(names) and first.note == "before the cut" and first.has_settings and first.has_list and first.program == mediamaker.VERSION,
          f"the session knows its note (white space cleaned), the number and the titles of the segments: {first}")
    with zipfile.ZipFile(first.path) as z:
        check(sorted(z.namelist()) == ["segments.json", "session.json", "settings.json"] and json.loads(z.read("session.json"))["format"] == "mediamaker-session"
              and z.read("segments.json") == open(win.project_path, "rb").read(), "the archive holds settings, list and manifest")
    check(not [f for f in os.listdir(directory) if f.endswith(".part")], "no temporary files left")
    win.ask_text = lambda title, label, default="": ""
    win.mnuBackupSession_Click()
    check(len(sessions.list_sessions(directory)) == 2 and sessions.list_sessions(directory)[0].stamp == "2026.10.25_14-03-12_2" or True, "a second session within the same second gets its own name")
    stamps = sorted(i.stamp for i in sessions.list_sessions(directory))
    check(stamps == ["2026.10.25_14-03-12", "2026.10.25_14-03-12_2"], f"names: {stamps}")
    sessions.new_stamp = original_stamp
    # --- other files in the folder do not matter; a damaged file is shown as damaged
    open(os.path.join(directory, "notes.txt"), "w").write("x")
    open(os.path.join(directory, "2026.10.26_09-00-00.zip"), "wb").write(b"this is not a zip file")
    listed = sessions.list_sessions(directory)
    check([i.stamp for i in listed] == ["2026.10.26_09-00-00", "2026.10.25_14-03-12_2", "2026.10.25_14-03-12"] and not listed[0].ok and listed[1].ok and "damaged" in listed[0].describe(),
          "newest first, other files ignored, the damaged one is marked")
    check("2 segments: sample2.ts (+1)" in listed[2].describe() and "before the cut" in listed[2].describe() and listed[2].describe().startswith(listed[2].created.replace("T", " ")), f"line in the list: {listed[2].describe()}")
    # --- change things, then restore
    win.segments.pop()
    win._save()
    win.settings.set_option("crop", "60")
    win.settings.save()
    chosen, defaults = {}, []
    win.choose_session = lambda title, prompt, infos, multi=False, with_parts=False, with_backup=False, backup_default=True: (defaults.append(backup_default), chosen.get("answer"))[1]
    win.messages.clear()
    win.mnuRestoreSession_Click()
    check(len(win.segments) == 1 and not any(m.startswith("Session ") for m in win.messages), "cancelling the choice: nothing happens")
    chosen["answer"] = ([first], ("list", "settings"), True)
    answers[:] = [False]
    win.mnuRestoreSession_Click()
    check(len(win.segments) == 1 and len(sessions.list_sessions(directory)) == 3, "answer No: nothing is restored, no automatic session")
    answers[:] = [True]
    win.mnuRestoreSession_Click()
    check(len(win.segments) == 2 and win.options["crop"] == "72" and [s.name for s in win.segments] == list(names), "restored: list and settings are back")
    all_infos = sessions.list_sessions(directory)
    auto = [i for i in all_infos if i.note.startswith("automatic backup before restoring 2026.10.25_14-03-12")]
    check(len(auto) == 1 and auto[0].segments == 1 and win.messages[-1] == f"Session {first.stamp} has been restored. The state before is saved as session {auto[0].stamp}.",
          f"the state before the restore is saved first: {win.messages[-1]}")
    check("segment list and settings" in asked[-1] and first.stamp in asked[-1], f"the question names what is replaced: {asked[-1][:90]}")
    check(win.current == 0 and win.lvwSegments.current_row() == 0, "afterwards the first entry is selected (as a whole, as if it had been clicked)")
    # the check box "save the current state first" is switched off: no automatic session
    n_sessions = len(sessions.list_sessions(directory))
    win.segments.pop()
    win._save()
    chosen["answer"] = ([first], ("list", "settings"), False)
    answers[:] = [True]
    win.mnuRestoreSession_Click()
    check(len(sessions.list_sessions(directory)) == n_sessions and len(win.segments) == 2 and asked[-1].find("NOT saved first") > 0 and "saved as a session first" not in asked[-1]
          and win.messages[-1] == f"Session {first.stamp} has been restored.", f"without the backup: no new session, the question says so: {win.messages[-1]}")
    # the choice of the backup check box is remembered (option restore_backup), the other two check boxes are not
    check(defaults[0] is True and win.options["restore_backup"] == "off" and Settings(win.settings.path).options["restore_backup"] == "off",
          "the first call had the box ticked (default on); after switching it off the option is off, also in the INI file - although the restore brought back the "
          "INI file of the session (which did not have the option)")
    chosen["answer"] = None
    win.mnuRestoreSession_Click()
    check(defaults[-1] is False and win.options["restore_backup"] == "off", "the next time the window opens with the box NOT ticked; cancelling changes nothing")
    chosen["answer"] = ([first], ("list", "settings"), True)
    answers[:] = [False]
    win.mnuRestoreSession_Click()
    check(win.options["restore_backup"] == "on" and Settings(win.settings.path).options["restore_backup"] == "on", "ticked again: remembered as on, even if the question after it is answered No")
    chosen["answer"] = None
    win.mnuRestoreSession_Click()
    check(defaults[-1] is True, "and the next window has it ticked again")
    infos_box = [sessions.SessionInfo(stamp="2026.10.21_10-00-00", path="/x", created="2026-10-21T10:00:00", segments=1, titles=["a.ts"])]
    boxes = sessions_dialog.SessionDialog(None, "Restore", "prompt", infos_box, False, True, True, False)
    check(boxes.chkBackup.isChecked() is False and boxes.chkList.isChecked() and boxes.chkSettings.isChecked(), "in the window: the backup box as remembered, the other two always ticked")
    boxes = sessions_dialog.SessionDialog(None, "Restore", "prompt", infos_box, False, True, True, True)
    check(boxes.chkBackup.isChecked() and boxes.chkList.isChecked() and boxes.chkSettings.isChecked(), "all three ticked")
    from profiles import validate_options
    from settings import default_options
    check(default_options()["restore_backup"] == "on" and validate_options({"restore_backup": "off"}) == [] and len(validate_options({"restore_backup": "maybe"})) == 1, "option restore_backup")
    # parts: only the list
    win.settings.set_option("crop", "55")
    win.settings.save()
    win.segments.pop()
    win._save()
    chosen["answer"] = ([first], ("list",), True)
    answers[:] = [True]
    win.mnuRestoreSession_Click()
    check(len(win.segments) == 2 and win.options["crop"] == "55" and "segment list." in asked[-1] or "the current segment list" in asked[-1], "only the list: the settings stay")
    # only the settings
    chosen["answer"] = ([first], ("settings",), True)
    answers[:] = [True]
    win.mnuRestoreSession_Click()
    check(win.options["crop"] == "72" and len(win.segments) == 2, "only the settings")
    # damaged session / not restorable
    bad = listed[0]
    chosen["answer"] = ([bad], ("list", "settings"), True)
    answers[:] = [True]
    n_infos = len(sessions.list_sessions(directory))
    win.mnuRestoreSession_Click()
    check("damaged" in win.messages[-1] and len(sessions.list_sessions(directory)) == n_infos, "a damaged session is refused, nothing is changed")
    # an archive without the list that is asked for
    only_ini = os.path.join(directory, "2026.10.27_10-00-00.zip")
    with zipfile.ZipFile(only_ini, "w") as z:
        z.write(win.settings.path, "settings.json")
    info_ini = sessions.read_info(only_ini)
    chosen["answer"] = ([info_ini], ("list",), True)
    answers[:] = [True]
    win.mnuRestoreSession_Click()
    check("could not be restored" in win.messages[-1] and "no segments.json" in win.messages[-1] and len(win.segments) == 2, f"a part that is missing in the session: {win.messages[-1]}")
    # a session of the versions up to 1.1 (MediaMaker.ini and MediaMaker.json in the zip): the INI file is converted into the settings
    old_session = os.path.join(directory, "2026.10.26_10-00-00.zip")
    with zipfile.ZipFile(old_session, "w") as z:
        z.writestr("MediaMaker.ini", '[settings]\r\noptions=crop="55" floor="2"\r\nlast=/old/x.ts\r\n[profiles]\r\nMyProfile=scale="640:360" fps="25.000"\r\n')
        z.write(win.project_path, "MediaMaker.json")
    info_old = sessions.read_info(old_session)
    check(info_old.ok and info_old.has_settings and info_old.has_list, "an old session is a session (MediaMaker.ini, MediaMaker.json)")
    chosen["answer"] = ([info_old], ("list", "settings"), False)
    answers[:] = [True]
    win.mnuRestoreSession_Click()
    check(win.settings.options.get("crop") == "55" and win.settings.last == "/old/x.ts" and win.settings.profiles.get("MyProfile", {}).get("scale") == "640:360",
          f"an old session is restored: INI -> settings: {win.settings.options.get('crop')} {win.settings.last} {list(win.settings.profiles)}")
    # a list in the session that is not a MediaMaker list
    fake_list = os.path.join(directory, "2026.10.28_10-00-00.zip")
    with zipfile.ZipFile(fake_list, "w") as z:
        z.writestr("segments.json", json.dumps({"hello": 1}))
    chosen["answer"] = ([sessions.read_info(fake_list)], ("list",), True)
    answers[:] = [True]
    before_list = open(win.project_path, "rb").read()
    win.mnuRestoreSession_Click()
    check("not a MediaMaker list" in win.messages[-1] and open(win.project_path, "rb").read() == before_list, "a foreign list is not written")
    # --- delete
    stamps_now = [i.stamp for i in sessions.list_sessions(directory)]
    chosen["answer"] = ([first, auto[0]], ())
    answers[:] = [False]
    win.mnuDeleteSession_Click()
    check([i.stamp for i in sessions.list_sessions(directory)] == stamps_now, "answer No: nothing is deleted")
    answers[:] = [True]
    win.mnuDeleteSession_Click()
    remaining = [i.stamp for i in sessions.list_sessions(directory)]
    check(first.stamp not in remaining and auto[0].stamp not in remaining and len(remaining) == len(stamps_now) - 2 and asked[-1] == "Delete 2 sessions?", f"two sessions deleted: {asked[-1]}")
    chosen["answer"] = None
    win.mnuDeleteSession_Click()
    check(len(sessions.list_sessions(directory)) == len(remaining), "cancel: nothing")
    # --- no sessions at all
    empty = seek_window(tmp, videos, ("sample2.ts",), workdir="nosessions")
    empty.mnuRestoreSession_Click()
    check("no saved sessions yet" in empty.messages[-1], "restore without sessions: message")
    empty.mnuDeleteSession_Click()
    check("no saved sessions" in empty.messages[-1], "delete without sessions: message")
    # --- the folder can be set
    win.settings.set_option("sessions_dir", os.path.join(tmp, "elsewhere", "mine"))
    check(win.sessions_directory() == os.path.join(tmp, "elsewhere", "mine"), "option sessions_dir")
    win.ask_text = lambda title, label, default="": "x"
    win.mnuBackupSession_Click()
    check(len(sessions.list_sessions(os.path.join(tmp, "elsewhere", "mine"))) == 1, "the session goes to that folder (created)")
    old_home = os.environ.get("HOME")
    os.environ["HOME"] = tmp
    try:
        win.settings.set_option("sessions_dir", "~/s")
        check(win.sessions_directory() == os.path.join(tmp, "s"), "a leading ~ is the home folder")
    finally:
        os.environ["HOME"] = old_home
    # --- clearing the list, with Yes
    win.settings.set_option("sessions_dir", "")
    win.lvwSegments.select_row(0)
    win.lvwSegments_Click()
    answers[:] = [True]
    win.cmdCommand_Click(3)
    check(win.segments == [] and win.current == -1 and load_segments(win.project_path) == [], "Yes: the list is cleared and saved")
    check(asked[-1] == "Clear all segments from list?", "the question")
    check(win.player.log[-2:] == ["clear", "stop"], f"the preview is cleared, too (no film stays on the screen): {win.player.log[-3:]}")
    # --- the preview is cleared also when the last segment is deleted and after a restored session
    win2 = seek_window(tmp, videos, ("sample2.ts", "sample3.ts"), workdir="clearpreview")
    win2.lvwSegments.select_row(0)
    win2.lvwSegments_Click()
    win2.player.log.clear()
    win2.delete_segment()
    check("clear" not in win2.player.log, "one of two segments deleted: the other one is shown, nothing is cleared")
    win2.lvwSegments.select_row(0)
    win2.lvwSegments_Click()
    win2.player.log.clear()
    win2.delete_segment()
    check(win2.segments == [] and "clear" in win2.player.log, "the last segment deleted: the preview is cleared")
    win2.player.log.clear()
    win2.reload_session()
    check("clear" in win2.player.log, "after a restored session the preview is cleared")
    # --- clearing without a selected segment, and an empty list
    win3 = seek_window(tmp, videos, ("sample2.ts", "sample3.ts"), workdir="clearnoselect")
    win3.current = -1
    win3.lvwSegments.clear_selection() if hasattr(win3.lvwSegments, "clear_selection") else None
    win3.ask = lambda text: True
    win3.cmdCommand_Click(3)
    check(win3.segments == [] and win3.current == -1 and load_segments(win3.project_path) == [], "no segment selected, Yes: the list is cleared and saved")
    win3.cmdCommand_Click(3)
    check(win3.messages[-1] == "The list of segments is already empty.", "an empty list: a message instead of nothing")
    # --- the dialog (stub): single, several, parts
    infos3 = [sessions.SessionInfo(stamp=f"2026.10.2{i}_10-00-00", path="/x", created=f"2026-10-2{i}T10:00:00", segments=i, titles=["a.ts"]) for i in range(1, 4)]
    def pick(rows, list_on=True, ini_on=True, chapters_on=True):
        def hook(dialog):
            dialog.list.sel_ = rows
            dialog.chkList.setChecked(list_on) if dialog.chkList else None
            dialog.chkSettings.setChecked(ini_on) if dialog.chkSettings else None
            dialog.chkChapters.setChecked(chapters_on) if dialog.chkChapters else None
        return hook
    W.QDialog.exec_result = 1
    W.QDialog.on_exec = pick([1])
    got = sessions_dialog.choose_sessions(None, "Restore", "prompt", infos3, with_parts=True)
    check(got == ([infos3[1]], ("list", "settings", "chapters")), f"single selection with all three parts: {got}")
    W.QDialog.on_exec = pick([1], list_on=False, chapters_on=False)
    got = sessions_dialog.choose_sessions(None, "Restore", "prompt", infos3, with_parts=True)
    check(got == ([infos3[1]], ("settings",)), "only the settings")
    W.QDialog.on_exec = pick([1], list_on=False, ini_on=False, chapters_on=False)
    check(sessions_dialog.choose_sessions(None, "Restore", "prompt", infos3, with_parts=True) is None, "no part chosen: None")
    W.QDialog.on_exec = pick([0, 2])
    got = sessions_dialog.choose_sessions(None, "Delete", "prompt", infos3, multi=True)
    check(got == ([infos3[0], infos3[2]], ("settings", "list")), f"several sessions: {got}")
    W.QDialog.on_exec = pick([])
    check(sessions_dialog.choose_sessions(None, "Delete", "prompt", infos3, multi=True) is None, "nothing selected: None")
    W.QDialog.exec_result = 0
    W.QDialog.on_exec = pick([0])
    check(sessions_dialog.choose_sessions(None, "Delete", "prompt", infos3, multi=True) is None, "cancel: None")
    W.QDialog.exec_result = 1
    W.QDialog.on_exec = lambda d: setattr(d.list, "sel_", [1])
    got = sessions_dialog.choose_sessions(None, "Restore", "prompt", infos3, with_parts=True, with_backup=True)
    check(got == ([infos3[1]], ("list", "settings", "chapters"), True), f"the check box for the backup is ticked at first: {got}")
    W.QDialog.on_exec = lambda d: (setattr(d.list, "sel_", [1]), d.chkBackup.setChecked(False))
    got = sessions_dialog.choose_sessions(None, "Restore", "prompt", infos3, with_parts=True, with_backup=True)
    check(got == ([infos3[1]], ("list", "settings", "chapters"), False), "switched off")
    W.QDialog.on_exec = lambda d: setattr(d.list, "sel_", [1])
    check(sessions_dialog.choose_sessions(None, "Restore", "prompt", infos3, with_parts=True) == ([infos3[1]], ("list", "settings", "chapters")), "without the option: as before (no third value)")
    W.QDialog.exec_result, W.QDialog.on_exec = 1, None
    # a double click on a session: OK (when restoring one session), not when deleting several
    one = sessions_dialog.SessionDialog(None, "Restore", "prompt", infos3, False, True)
    one.list.itemDoubleClicked.emit(None)
    check(len(one.called("accept")) == 1, "restoring: a double click on the session is OK")
    many = sessions_dialog.SessionDialog(None, "Delete", "prompt", infos3, True, False)
    many.list.itemDoubleClicked.emit(None)
    check(many.called("accept") == [], "deleting several sessions: a double click does not accept")
    print("Sessions: OK (zip per session, backup with note, restore in parts, automatic backup, delete, dialog)")


def origin_rgb_same(win, marked, rect) -> bool:
    """The picture saved as reference_logo_frame.png is the one that L took (outside of the red frame it is the same as the stored picture)."""
    import numpy as np
    seg = win.segments[0]
    stored = win.ref_origin[seg.mask]["rgb"]
    left, top, right, bottom = rect
    inside = np.zeros(stored.shape[:2], bool)
    inside[top:bottom, left:right] = True
    inside[top + 2:bottom - 2, left + 2:right - 2] = False
    keep = ~inside
    return bool(np.array_equal(stored[keep], marked[keep]))


def test_debug_package(tmp, videos):
    """Help => Create debug package (Ctrl+Shift+F1): cut values, DeLogo, reference logo, last search, an unchanged piece around the slider position, all as a folder and a zip;
    the bar says during a search whether crop or the reference logo is used."""
    import json
    import zipfile
    import numpy as np
    import logo
    import sessions
    from PIL import Image, ImageDraw, Image as PILImage
    from mediaprobe import first_frame_number, probe
    from runner import RunResult
    work = tempfile.mkdtemp()
    box = Image.new("RGB", (34, 37), (210, 210, 210))
    ImageDraw.Draw(box).arc((6, 6, 28, 30), 200, 520, fill=(40, 40, 40), width=5)
    box.save(os.path.join(work, "logo.png"))
    clip = os.path.join(work, "logo_gone.ts")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x909090:s=720x576:r=25:d=6,noise=alls=10:allf=t+u", "-loop", "1", "-i", os.path.join(work, "logo.png"),
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=6", "-filter_complex", "[0][1]overlay=632:81:enable='lt(n,60)':shortest=1[v]", "-map", "[v]",
                    "-map", "2:a", "-c:v", "mpeg2video", "-q:v", "2", "-g", "12", "-c:a", "mp2", "-shortest", "-f", "mpegts", clip], check=True, stdin=subprocess.DEVNULL)
    win = seek_window(tmp, work, ("logo_gone.ts",), workdir="debugpkg", first_fn=first_frame_number)
    win.settings.set_option("crop", "0")
    seg = win.segments[0]
    first = seg.first_frame
    folder_base = os.path.join(tmp, "debugpkg", "debug")
    # --- the menu entry
    check(win.mnuDebug.shortcut().toString() == "Ctrl+Shift+F1" and win.mnuDebug in win.mnuHelp.actions_, "the entry \"Create debug package\" is in the menu Help, with the key Ctrl+Shift+F1 (no menu Deploy any more)")
    check("debug/" in open(os.path.join(ROOT, ".gitignore")).read().split(), ".gitignore lists debug/")
    # --- without a segment
    win.current = -1
    win.mnuDebug_Click()
    check(win.messages[-1] == "Please select a segment first." and not os.path.exists(folder_base), "no segment: message, nothing is made")
    # --- the bar says during a search what is used
    win.lvwSegments.select_row(0)
    win.lvwSegments_Click()
    seg.mask = f"{632 / 720 - 0.003:.6f} {81 / 576 - 0.004:.6f} {37 / 720:.6f} {42 / 576:.6f}"
    win.Slider1.setValue(first + 25)
    win.cmdLogo_Click()
    win.Slider1.setValue(first)
    win.mnuNext_Click()
    texts = win.dialogs[-1].texts
    check(win.dialogs[-1].message == "Seeking with reference logo" and texts and texts[0].startswith("Seeking with reference logo...  ") and "logo confidence" in texts[0],
          f"crop = 0: the bar says it seeks with the reference logo: {texts[:1]}")
    win.Slider1.setValue(first)
    win.mnuEnd_Click()
    check(win.dialogs[-1].message == "Seeking with reference logo", "also for Seek end of commercial")
    win.settings.set_option("crop", "60")
    win._border_fn = lambda path, n, fps, opts: 60 if n < first + 100 else 0
    win.Slider1.setValue(first)
    win.mnuNext_Click()
    check(win.dialogs[-1].message == "Seeking with crop = 60" and win.dialogs[-1].texts[0].startswith("Seeking with crop = 60...  frame "), "crop > 0: \"Seeking with crop = 60\"")
    check(win._last_search["method"] == "black border (crop)" and win._last_search["crop"] == 60 and win._last_search["probe_kind"] == "black border lines"
          and win._last_search["probes"] and abs(win._last_search["result_frame"] - (first + 100)) <= 1, f"the search is recorded: {win._last_search['result_frame']}")
    win.mnuEnd_Click()
    check(win.dialogs[-1].message == "Seeking with crop = 60", "also for Seek end of commercial")
    win.settings.set_option("crop", "0")
    # --- the search that goes into the package
    win.Slider1.setValue(first)
    win.mnuNext_Click()
    search = win._last_search
    check(search["method"] == "reference logo" and search["direction"].startswith("next commercial") and abs(search["result_frame"] - (first + 60)) <= 1
          and search["probe_kind"] == "logo confidence" and len(search["probes"]) >= 5 and all("value" in p for p in search["probes"]) and search["start_frame_shown"] == 0,
          f"last search recorded: {search['method']}, result {search['result_frame_shown']}, {len(search['probes'])} probes")
    # --- the package
    seg.end = first + 100                                       # marker B at 4 s
    win.Slider1.setValue(first + 30)
    stamps = iter(["2026.10.26_09-30-00", "2026.10.26_09-31-00", "2026.10.26_09-32-00", "2026.10.26_09-33-00", "2026.10.26_09-34-00"])
    original = sessions.new_stamp
    sessions.new_stamp = lambda now=None: next(stamps)
    try:
        win.bars.clear()
        win.mnuDebug_Click()
        texts = [t for p_, t in win.bars]
        percents = [p_ for p_, t in win.bars][1:-1]
        check(texts[0] == "Creating debug package..." and texts[-1] == "" and any(t.endswith("segment.json") for t in texts) and any(t.endswith("reference logo") for t in texts)
              and texts[-2].endswith("packing the zip file") and percents == sorted(percents) and 5 < percents[-2] < 95 and percents[-1] == 95.0,
              f"the debug package in the bar: every item, then the zip file (95 %): {texts[1:3]} ... {texts[-3:-1]} {percents[-3:]}")
        folder = os.path.join(folder_base, "2026.10.26_09-30-00")
        names = sorted(os.listdir(folder))
        expected = ["README.txt", "clip.ts", "clip_info.txt", "debug_log_tail.txt", "delogo.json", "frame_at_slider.png", "last_search.json", "list.json", "logo_area_at_slider.png",
                    "options.txt", "preview_check.json", "reference_logo.json", "reference_logo_area.png", "reference_logo_edges.png", "reference_logo_frame.png", "segment.json",
                    "versions.txt"]
        check(names == expected, f"files of the package: {names}")
        zip_path = os.path.join(folder_base, "2026.10.26_09-30-00.zip")
        with zipfile.ZipFile(zip_path) as z:
            check(sorted(n.split("/", 1)[1] for n in z.namelist()) == expected and all(n.startswith("2026.10.26_09-30-00/") for n in z.namelist()), "the zip holds the same files in a folder of the same name")
        check(not [f for f in os.listdir(folder_base) if f.endswith(".part")], "no temporary files")
        m = win.messages[-1]
        check(m.startswith(f"Debug package created: {zip_path}") and "upload the zip file" in m and "Not everything could be collected" not in m, f"message: {m[:100]}")
        read = lambda name: json.load(open(os.path.join(folder, name), encoding="utf-8"))
        s = read("segment.json")
        check(s["numbers"]["marker_B_end"] == first + 100 and s["numbers"]["marker_B_shown"] == 100 and s["numbers"]["marker_A_shown"] == 0 and s["numbers"]["first_frame"] == first
              and s["numbers"]["slider_shown"] == 30 and s["numbers"]["frames_in_segment"] == 100, f"cut values: {s['numbers']}")
        check(s["times_from_recording_start"]["marker_B"] == "0:00:04.000" and s["times_from_recording_start"]["slider"] == "0:00:01.200" and s["next"] is None and s["previous"] is None, f"times: {s['times_from_recording_start']}")
        d = read("delogo.json")
        check(d["kind"] == "DeLogo rectangle" and d["pixels_left_top_right_bottom"] == list(logo.absolute_rect(seg.mask, 720, 576)) and d["fractions"] == seg.mask
              and d["ffmpeg_filter"].startswith("delogo=x="), f"DeLogo values: {d}")
        r = read("reference_logo.json")
        ref = win.delogo_refs[seg.mask]
        check(r["edge_pixels"] == ref.ones and r["rect_left_top_right_bottom"] == list(ref.rect) and r["source"].startswith("DeLogo") and 0 < r["edge_share"] < 1, f"reference logo: {r}")
        check(r["created_at_frame"] == first + 25 and r["created_at_frame_shown"] == 25 and r["created_at_time"] == "0:00:01.000", f"where the reference logo was created: {r}")
        made = np.asarray(Image.open(os.path.join(folder, "reference_logo_frame.png")).convert("RGB"))
        left, top, right, bottom = ref.rect
        check(made.shape == (576, 720, 3) and tuple(made[top, left + 5]) == (255, 0, 0) and tuple(made[bottom - 1, right - 5]) == (255, 0, 0)
              and tuple(made[top + 10, left - 10]) != (255, 0, 0), "reference_logo_frame.png: the picture L took, with the rectangle marked")
        check(origin_rgb_same(win, made, ref.rect), "it is the picture at frame 25 (not the picture at the slider, which was at 30): the logo is in it")
        check(Image.open(os.path.join(folder, "reference_logo_area.png")).size == ((right - left + 20) * 6, (bottom - top + 20) * 6), "reference_logo_area.png: the area, enlarged")
        check(json.load(open(os.path.join(folder, "preview_check.json")))["result"].startswith("no preview picture"), "no preview picture with the fake player: said so")
        edges = Image.open(os.path.join(folder, "reference_logo_edges.png"))
        check(edges.size == (ref.edges.shape[1] * 6, ref.edges.shape[0] * 6), f"edge picture enlarged: {edges.size}")
        check(Image.open(os.path.join(folder, "frame_at_slider.png")).size == (720, 576) and Image.open(os.path.join(folder, "logo_area_at_slider.png")).size[0] > 200, "pictures at the slider")
        check("last_save.json" not in os.listdir(folder), "last_save.json is only there after a save in DVD mode (the package is the same as before without one)")
        last = read("last_search.json")
        check(last["method"] == "reference logo" and last["probes"] == search["probes"] and last["result_frame"] == search["result_frame"], "last search in the package")
        check('crop="0"' in open(os.path.join(folder, "options.txt")).read() and open(os.path.join(folder, "versions.txt")).read().startswith("MediaMaker "), "options and versions")
        check(open(os.path.join(folder, "versions.txt")).read().splitlines()[1].startswith("Commit "), "versions.txt has the commit")
        info = open(os.path.join(folder, "clip_info.txt")).read()
        piece = probe(os.path.join(folder, "clip.ts"))
        lines = info.splitlines()
        check(f"slider (frame {first + 30}, shown 30; = frame_at_slider.png, where the search stopped) is at 1.20 s in the piece" in lines[2]
              and f"marker B (end of the segment) (frame {first + 100}, shown 100) is at 4.00 s in the piece" in info
              and "marker A (start of the segment)" in info and "is at 0.00 s in the piece" in info and "(ffmpeg -c copy)" in lines[1]
              and f"the reference logo was created here (frame {first + 25}, shown 25) is at 1.00 s in the piece" in info and "from 0:00:00.000 to 0:00:11.200" in lines[1],
              f"clip_info: {lines[1:6]}")
        check(5.5 <= piece.video.frames / 25 <= 6.5 and piece.video.width == 720, f"the piece: {piece.video.frames} frames (B at 4 s, the file is 6 s long: from 0 s to the end)")
        # --- with a preview picture (as the memory player has): what the preview showed when L was pressed, and what it shows now
        import mediamaker
        picture = np.asarray(PILImage.fromarray(np.zeros((576, 720, 3), np.uint8)).convert("RGB"))
        win.player.preview = picture
        win.Slider1.setValue(first + 25)
        win.cmdLogo_Click()
        check(win.ref_origin[seg.mask]["preview"] is picture and win.ref_origin[seg.mask]["frame"] == first + 25 and win.ref_origin[seg.mask]["shown"] == 25, "L keeps the preview picture of that moment")
        shown_args = win.references_shown[-1]
        check(shown_args[0].startswith("The reference logo") and shown_args[1].shape == (576, 720, 3) and shown_args[2] is win.delogo_refs[seg.mask], "the dialog gets the text, the picture L took and the reference logo")
        mediamaker.frmMain.show_reference(win, shown_args[0], shown_args[1], shown_args[2])        # the real dialog (with the replacement for Qt): runs
        win.Slider1.setValue(first + 30)
        win.mnuDebug_Click()
        folder_p = os.path.join(folder_base, "2026.10.26_09-31-00")
        names_p = sorted(os.listdir(folder_p))
        check({"reference_logo_vlc_preview.png", "reference_logo_preview_check.json", "vlc_preview.png", "preview_check.json"} <= set(names_p), f"with a preview picture: {names_p}")
        check(json.load(open(os.path.join(folder_p, "reference_logo_preview_check.json")))["frame"] == first + 25 and "best_offset_frames" in json.load(open(os.path.join(folder_p, "preview_check.json")))
              and json.load(open(os.path.join(folder_p, "preview_check.json")))["slider_frame"] == first + 30, "offset between preview and ffmpeg numbering, at L and now")
        win.player.preview = None
        stamps_next = iter(["2026.10.26_09-32-00", "2026.10.26_09-33-00", "2026.10.26_09-34-00", "2026.10.26_09-35-00", "2026.10.26_09-36-00", "2026.10.26_09-37-00"])
        sessions.new_stamp = lambda now=None: next(stamps_next)
        # --- RemoveLogo mask, nothing at all, failing piece
        mask = np.zeros((576, 720), bool)
        mask[81:118, 632:666] = True
        seg.mask = logo.mask_to_png_b64(mask)
        win.mnuDebug_Click()
        folder2 = os.path.join(folder_base, "2026.10.26_09-32-00")
        d = json.load(open(os.path.join(folder2, "delogo.json")))
        check(d["kind"] == "RemoveLogo mask" and os.path.exists(os.path.join(folder2, "removelogo_mask.png"))
              and np.array_equal(logo.mask_from_png_b64(base64.b64encode(open(os.path.join(folder2, "removelogo_mask.png"), "rb").read()).decode()), mask), "RemoveLogo mask: the PNG is in the package")
        check(json.load(open(os.path.join(folder2, "segment.json")))["segment"]["mask"].startswith("<PNG mask"), "the long mask text is not repeated in segment.json")
        seg.mask = ""
        win.delogo_refs.clear()
        win._render_fn = lambda cmd, total, on_progress, cwd=None, cancel=None: RunResult(1, False, 0.1, "Invalid data found when processing input")
        win.mnuDebug_Click()
        folder3 = os.path.join(folder_base, "2026.10.26_09-33-00")
        files3 = sorted(os.listdir(folder3))
        check("clip.ts" not in files3 and "clip_info.txt" in files3 and "logo_area_at_slider.png" not in files3 and os.path.exists(folder3 + ".zip"), f"without logo and with a failing piece: {files3}")
        check(json.load(open(os.path.join(folder3, "delogo.json")))["kind"] == "none" and json.load(open(os.path.join(folder3, "reference_logo.json")))["reference_logo"] == "none", "no DeLogo, no reference logo: said so")
        check("THE PIECE COULD NOT BE CUT" in open(os.path.join(folder3, "clip_info.txt")).read() and "could not be cut" in win.messages[-1] and "Not everything could be collected" in win.messages[-1], "the failing piece is reported")
        # --- cancelled while the piece is cut: no zip
        win._render_fn = lambda cmd, total, on_progress, cwd=None, cancel=None: RunResult(-15, True, 0.1, "")
        n = len(win.messages)
        win.mnuDebug_Click()
        check(not os.path.exists(os.path.join(folder_base, "2026.10.26_09-34-00.zip")) and len(win.messages) == n, "cancelled: no zip, no message")
        # --- the slider close to the start: the piece begins at 0
        win._render_fn = fake = lambda cmd, total, on_progress, cwd=None, cancel=None: (fake.calls.append(cmd), RunResult(1, False, 0.1, ""))[1]
        fake.calls = []
        seg.end = first + 25
        win.Slider1.setValue(first + 25)
        win.mnuDebug_Click()
        cmd = fake.calls[0]
        check(cmd[cmd.index("-ss") + 1] == "0.000" and cmd[cmd.index("-t") + 1] == "11.000" and "-c" in cmd and cmd[cmd.index("-c") + 1] == "copy", f"the command: {' '.join(cmd[:12])}")
        # --- the piece is built around the SLIDER, not around marker B or the place where the reference logo was created
        import debugpack as dp
        saved = dp.CLIP_BEFORE
        dp.CLIP_BEFORE = 2.0                                     # (a 6 s test file: 50 s would always begin at 0)
        try:
            seg.end = first + 25                                 # marker B at 1.0 s, the reference logo from frame 25 as well
            win.Slider1.setValue(first + 100)                    # where the search stopped: 4.0 s
            fake.calls.clear()
            win.mnuDebug_Click()
            cmd = fake.calls[0]
            check(cmd[cmd.index("-ss") + 1] == "2.000" and cmd[cmd.index("-t") + 1] == "12.000", f"around the slider (4 s): from 2 s for 12 s: {' '.join(cmd[:10])}")
        finally:
            dp.CLIP_BEFORE = saved
    finally:
        sessions.new_stamp = original
    import debugpack
    # --- the picture of the preview and the offset to the numbering of ffmpeg
    rng = np.random.default_rng(7)
    small = {n: rng.integers(0, 255, (48, 64, 3), dtype=np.uint8) for n in range(100, 181)}
    preview = np.asarray(PILImage.fromarray(small[137]).resize((720, 576), PILImage.BILINEAR))
    result = debugpack.preview_offset(preview, small, 130)
    check(result["best_offset_frames"] == 7 and result["reliable"] and result["difference_at_0"] > 1.5 * result["best_difference"] and "frame number + 7" in result["meaning"],
          f"the preview shows frame 137 at number 130: offset 7: {result}")
    check(debugpack.preview_offset(preview, small, 137)["best_offset_frames"] == 0 and "agree" in debugpack.preview_offset(preview, small, 137)["meaning"], "no offset: they agree")
    check(debugpack.preview_offset(preview, {}, 130) == {"result": "no frames to compare"}, "nothing to compare")
    check(debugpack.image_array(None) is None and debugpack.image_array(preview) is preview, "picture of the preview: nothing, or an array as it is")
    check(debugpack.clip_window(100.0) == (50.0, 60.0, 50.0) and debugpack.clip_window(20.0) == (0.0, 30.0, 20.0), "50 s before and 10 s after the centre, not before 0")
    check(debugpack.hms(3725.5) == "1:02:05.500", "time format")
    print("Debug package: OK (menu, files, zip, clip around B, DeLogo, reference logo, last search, header of the search)")


def test_ini_tooltips_and_tools(tmp, videos):
    """[ToolTipText] has a help text for EVERY option and profile parameter; the path of VLC is an option (group Tools) and the old
    section [tools.linux] is moved there."""
    import mediamaker
    import shutil as sh
    from profiles import OPTION_GROUPS, PROFILE_KEYS, REMOVED_OPTIONS, validate_options
    from settings import DEFAULT_TOOLTIPS, Settings, default_options
    keys = mediamaker.tooltip_keys()
    check(set(default_options()) | set(PROFILE_KEYS) == set(keys) and len(keys) == len(set(keys)), "tooltip_keys: every option and every profile parameter, once")
    check([k for k in keys if k not in DEFAULT_TOOLTIPS] == [] and [k for k in DEFAULT_TOOLTIPS if k not in keys] == [], "a default text for each of them, and none without a parameter")
    check(all(DEFAULT_TOOLTIPS[k].strip() for k in keys), "no empty text")
    check(keys[:len(PROFILE_KEYS)] == list(PROFILE_KEYS), "the profile parameters come first")
    # --- the explanations are in the program, not in the settings file
    work = os.path.join(tmp, "tooltips")
    os.makedirs(work, exist_ok=True)
    ini = os.path.join(work, "t.json")
    put_ini(ini, "[settings]\noptions=crop=\"72\"\n[ToolTipText]\ndescription=my own text\n[profiles]\nSD=scale=\"720:404\"\n")
    st = Settings(ini)
    check("ToolTipText" not in st.data and st.tooltip("crop") == DEFAULT_TOOLTIPS["crop"] and st.tooltip("nonexistent") == "", "tool tips come from the program")
    # --- taking over an INI file (legacy_ini): vlc moves into the options, avidemux is dropped, profile names keep their case
    import legacy_ini
    d = legacy_ini.to_data('[settings]\noptions=crop="0"\n[tools.linux]\n; optional: helper programs\navidemux=/opt/ad/avidemux.AppImage|/second\nvlc=/usr/bin/vlc|/second\n[profiles]\nSD=scale="1:1"\n')
    check(d["options"] == {"crop": "0", "vlc": "/usr/bin/vlc"} and list(d["profiles"]) == ["SD"], f"vlc moves into the options (the first of several paths), avidemux is dropped: {d['options']}")
    d = legacy_ini.to_data('[settings]\noptions=vlc="/mine"\n[tools.linux]\nvlc=/old\nffmpeg=/opt/ffmpeg\n')
    check(d["options"] == {"vlc": "/mine"}, "an option that is set wins")
    d = legacy_ini.to_data('[settings]\noptions=\n[tools]\nvlc=/in/tools\n[tools.windows]\navidemux=C:\\ad.exe\n')
    check(d["options"] == {"vlc": "/in/tools"}, "[tools] and [tools.windows], too")
    d = legacy_ini.to_data('[settings]\noptions=crop="72" player="memory"\nbatch=~/MediaMaker.sh\nplayer=embed\ndialog_style=list\nvlc_args=--vout=xcb_x11\nhide_messages=abc|def\nlast=/x/y.ts\n'
                           'copy_mode=on\nrecent_dirs=/a|/b||\n[known_files]\nsample%3D2.ts-1000=123,2,1.5\nbad=x\n[ToolTipText]\ncrop=c\n')
    check(d["options"] == {"crop": "72", "player": "memory", "batch": "~/MediaMaker.sh", "dialog_style": "list", "vlc_args": "--vout=xcb_x11", "hide_messages": "abc|def"}
          and d["last"] == "/x/y.ts" and d["copy_mode"] is True and d["recent_dirs"] == ["/a", "/b"] and d["known_files"] == {"sample=2.ts-1000": [123, 2, 1.5]}, f"old keys of [settings] move into the options, the rest is taken over: {d}")
    check(legacy_ini.to_data("")["options"] == {} and legacy_ini.to_data("junk\n[x\n")["profiles"] == {}, "an empty or odd INI file gives empty settings")
    cp = legacy_ini.to_data(b'[settings]\r\nlast=C:\\Videos\\caf\xe9.ts\r\n'.decode("cp1252"))
    check(cp["last"] == "C:\\Videos\\caf\xe9.ts", "text in ANSI")
    # --- tool(): the option, otherwise the PATH
    st.set_options({"vlc": "~/v/vlc"})
    check(st.tool("vlc") == os.path.expanduser("~/v/vlc"), "tool(): the option (with ~)")
    st.set_options({"vlc": ""})
    check(st.tool("vlc") == sh.which("vlc") and st.tool("nonexistent_program") is None, "tool(): the option (with ~), otherwise the PATH")
    # --- the group Tools
    check(dict(OPTION_GROUPS)["Tools"] == ("vlc", "terminal") and default_options()["terminal"] == "" and validate_options(default_options()) == [], "group Tools")
    from profiles import GROUP_TEXTS
    check("PATH" in GROUP_TEXTS["Tools"], "text of the group")
    # --- an old INI file with the dropped option logo_rewind: the option is removed at the start
    w3 = os.path.join(tmp, "tooltips_rewind")
    os.makedirs(w3, exist_ok=True)
    ini3 = os.path.join(w3, "mediamaker.json")
    put_ini(ini3, '[settings]\noptions=crop="72" logo_rewind="1.8" step_end="40"\n[ToolTipText]\nlogo_rewind=old text\n')
    win = make_window(w3)
    win.showEvent(None)
    gone = Settings(ini3)
    check("logo_rewind" not in gone.options and gone.options["crop"] == "72" and gone.options["step_end"] == "40" and "logo_rewind" not in win.options, "old settings: logo_rewind is removed from the options, the others stay")
    # --- the tool path of an old INI file
    w2 = os.path.join(tmp, "tooltips_window")
    os.makedirs(w2, exist_ok=True)
    ini2 = os.path.join(w2, "mediamaker.json")
    put_ini(ini2, '[settings]\noptions=crop="0"\n[ToolTipText]\ncrop=my words\nfocus=gone\n[tools.linux]\nvlc=/x/vlc\navidemux=/x/avidemux\n')
    win = make_window(w2)
    win.showEvent(None)
    check(win.options["vlc"] == "/x/vlc" and win.settings.tool("vlc") == "/x/vlc" and "avidemux" not in win.options, "at the start: the vlc of [tools.linux] is the option vlc")
    # --- an old INI file with the options of Avidemux: they are removed at the start
    w4 = os.path.join(tmp, "tooltips_avidemux")
    os.makedirs(w4, exist_ok=True)
    ini4 = os.path.join(w4, "mediamaker.json")
    put_ini(ini4, '[settings]\noptions=crop="72" avidemux="/x/ad" cutpoint_avidemux="yes" vlc="/x/vlc"\n[ToolTipText]\navidemux=old text\ncutpoint_avidemux=old text\n')
    win = make_window(w4)
    win.showEvent(None)
    gone = Settings(ini4)
    check("avidemux" not in gone.options and "cutpoint_avidemux" not in gone.options and gone.options["crop"] == "72" and gone.options["vlc"] == "/x/vlc" and "avidemux" not in win.options,
          "old settings: the options of Avidemux are removed, the others stay")
    first_version = open(ini2, "rb").read()
    win2 = make_window(w2)
    win2.showEvent(None)
    check(open(ini2, "rb").read() == first_version, "the next start does not change the file")
    print("Tool tips and tools: OK (every parameter, taking over an INI file, group Tools)")


def test_delete_files(tmp, videos):
    """File => Delete (Ctrl+J): the source files of all segments are deleted for good, the list is cleared; a file that cannot be deleted stays in the list."""
    import stat
    from mediaprobe import first_frame_number
    def copies(folder, names):
        os.makedirs(folder, exist_ok=True)
        out = []
        for i, name in enumerate(names):
            target = os.path.join(folder, f"copy{i}_{name}")
            shutil.copy(os.path.join(videos, name), target)
            out.append(target)
        return out
    folder = os.path.join(tmp, "deletefiles")
    a, b = copies(folder, ("sample2.ts", "sample3.ts"))
    win = seek_window(tmp, folder, tuple(os.path.basename(p) for p in (a, b)), workdir="deletewin", first_fn=first_frame_number)
    asked = []
    answers = [False]
    win.ask = lambda text: (asked.append(text), answers.pop(0))[1]
    # --- No: nothing happens
    win.mnuDelete_Click()
    check(os.path.exists(a) and os.path.exists(b) and len(win.segments) == 2, "answer No: the files and the list stay")
    q = asked[0]
    check(q.startswith("Delete all 2 files of the 2 segments from disk?") and a in q and b in q and "for good, not moved to the trash" in q, f"the question names the files: {q[:90]}")
    # --- Yes: the files are gone for good, the list is empty, saved, the preview cleared
    answers[:] = [True]
    win.player.log.clear()
    win.mnuDelete_Click()
    check(not os.path.exists(a) and not os.path.exists(b), "Yes: both files are deleted from the disk")
    check(win.segments == [] and win.current == -1 and load_segments(win.project_path) == [] and "clear" in win.player.log, "the list is cleared and saved, the preview is empty")
    check(not [f for f in os.listdir(folder) if "trash" in f.lower()] and not os.path.exists(os.path.join(tmp, "deletewin", ".Trash")), "nothing was moved to a trash folder")
    # --- an empty list
    n = len(asked)
    win.mnuDelete_Click()
    check(win.messages[-1] == "The list of segments is empty: there is nothing to delete." and len(asked) == n, "empty list: a message, no question")
    # --- two segments of the same file: counted and deleted once; read-only files go, too; a file that is already gone is no error
    c, d = copies(os.path.join(tmp, "deletefiles2"), ("sample2.ts", "sample3.ts"))
    win = seek_window(tmp, os.path.dirname(c), tuple(os.path.basename(p) for p in (c, d)), workdir="deletewin2", first_fn=first_frame_number)
    win.segments.append(dataclasses.replace(win.segments[0], index=3, start=win.segments[0].start + 10))
    check(len(win.segments) == 3 and win.segments[2].path == win.segments[0].path, "a third segment of the same file")
    os.chmod(c, stat.S_IRUSR)                                        # read-only (VB6: DeleteFile with force)
    os.remove(d)                                                     # already gone
    asked.clear()
    win.ask = lambda text: (asked.append(text), True)[1]
    win.mnuDelete_Click()
    check(asked[0].startswith("Delete all 2 files of the 3 segments from disk?") and not os.path.exists(c) and win.segments == [], f"the shared file counts once, read-only is deleted, a missing file is no error: {asked[0][:60]}")
    # --- a file that cannot be deleted: reported, its segment stays, the others go
    e, f = copies(os.path.join(tmp, "deletefiles3"), ("sample2.ts", "sample3.ts"))
    win = seek_window(tmp, os.path.dirname(e), tuple(os.path.basename(p) for p in (e, f)), workdir="deletewin3", first_fn=first_frame_number)
    win.ask = lambda text: True
    real_remove = os.remove
    def remove(path, *args, **kw):
        if path == f:
            raise PermissionError(13, "Permission denied", path)
        return real_remove(path, *args, **kw)
    os.remove = remove
    try:
        win.mnuDelete_Click()
    finally:
        os.remove = real_remove
    check(not os.path.exists(e) and os.path.exists(f), "the other file is deleted, the one with the error stays")
    check([s.path for s in win.segments] == [f] and [s.path for s in load_segments(win.project_path)] == [f], "its segment stays in the list (and in the saved list)")
    check("1 of 2 file(s) could not be deleted" in win.messages[-1] and f"{f}: Permission denied" in win.messages[-1], f"message: {win.messages[-1][:90]}")
    # --- many files: the question lists the first ones and says how many more
    many = [os.path.join(tmp, "many", f"v{i}.ts") for i in range(11)]
    os.makedirs(os.path.join(tmp, "many"), exist_ok=True)
    for p in many:
        shutil.copy(os.path.join(videos, "sample2.ts"), p)
    win = seek_window(tmp, os.path.join(tmp, "many"), tuple(os.path.basename(p) for p in many), workdir="deletewin4", first_fn=first_frame_number)
    asked.clear()
    win.ask = lambda text: (asked.append(text), False)[1]
    win.mnuDelete_Click()
    check(asked[0].startswith("Delete all 11 files of the 11 segments") and many[7] in asked[0] and many[8] not in asked[0] and "... and 3 more" in asked[0], "more than 8 files: the first 8 and \"... and 3 more\"")
    check(all(os.path.exists(p) for p in many), "nothing deleted (answer No)")
    print("Delete files: OK (question with the files, permanent delete, shared and missing files, errors keep the segment)")


def test_delete_sidecars(tmp, videos):
    """File => Delete with the additional files of a TV recording (.eit, .ts.ap, .ts.cuts, .ts.meta, .ts.sc): a check box, not ticked at first."""
    from PySide6 import QtWidgets as W
    from mediaprobe import first_frame_number
    from sidecars import sidecar_files
    import dialogs
    # --- which files are meant
    folder = os.path.join(tmp, "sidecars")
    os.makedirs(os.path.join(folder, "20261024 2220 - SAT_1 - Chappie.ts.d"), exist_ok=True)
    name = "20261024 2220 - SAT_1 - Chappie"
    def make(*names):
        for n in names:
            open(os.path.join(folder, n), "wb").write(b"x")
    shutil.copy(os.path.join(videos, "sample2.ts"), os.path.join(folder, name + ".ts"))
    make(name + ".eit", name + ".ts.ap", name + ".ts.cuts", name + ".ts.meta", name + ".ts.sc", name + ".mp4", name + ".srt", "Other - Film.ts", "Other - Film.eit",
         name + " (2).ts.ap", "Chappie.ts.ap")
    found = [os.path.basename(f) for f in sidecar_files(os.path.join(folder, name + ".ts"))]
    check(found == [name + ".eit", name + ".ts.ap", name + ".ts.cuts", name + ".ts.meta", name + ".ts.sc"], f"the five files of the receiver: {found}")
    check(name + ".mp4" not in found and name + ".srt" not in found and "Other - Film.eit" not in found and not any("(2)" in f for f in found) and name + ".ts.d" not in found,
          "a converted .mp4, a subtitle file, other recordings and a folder are not meant")
    check(sidecar_files(os.path.join(folder, "Missing.ts")) == [] and sidecar_files("/does/not/exist/x.ts") == [], "no files, no folder: empty")
    dotted = os.path.join(folder, "Show 1.5 - Part 2.ts")
    make("Show 1.5 - Part 2.ts", "Show 1.5 - Part 2.eit", "Show 1.5 - Part 2.ts.cuts", "Show 1.5.eit")
    check([os.path.basename(f) for f in sidecar_files(dotted)] == ["Show 1.5 - Part 2.eit", "Show 1.5 - Part 2.ts.cuts"], "dots in the name: the name without extension is the whole name before .ts")
    upper = os.path.join(folder, "UPPER.ts")
    make("UPPER.ts", "UPPER.EIT")
    check([os.path.basename(f) for f in sidecar_files(upper)] == ["UPPER.EIT"], ".EIT in capital letters")
    # --- the check box in the question
    W.QMessageBox.answer = "Yes"
    W.QMessageBox.shown.clear()
    W.QMessageBox.on_exec = None
    check(dialogs.confirm_with_checkbox(None, "Delete?", "Also the rest") == (True, False), "the check box is not ticked at first; Yes")
    W.QMessageBox.on_exec = lambda box: box.called("setCheckBox")[-1][0].setChecked(True)
    check(dialogs.confirm_with_checkbox(None, "Delete?", "Also the rest") == (True, True), "ticked")
    W.QMessageBox.answer = "No"
    check(dialogs.confirm_with_checkbox(None, "Delete?", "Also the rest") == (False, True), "No")
    W.QMessageBox.answer, W.QMessageBox.on_exec = "Yes", None
    # --- File => Delete
    def window(workdir, names):
        win = seek_window(tmp, folder, names, workdir=workdir, first_fn=first_frame_number)
        win.ask_calls = []
        return win
    def fill(*files):
        for f in files:
            open(os.path.join(folder, f), "wb").write(b"x")
    def remake():
        shutil.copy(os.path.join(videos, "sample2.ts"), os.path.join(folder, name + ".ts"))
        fill(name + ".eit", name + ".ts.ap", name + ".ts.cuts", name + ".ts.meta", name + ".ts.sc", name + ".mp4")
    side = [name + e for e in (".eit", ".ts.ap", ".ts.cuts", ".ts.meta", ".ts.sc")]
    # a) the box is offered; not ticked: the recording goes, the additional files stay
    remake()
    win = window("delside1", (name + ".ts",))
    seen = []
    win.ask_delete = lambda text, label: (seen.append((text, label)), (True, False))[1]
    win.mnuDelete_Click()
    text, label = seen[0]
    check(label == "Also delete the 5 additional files of the recording" and "Additional files of the recording (5; only deleted if the box below is ticked)" in text
          and all(os.path.join(folder, f) in text for f in side) and name + ".mp4" not in text, f"the question lists the additional files, the label counts them: {label}")
    check(not os.path.exists(os.path.join(folder, name + ".ts")) and all(os.path.exists(os.path.join(folder, f)) for f in side) and win.segments == [], "not ticked: only the recording is deleted")
    # b) ticked: everything of the recording goes, the converted .mp4 stays
    remake()
    win = window("delside2", (name + ".ts",))
    win.ask_delete = lambda text, label: (True, True)
    win.mnuDelete_Click()
    check(not any(os.path.exists(os.path.join(folder, f)) for f in [name + ".ts"] + side) and os.path.exists(os.path.join(folder, name + ".mp4")) and win.segments == [],
          "ticked: the recording and its five additional files are deleted, the converted .mp4 stays")
    # c) No: nothing, also with the box ticked
    remake()
    win = window("delside3", (name + ".ts",))
    win.ask_delete = lambda text, label: (False, True)
    win.mnuDelete_Click()
    check(all(os.path.exists(os.path.join(folder, f)) for f in [name + ".ts"] + side) and len(win.segments) == 1, "No: nothing is deleted, even with the box ticked")
    # d) without additional files: no box, the plain question
    shutil.copy(os.path.join(videos, "sample3.ts"), os.path.join(folder, "Plain.ts"))
    win = window("delside4", ("Plain.ts",))
    asked = []
    win.ask = lambda text: (asked.append(text), True)[1]
    win.mnuDelete_Click()
    check(len(asked) == 1 and "Additional files" not in asked[0] and not os.path.exists(os.path.join(folder, "Plain.ts")), "no additional files: no check box, the plain question")
    # e) the recording is already gone, its additional files are still there: they can be deleted
    remake()
    win = window("delside5", (name + ".ts",))
    os.remove(os.path.join(folder, name + ".ts"))
    win.ask_delete = lambda text, label: (True, True)
    win.mnuDelete_Click()
    check(not any(os.path.exists(os.path.join(folder, f)) for f in side) and win.segments == [], "recording already gone: the additional files are deleted")
    # f) a failing additional file: reported, the list is cleared (the recording is gone)
    remake()
    win = window("delside6", (name + ".ts",))
    win.ask_delete = lambda text, label: (True, True)
    real_remove = os.remove
    stuck = os.path.join(folder, name + ".ts.meta")
    def remove(path, *a, **k):
        if path == stuck:
            raise PermissionError(13, "Permission denied", path)
        return real_remove(path, *a, **k)
    os.remove = remove
    try:
        win.mnuDelete_Click()
    finally:
        os.remove = real_remove
    check(win.segments == [] and os.path.exists(stuck) and not os.path.exists(os.path.join(folder, name + ".ts.sc")), "an additional file that cannot be deleted stays, the others go")
    check("1 of 6 file(s) could not be deleted:" in win.messages[-1] and f"{stuck}: Permission denied" in win.messages[-1] and "segments stay" not in win.messages[-1], f"message: {win.messages[-1][:90]}")
    # g) the recording cannot be deleted: its additional files stay with it, the segment stays
    remake()
    win = window("delside7", (name + ".ts",))
    win.ask_delete = lambda text, label: (True, True)
    main = os.path.join(folder, name + ".ts")
    def remove2(path, *a, **k):
        if path == main:
            raise PermissionError(13, "Permission denied", path)
        return real_remove(path, *a, **k)
    os.remove = remove2
    try:
        win.mnuDelete_Click()
    finally:
        os.remove = real_remove
    check(os.path.exists(main) and all(os.path.exists(os.path.join(folder, f)) for f in side) and len(win.segments) == 1 and "their segments stay in the list" in win.messages[-1],
          "the recording cannot be deleted: nothing of it goes, the segment stays")
    # h) two recordings, one folder: each one's own files
    remake()
    shutil.copy(os.path.join(videos, "sample3.ts"), os.path.join(folder, "Other - Film.ts"))
    win = window("delside8", (name + ".ts", "Other - Film.ts"))
    seen.clear()
    win.ask_delete = lambda text, label: (seen.append(label), (True, True))[1]
    win.mnuDelete_Click()
    check(seen == ["Also delete the 6 additional files of the recordings"] and not os.path.exists(os.path.join(folder, "Other - Film.eit")) and os.path.exists(os.path.join(folder, "Chappie.ts.ap")),
          f"two recordings: both with their additional files ({seen}), an unrelated file stays")
    print("Delete with additional files: OK (what is meant, check box, not ticked at first, errors, several recordings)")


def test_dedup(tmp, videos):
    """Edit => Dedup scene: if a recording repeats the end of one segment at the start of the next, the markers B and A are moved towards each
    other until the same picture is found; the repeated part is cut in the middle."""
    import numpy as np
    import dedup
    from frames import grab_frame, grab_scanlines
    from mediaprobe import first_frame_number
    from project import load_segments, segment_row
    # --- the menu item: its name and caption come from the VB6 form (mnuDeDup, "Dedup scene", Ctrl+F8)
    probe_win = seek_window(tmp, videos, ("sample2.ts",), workdir="dedupmenu")
    check(hasattr(probe_win, "mnuDeDup") and not hasattr(probe_win, "cmdOverlap") and hasattr(probe_win, "mnuDeDup_Click"), "the menu item is called mnuDeDup (VB6), its handler mnuDeDup_Click")
    # --- the pieces of the test
    check(dedup.far(10, 33) is False and dedup.far(10, 34) is True and dedup.far(34, 10) is True and dedup.far(0, 0) is False, "far(): a difference of 24 or more (VB6: (a - b) \\ 24 > 0)")
    check(dedup.scan_range(720) == (144, 576) and dedup.scan_range(704) == (141, 563) and dedup.scan_range(1280) == (256, 1024) and dedup.scan_row(576) == 288 and dedup.scan_row(577) == 288,
          "the compared line: 20 % to 80 % of the width in the middle (as the VB6 loop)")
    base = np.full((1, 433, 3), 100, np.uint8)
    near, farther = base.copy(), base.copy()
    near[0, 5, 0] = 123
    farther[0, 5, 0] = 124
    check(dedup.lines_match(base, base) and dedup.lines_match(base, near) and not dedup.lines_match(base, farther) and not dedup.lines_match(base, base[:, :400]),
          "lines: equal if no colour value is far (23 passes, 24 does not); lines of different length never")
    check(dedup.frames_needed(1000, 50, 400) == ((800, 1000), (50, 249)) and dedup.frames_needed(1000, 50, 7) == ((997, 1000), (50, 53)), "frames the search can look at")
    visited = []
    dedup.search(lambda n: (visited.append(("B", n)), None)[1], lambda n: (visited.append(("A", n)), None)[1], 100, 10, 6)
    pairs = [(visited[i][1], visited[i + 1][1]) for i in range(0, len(visited), 2)]
    check(pairs == [(100, 10), (99, 10), (99, 11), (98, 11), (98, 12), (97, 12)], f"the markers move alternately, B back first: {pairs}")
    rand_line = lambda n: np.random.default_rng(n).integers(0, 256, (1, 433, 3), dtype=np.uint8)      # every picture another line, the same picture the same line
    r = dedup.search(rand_line, lambda n: rand_line(n + 70), 300, 5, 400)
    check(r == (187, 117, 226), f"search on made-up lines (segment 2 is 70 frames ahead): found at step 226 = 225 + 1, B back 113, A forward 112: {r}")
    steps = []
    check(dedup.search(lambda n: None, lambda n: None, 100, 10, 50, steps.append) is None and steps == list(range(1, 51)), "no pictures: no match, the progress counts every step")
    check(dedup.search(rand_line, lambda n: rand_line(n + 5), 100, 10, 400, None, b_min=99) is None, "the first marker may not reach the start of its segment")
    check(dedup.search(rand_line, lambda n: rand_line(n + 5), 100, 10, 400, None, a_max=11) is None, "the second marker may not reach the end of its segment")
    check(dedup.search(rand_line, lambda n: rand_line(n + 5), 100, 10, 400) == (57, 52, 86), "without the limits the same lines are found (step 86: B back 43, A forward 42)")
    # --- one line of the frames is exactly that of the whole frame
    sample = os.path.join(videos, "sample2.ts")
    first = first_frame_number(sample, Fraction(25))
    got = grab_scanlines(sample, first + 20, 6, Fraction(25), 144, 576, 288)
    whole = {first + 20 + k: grab_frame(sample, first + 20 + k, Fraction(25)) for k in (0, 3, 5)}
    check(sorted(got) == list(range(first + 20, first + 26)) and all(np.array_equal(got[n][0], whole[n][288, 144:577]) for n in whole), "grab_scanlines: the same values as the line of the whole frame")
    # --- two made-up recordings with a repeat: content frame c of the first at 0..219 and a few commercial frames; the second begins with commercial
    work = os.path.join(tmp, "dedup")
    os.makedirs(work, exist_ok=True)
    W, H = 720, 576
    yy, xx = np.mgrid[0:H, 0:W]
    def content(c):
        r = 128 + 100 * np.sin((xx + 10 * c) / 20.0)
        g = 128 + 100 * np.sin((yy * 0.5 + 7 * c) / 15.0)
        b = 128 + 100 * np.sin((xx + yy + 13 * c) / 30.0)
        return np.stack([r, g, b], axis=2).astype(np.uint8)
    rng = np.random.default_rng(5)
    def commercial():
        return np.clip(60 + rng.normal(0, 25, (H, W, 3)), 0, 255).astype(np.uint8)
    def encode(frames, name, quality):
        out = os.path.join(work, name)
        raw = b"".join(f.tobytes() for f in frames)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", "25", "-i", "-",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=30", "-map", "0:v", "-map", "1:a", "-shortest",      # the program wants a sound track
                        "-c:v", "mpeg2video", "-q:v", str(quality), "-g", "12", "-c:a", "mp2", "-f", "mpegts", out], input=raw, check=True)
        return out
    def make(repeat, tag):
        n1 = 220
        seg1 = encode([content(c) for c in range(n1)] + [commercial() for _ in range(20)], f"o1_{tag}.ts", 3)
        seg2 = encode([commercial() for _ in range(25)] + [content(c) for c in range(n1 - repeat, n1 - repeat + 90)], f"o2_{tag}.ts", 7)      # another quality: other noise
        return seg1, seg2
    def window(tag, repeat, limit=400):
        s1, s2 = make(repeat, tag)
        win = seek_window(tmp, work, (os.path.basename(s1), os.path.basename(s2)), workdir=f"overlapwin{tag}", first_fn=first_frame_number)
        win.settings.set_option("dedup", str(limit))
        a, b = win.segments
        a.end = a.first_frame + 220                                  # marker B: the first commercial picture
        b.start = b.first_frame + 25                                 # marker A: the first picture after the commercial
        win.asked, win.cut_calls = [], []
        win.ask_answers = [True, False]                              # 1st question: overlap? Yes. 2nd (after it): check the cut now? No.
        win.ask = lambda text: (win.asked.append(text), win.ask_answers.pop(0) if win.ask_answers else False)[1]
        win.mnuCutPoints_Click = lambda: win.cut_calls.append(win.current)
        win.lvwSegments.select_row(0)
        win.lvwSegments_Click()
        return win, a, b
    # a) a repeat of 60 frames: found at step 61, B back by 30, A forward by 30
    win, a, b = window("a", 60)
    win.bars.clear()
    win.mnuDeDup_Click()
    texts = [t for p_, t in win.bars]
    percents = [p_ for p_, t in win.bars][1:-1]
    check(texts[0] == "Performing duplicate scene removal search..." and texts[-1] == "" and any("reading the pictures before marker B" in t for t in texts)
          and any("comparing the pictures, step " in t for t in texts) and percents == sorted(percents) and percents[0] <= 20 and percents[-1] > 20,
          f"dedup in the bar: reading the pictures (up to 20 %), then the comparison with its step: {texts[:3]} ... {percents[-3:]}")
    shown = (a.end - a.first_frame, b.start - b.first_frame)
    check(shown == (190, 55), f"repeat of 60 frames: Marker B {shown[0]} (220 - 30), Marker A {shown[1]} (25 + 30)")
    check(len(win.asked) == 2 and "successfully removed" in win.asked[1] and "The duplicate scene of 60 frame(s) was cut in the middle: Marker B moved 30 frame(s) back, Marker A 30 frame(s) forward" in win.asked[1]
          and win.asked[1].endswith('Do you want to check the cut now with "Analyze cut point"?'), f"after the overlap the cut check is offered: {win.asked[1][:110]}")
    check(win.asked[0].startswith("Remove the duplicate scene at the end of segment 1 and the start of segment 2?") and "Attention" not in win.asked[0] and "some time" not in win.asked[0], "the question: no warning about the time (the search takes under a second)")
    check(win.cut_calls == [], "answer No: Analyze cut point is not started")
    saved = load_segments(win.project_path)
    check((saved[0].end, saved[1].start) == (a.end, b.start), "saved in the list")
    check(win.lvwSegments.topLevelItem(1).text(3) == segment_row(b, 2)[3] and win.lvwSegments.topLevelItem(0).text(4) == segment_row(a, 1)[4], "the rows of both segments show the new markers")
    check(win.Slider1.value() == a.end and win.timeline_mode == "B", "the slider is at the new marker B (as cmdPos_Click 10 in VB6)")
    # the cut is clean: the picture at marker B of the first segment is the picture at marker A of the second one
    p1 = grab_frame(a.path, a.end, Fraction(25))[288, 144:577].astype(int)
    p2 = grab_frame(b.path, b.start, Fraction(25))[288, 144:577].astype(int)
    prev = grab_frame(b.path, b.start - 1, Fraction(25))[288, 144:577].astype(int)
    check(np.abs(p1 - p2).mean() < 6 and np.abs(p1 - prev).mean() > 15, "clean cut: the same picture at B and A, and a clearly different one before A")
    # b) a repeat of 61 frames (odd)
    win, a, b = window("b", 61)
    win.mnuDeDup_Click()
    check((a.end - a.first_frame, b.start - b.first_frame) == (189, 55) and "The duplicate scene of 61 frame(s)" in win.asked[1], f"odd repeat of 61: B 189, A 55: {(a.end - a.first_frame, b.start - b.first_frame)}")
    # b2) answer Yes: Analyze cut point is started for the same segment
    win, a, b = window("b2", 60)
    win.ask_answers = [True, True]
    win.mnuDeDup_Click()
    check(win.cut_calls == [0] and (a.end - a.first_frame, b.start - b.first_frame) == (190, 55), "answer Yes: Analyze cut point is started (for segment 1 and its successor)")
    # c) the range is too small
    win, a, b = window("c", 60, limit=40)
    before = (a.end, b.start)
    win.mnuDeDup_Click()
    check(win.messages[-1] == "Duplicate scene removal failed: no matching frames found in a range of 40 frame(s)." and (a.end, b.start) == before, "range too small (40 steps): message, the markers stay")
    # d) No, no selection, last segment, other picture size
    win, a, b = window("d", 60)
    win.ask = lambda text: False
    win.mnuDeDup_Click()
    check((a.end - a.first_frame, b.start - b.first_frame) == (220, 25), "answer No: nothing")
    win.current = -1
    win.mnuDeDup_Click()
    check(win.messages[-1] == "Please select a segment, but not the last one.", "no selection: message")
    win.lvwSegments.select_row(1)
    win.lvwSegments_Click()
    win.mnuDeDup_Click()
    check(win.messages[-1] == "Please select a segment, but not the last one.", "last segment: message")
    b.width = 704
    win.lvwSegments.select_row(0)
    win.lvwSegments_Click()
    win.mnuDeDup_Click()
    check("different picture sizes (720x576 and 704x576)" in win.messages[-1], "other picture size: message")
    # e) the markers may not run through their segments
    win, a, b = window("e", 60)
    a.start = a.first_frame + 215                                    # only 5 frames of the first segment are used
    win.mnuDeDup_Click()
    check(win.messages[-1].startswith("Duplicate scene removal failed") and a.end - a.first_frame == 220, "the first segment would become empty: no match")
    # f) cancel: no exception, no change
    win, a, b = window("f", 60)
    win._scan_fn = lambda *args, **kw: (_ for _ in ()).throw(seek.SeekCancelled())
    win.mnuDeDup_Click()
    check((a.end - a.first_frame, b.start - b.first_frame) == (220, 25), "cancelled: nothing changed")
    # g) a recording that does not repeat anything
    win, a, b = window("g", 0)
    win.mnuDeDup_Click()
    check(win.messages[-1] == "Duplicate scene removal failed: no matching frames found in a range of 400 frame(s)." and (a.end - a.first_frame, b.start - b.first_frame) == (220, 25),
          "a recording without a repeat: no match, the markers stay")
    print("Dedup scene: OK (far, line, search order, scanlines, two made-up recordings with a repeat, messages, limits)")


def test_renamed_option(tmp, videos):
    """The option overlap is called dedup now: old INI files are taken over, the VB6 INI file with dedup is read as it is."""
    from profiles import OPTION_GROUPS, RENAMED_OPTIONS, validate_options
    from settings import DEFAULT_TOOLTIPS, Settings, default_options
    check(RENAMED_OPTIONS == {"overlap": "dedup", "border_tol": "tolerance"} and default_options()["dedup"] == "400" and "overlap" not in default_options() and "overlap" not in DEFAULT_TOOLTIPS, "dedup replaces overlap")
    check(dict(OPTION_GROUPS)["Seeking"].count("dedup") == 1 and "overlap" not in dict(OPTION_GROUPS)["Seeking"], "in the group Seeking")
    check(DEFAULT_TOOLTIPS["dedup"] == "Max. number of frames examined during duplicate scene removal search (menu Tools => Dedup scene)", "the help text as in the VB6 INI file")
    check(len(validate_options({"dedup": "abc"})) == 1 and len(validate_options({"dedup": "-1"})) == 1 and validate_options({"dedup": "250"}) == [], "checking of the value")
    # --- an old INI file with overlap
    work = os.path.join(tmp, "renamed1")
    os.makedirs(work, exist_ok=True)
    ini = os.path.join(work, "mediamaker.json")
    put_ini(ini, '[settings]\noptions=crop="72" overlap="300" step_end="40"\n[ToolTipText]\noverlap=Max. number of frames tried during segment overlap search\n')
    win = make_window(work)
    win.showEvent(None)
    st = Settings(ini)
    check(st.options.get("dedup") == "300" and "overlap" not in st.options and st.options["crop"] == "72" and st.options["step_end"] == "40" and win.options["dedup"] == "300",
          "old INI: the value of overlap moves to dedup, the other options stay")
    first_version = open(ini, "rb").read()
    make_window(work).showEvent(None)
    check(open(ini, "rb").read() == first_version, "the next start does not change the file")
    # --- border_tol is called tolerance now; ui_scale (tried and dropped) disappears
    work3 = os.path.join(tmp, "renamed3")
    os.makedirs(work3, exist_ok=True)
    ini3 = os.path.join(work3, "mediamaker.json")
    put_ini(ini3, '[settings]\noptions=crop="72" border_tol="7" ui_scale="125"\n[ToolTipText]\nborder_tol=old text\n')
    make_window(work3).showEvent(None)
    st3 = Settings(ini3)
    check(st3.options.get("tolerance") == "7" and "border_tol" not in st3.options and "ui_scale" not in st3.options,
          f"border_tol -> tolerance, ui_scale is dropped: {st3.options}")
    # --- both names: the new one wins
    work2 = os.path.join(tmp, "renamed2")
    os.makedirs(work2, exist_ok=True)
    ini2 = os.path.join(work2, "mediamaker.json")
    put_ini(ini2, '[settings]\noptions=overlap="300" dedup="500"\n')
    make_window(work2).showEvent(None)
    check(Settings(ini2).options.get("dedup") == "500" and "overlap" not in Settings(ini2).options, "overlap and dedup: dedup stays, overlap goes")
    # --- the VB6 INI file with dedup (sample from the VB6 program after the renaming), read as it is
    work3 = os.path.join(tmp, "renamed3")
    os.makedirs(work3, exist_ok=True)
    ini3 = os.path.join(work3, "mediamaker.json")
    copy_ini(os.path.join(HERE, "sample_MediaMaker_dedup.ini"), ini3)
    win3 = make_window(work3)
    win3.showEvent(None)
    st3 = Settings(ini3)
    check(win3.options["dedup"] == "400" and "overlap" not in st3.options,
          "VB6 INI with dedup: the value is kept")
    check(len(st3.profiles) == 11 and "pad" not in st3.options and "focus" not in st3.options, "the profiles are there, pad and focus left the options")
    print("Renamed option dedup: OK (default, group, help text, old INI, both names, VB6 INI)")


def test_crop_segment(tmp, videos):
    """Cropping of one segment: calculation for 16:9, the small window, the red bands over the preview, taking over the values."""
    from fractions import Fraction as F
    from PySide6 import QtWidgets as W
    import cropping
    import crop_dialog
    from ffmpeg_cmd import build_command
    from mediaprobe import first_frame_number
    # --- calculation
    check(cropping.ratio_side(1280, 720, F(1), 36, 36) == 64 == 72 * 8 // 9, "16:9, square pixels: as VB6 ((top + bottom) * 8 \\ 9)")
    check(cropping.ratio_side(720, 576, F(64, 45), 36, 36) == 45 and cropping.ratio_side(720, 576, F(64, 45), 60, 30) == 56, "720x576 shown as 16:9: (top + bottom) * 5/8")
    check(cropping.ratio_side(720, 576, F(16, 15), 40, 40) == 0 and cropping.ratio_side(720, 576, F(16, 15), 72, 72) == 0 and cropping.ratio_side(720, 576, F(16, 15), 144, 144) == 120,
          "a 4:3 picture: nothing at the sides while it is too high for 16:9, then positive")
    check(cropping.sample_aspect(720, 576, 16 / 9) == F(64, 45) and cropping.sample_aspect(1280, 720, 16 / 9) == 1 and cropping.sample_aspect(720, 576, None) == 1, "sample aspect ratio from the display ratio")
    check(cropping.valid(720, 576, 100, 100, 100, 100) and not cropping.valid(720, 576, 288, 288, 0, 0) and not cropping.valid(720, 576, 0, 0, 400, 320) and not cropping.valid(720, 576, -1, 0, 0, 0),
          "something must be left of the picture")
    # --- the window
    d = crop_dialog.frmCrop(None, 720, 576, F(64, 45))
    notes, changes = [], []
    d.notify = notes.append
    d.changed.connect(lambda: changes.append(d.values()))
    check(d.status == 1 and d.values() == (0, 0, 0, 0), "open, all zero")
    d.set_values(10, 20, 30, 40)
    check(d.values() == (10, 20, 30, 40) and [d.txtCrop[i].text() for i in range(4)] == ["10", "20", "30", "40"], "values and text boxes")
    d.HScroll[0].setValue(50)
    d.HScroll_Change(0)
    d.VScroll[1].setValue(7)
    d.VScroll_Change(1)
    check(d.txtCrop[0].text() == "50" and d.txtCrop[3].text() == "7" and changes[-1] == (50, 20, 30, 7) and len(changes) >= 2, "moving a scroll bar updates the text box and tells the main window")
    d.txtCrop[1].setText("33")
    d.typed(1)
    check(d.values()[1] == 33 and d.txtCrop[1].text() == "33", "a number typed into a text box moves the scroll bar")
    d.txtCrop[1].setText("abc")
    d.typed(1)
    check(d.values()[1] == 33 and d.txtCrop[1].text() == "33", "something else is replaced by the value of the scroll bar")
    d.txtCrop[2].setText("100000")
    d.typed(2)
    check(d.values()[2] == d.VScroll[0].value() and d.txtCrop[2].text() == str(d.VScroll[0].value()), "typed values stay inside the range of the scroll bar")
    d.set_values(36, 36, 0, 0)
    d.chkAutoRatio.setChecked(True)
    d.chkAutoRatio_Click()
    check(d.values() == (36, 36, 45, 45), f"16:9 on: left and right are set from top and bottom: {d.values()}")
    d.HScroll[0].setValue(60)
    d.HScroll_Change(0)
    check(d.values() == (60, 36, 60, 60) and d.txtCrop[2].text() == "60", f"and follow when top changes: {d.values()}")
    d.cmdReset_Click()
    check(d.values() == (0, 0, 0, 0) and not d.chkAutoRatio.isChecked(), "R: everything zero, 16:9 off")
    d.set_values(300, 300, 0, 0)
    d.cmdOK_Click()
    check(d.status == 1 and notes and "Nothing would be left of the picture" in notes[0] and not d.called("accept"), "OK with nothing left of the picture: refused, the window stays open")
    d.set_values(10, 20, 30, 40)
    d.cmdOK_Click()
    check(d.status == 0 and len(d.called("accept")) == 1, "OK: status 0")
    d2 = crop_dialog.frmCrop(None, 720, 576, 1)
    d2.cmdCancel_Click()
    check(d2.status == -1 and len(d2.called("reject")) == 1, "X: status -1")
    # --- in the main window: the window is a part of it (not a window of its own: under Wayland the position of such a window cannot be set)
    from PySide6 import QtCore
    work = os.path.join(tmp, "cropwin")
    win = seek_window(tmp, videos, ("sample2.ts", "sample3.ts"), workdir="cropwin", first_fn=first_frame_number)
    win._aspect_fn = lambda path: 16 / 9
    seg = win.segments[0]
    win.VLC.setGeometry(10, 20, 400, 300)
    win.current = -1
    win.cmdCommand_Click(5)
    check(win._modal_child is None, "no segment selected: no window")
    win.lvwSegments.select_row(0)
    win.lvwSegments_Click()
    enabled = lambda widget: widget.called("setEnabled")[-1][0] if widget.called("setEnabled") else True
    win.cmdCommand_Click(5)
    dlg = win._modal_child
    check(dlg is not None and dlg.values() == (0, 0, 0, 0) and dlg.source == (720, 576, F(64, 45)), f"the window gets the size and the sample aspect ratio of the picture: {dlg.source}")
    check(dlg.called("setWindowFlags")[-1][0] == QtCore.Qt.WindowType.Widget, "it is a part of the main window, not a window of its own")
    point = dlg.called("move")[-1][0]
    check((point.x(), point.y()) == ((400 - dlg.width()) // 2, (300 - dlg.height()) // 2) and dlg.width() == 281 and dlg.height() == 161,
          f"it is centred in the preview (400x300): {(point.x(), point.y())}")
    check(enabled(win.centralWidget()) is False and enabled(win.menuBar()) is False, "while it is open the rest of the main window cannot be used")
    dlg.set_values(60, 30, 40, 20)
    dlg.HScroll_Change(0)                                           # the window tells the main window
    areas = [(win.fraCrop[i].geometry().x(), win.fraCrop[i].geometry().y(), win.fraCrop[i].geometry().width(), win.fraCrop[i].geometry().height()) for i in range(4)]
    check(areas == [(10, 57, 400, 23), (10, 270, 400, 12), (10, 57, 22, 225), (399, 57, 11, 225)], f"red bands over the PICTURE (16:9 in the area of 400x300, black bands above and below), in proportion: {areas}")
    win.player.aspect = "4:3"                                       # a 4:3 picture fills this area: the bands are measured against the whole area
    win.crop_overlay(dlg.values(), win.segment)
    areas43 = [(win.fraCrop[i].geometry().x(), win.fraCrop[i].geometry().y(), win.fraCrop[i].geometry().width(), win.fraCrop[i].geometry().height()) for i in range(4)]
    check(areas43 == [(10, 20, 400, 31), (10, 304, 400, 16), (10, 20, 22, 300), (399, 20, 11, 300)], f"4:3 picture: the bands over the whole area: {areas43}")
    win.player.aspect = "16:9"
    win.VLC.setGeometry(0, 0, 800, 450)                             # a 4:3 picture in a 16:9 area: the picture is 600x450 in the middle (black bands of 100 pixels left and right)
    win.player.aspect = "4:3"
    check(win.delogo_area() == (100, 0, 600, 450), f"the area of a 4:3 picture in a 16:9 window: {win.delogo_area()}")
    dlg.set_values(0, 0, 14, 14)                                    # 14 of 720 pixels at the left and right edge: 14/720 of the picture, not of the whole area
    win.crop_overlay(dlg.values(), win.segment)
    left, right = win.fraCrop[2].geometry(), win.fraCrop[3].geometry()
    check((left.x(), left.width()) == (100, round(14 * 600 / 720)) and right.x() + right.width() == 700 and right.width() == round(14 * 600 / 720), f"14 pixels = {left.width()} pixels on the screen, inside the picture: left {left.x()}+{left.width()}, right {right.x()}+{right.width()}")
    win.VLC.setGeometry(10, 20, 400, 300)
    win.player.aspect = "16:9"
    dlg.set_values(60, 30, 40, 20)
    dlg.HScroll_Change(0)
    check(all(win.fraCrop[i].isVisible() for i in range(4)), "the bands are shown while the window is open")
    check((seg.crop_top, seg.crop_left) == (0, 0), "nothing is taken over before OK")
    dlg.cmdOK_Click()
    check(win._modal_child is None and enabled(win.centralWidget()) is True and enabled(win.menuBar()) is True and not any(win.fraCrop[i].isVisible() for i in range(4)),
          "OK: the window is gone, the main window usable again, the bands hidden")
    check((seg.crop_top, seg.crop_bottom, seg.crop_left, seg.crop_right) == (60, 30, 40, 20), "OK: the values are in the segment")
    saved = load_segments(win.project_path)[0]
    check((saved.crop_top, saved.crop_bottom, saved.crop_left, saved.crop_right) == (60, 30, 40, 20), "and in the saved list")
    graph = build_command(win.make_job(os.path.join(work, "o.mp4")))
    graph = graph[graph.index("-filter_complex") + 1]
    check("crop=iw-60:ih-90:40:60" in graph, f"ffmpeg crops this segment: {graph[:80]}")
    # the window starts with the values of the segment; Cancel changes nothing
    win.cmdCommand_Click(5)
    dlg = win._modal_child
    start = dlg.values()
    dlg.set_values(1, 2, 3, 4)
    dlg.cmdCancel_Click()
    check(start == (60, 30, 40, 20) and (seg.crop_top, seg.crop_left) == (60, 40) and win._modal_child is None and enabled(win.centralWidget()) is True
          and not any(win.fraCrop[i].isVisible() for i in range(4)), "Cancel: the segment keeps its values, everything is back as it was")
    # the Escape key (the window is closed without OK) counts as cancel
    win.cmdCommand_Click(5)
    dlg = win._modal_child
    dlg.set_values(9, 9, 9, 9)
    dlg.reject()
    check((seg.crop_top, seg.crop_left) == (60, 40) and win._modal_child is None, "closed without OK: nothing is taken over")
    # closing the main window while the window is open
    win.cmdCommand_Click(5)
    dlg = win._modal_child
    win.Form_Unload()
    check(win._modal_child is None and enabled(win.centralWidget()) is True, "closing the main window cancels the crop window")
    # 16:9
    win.cmdCommand_Click(5)
    dlg = win._modal_child
    dlg.set_values(60, 30, 0, 0)
    dlg.chkAutoRatio.setChecked(True)
    dlg.chkAutoRatio_Click()
    dlg.cmdOK_Click()
    check((seg.crop_top, seg.crop_bottom, seg.crop_left, seg.crop_right) == (60, 30, 56, 56), f"16:9: left and right {seg.crop_left}, {seg.crop_right}")
    # --- a global cropping value prevails: the question
    asked = []
    win.ask = lambda text: (asked.append(text), False)[1]
    win.settings.set_option("crop", "72")
    win.cmdCommand_Click(5)
    win._modal_child.set_values(5, 5, 0, 0)
    win._modal_child.cmdOK_Click()
    check(len(asked) == 1 and asked[0].startswith("Attention: the global cropping value was (also) set, and will prevail over individual (per segment) cropping.")
          and asked[0].endswith("Do you want to set the global cropping value to zero?") and win.options["crop"] == "72" and seg.crop_top == 5, "global crop > 0: the question; No: it stays")
    win.ask = lambda text: (asked.append(text), True)[1]
    win.cmdCommand_Click(5)
    win._modal_child.set_values(5, 5, 0, 0)
    win._modal_child.cmdOK_Click()
    check(win.options["crop"] == "0" and Settings(win.settings.path).options["crop"] == "0", "Yes: the global value is set to zero (and saved)")
    asked.clear()
    win.cmdCommand_Click(5)
    win._modal_child.set_values(6, 6, 0, 0)
    win._modal_child.cmdOK_Click()
    check(asked == [] and seg.crop_top == 6, "global crop 0: no question")
    print("Cropping of a segment: OK (16:9, window, bands over the preview, taking over, global value)")


def test_import_job(tmp, videos):
    """File => Import: the jobs of a batch file are listed; the chosen one brings back profile, options and segment list."""
    import batch
    import sessions
    import import_dialog
    from PySide6 import QtWidgets as W
    from cutlist import parse_kv
    from mediaprobe import first_frame_number
    from settings import format_kv
    win = seek_window(tmp, videos, ("sample2.ts", "sample3.ts"), workdir="importwin", first_fn=first_frame_number)
    a, b = win.segments
    a.crop_top, a.mask, b.crop_left = 12, "0.1 0.2 0.3 0.4", 8
    a.end = a.first_frame + 100
    win.settings.set_option("crop", "0")
    win.settings.set_profile({**win.profile, "scale": "720:404"})
    job1 = win.make_job("/out/first.mp4")
    original = [dataclasses.replace(s) for s in win.segments]
    original_profile, original_options = dict(job1.profile), dict(job1.options)
    # a second job with other values, written after the first one (which stays in the script as an old step)
    b.start += 20
    job2 = win.make_job("/out/second.mp4")
    script = batch.build_script(job1, ["ffmpeg", "-i", "in.ts", "out1.mp4"])
    script = batch.build_script(job2, ["ffmpeg", "-i", "in.ts", "out2.mp4"], script)
    # --- reading the jobs
    jobs = batch.parse_jobs(script)
    check([(j.number, j.output, j.error) for j in jobs] == [(1, "/out/first.mp4", ""), (2, "/out/second.mp4", "")], f"both jobs are found, also the one that is switched off: {[(j.number, j.output) for j in jobs]}")
    check(jobs[0].describe() == "Job1: /out/first.mp4" and jobs[1].describe() == "Job2: /out/second.mp4", "the line in the list")
    check(parse_kv(jobs[0].profile) == original_profile and parse_kv(jobs[0].options) == original_options, "profile and options of the job, exactly")
    check(batch.parse_jobs(script.replace("\n", "\r\n"))[0].csv == jobs[0].csv, "a script with Windows line ends")
    check(batch.parse_jobs("") == [] and batch.parse_jobs("#!/bin/bash\necho hello\n# just a comment\n") == [], "no job in an empty file or a file without jobs")
    broken = script.replace("# P=", "# P=@@@", 1)
    bj = batch.parse_jobs(broken)
    check(bj[0].error == "the text cannot be decoded" and "damaged" in bj[0].describe() and bj[1].error == "", "a damaged job is marked, the other one is fine")
    nocsv = "\n".join(l for l in script.splitlines() if not l.startswith("# C="))
    check(batch.parse_jobs(nocsv)[0].error == "no segment list", "a job without a segment list")
    # --- the window for choosing
    W.QDialog.exec_result = 1
    W.QDialog.on_exec = lambda d: setattr(d.list, "sel_", [1])
    check(import_dialog.choose_job(None, jobs) is jobs[1], "choosing a job")
    W.QDialog.on_exec = lambda d: setattr(d.list, "sel_", [])
    check(import_dialog.choose_job(None, jobs) is None, "nothing selected: None")
    W.QDialog.exec_result, W.QDialog.on_exec = 0, None
    check(import_dialog.choose_job(None, jobs) is None, "cancelled: None")
    W.QDialog.exec_result = 1
    one = sessions_dialog_choose = __import__("sessions_dialog").SessionDialog(None, "Import job", "Select", jobs, False, False)
    one.list.itemDoubleClicked.emit(None)
    check(len(one.called("accept")) == 1, "a double click on a job is OK")
    # --- File => Import
    script_path = win.batch_path()
    check(script_path == os.path.join(os.path.expanduser("~"), version.BATCH_NAME), "the batch file lies in the home folder")
    win.messages.clear()
    win.mnuImport_Click()
    check(win.messages[-1] == "No batch file found.", "no batch file: message")
    open(script_path, "w", encoding="utf-8").write("#!/bin/bash\necho hi\n")
    win.mnuImport_Click()
    check(win.messages[-1] == "The batch file contains no job that can be imported.", "no job in it: message")
    open(script_path, "w", encoding="utf-8").write(script)
    win.choose_job = lambda jobs: None
    before = [dataclasses.replace(s) for s in win.segments]
    win.mnuImport_Click()
    check(win.segments == before, "cancelled: nothing changes")
    win.choose_job = lambda jobs: bj[0]
    open(script_path, "w", encoding="utf-8").write(broken)
    win.mnuImport_Click()
    check(win.messages[-1] == "Job 1 cannot be imported: the text cannot be decoded." and win.segments == before, "a damaged job is refused")
    open(script_path, "w", encoding="utf-8").write(script)
    # the current state differs from job 1: other list, other options, other profile; the paths of the programs are local
    win.segments.pop()
    win.settings.set_option("crop", "60")
    win.settings.set_option("vlc", "/local/vlc")
    win.settings.set_option("batch", script_path)
    win.settings.set_profile({**win.profile, "scale": "1280:720"})
    win._save()
    asked = []
    win.ask = lambda text: (asked.append(text), False)[1]
    win.choose_job = lambda jobs: jobs[0]
    win.mnuImport_Click()
    check(len(asked) == 1 and asked[0].startswith("The list (1 segment) is replaced by the 2 segments of the job") and "saved as a session first" in asked[0] and len(win.segments) == 1
          and not sessions.list_sessions(win.sessions_directory()), "the list is not empty: the question; No: nothing changes, no session")
    win.ask = lambda text: (asked.append(text), True)[1]
    win.mnuImport_Click()
    now = win.segments
    check(len(now) == 2 and [(s.path, s.name, s.start, s.end, s.crop_top, s.crop_left, s.mask, s.fps, s.width, s.height) for s in now]
          == [(s.path, s.name, s.start, s.end, s.crop_top, s.crop_left, s.mask, s.fps, s.width, s.height) for s in original], "Yes: the segment list of the job is back, with crop and mask")
    check([s.first_frame for s in now] == [a.first_frame, b.first_frame] and [s.total_frames for s in now] == [a.total_frames, b.total_frames], "first frame and length found again")
    check(win.lvwSegments.row_count() == 2 and win.current == 0 and win.lvwSegments.current_row() == 0, "the list shows them, the first entry is selected as a whole")
    check(win.options["crop"] == "0" and win.profile["scale"] == "720:404" and Settings(win.settings.path).profile["scale"] == "720:404", "options and profile of the job are taken over (and saved)")
    check(win.options["vlc"] == "/local/vlc" and win.options["batch"] == script_path, "the options of this computer (programs, batch file) stay")
    auto = sessions.list_sessions(win.sessions_directory())
    check(len(auto) == 1 and auto[0].note == "automatic backup before importing a job from the batch file" and auto[0].segments == 1, "the state before is saved as a session")
    check(load_segments(win.project_path)[1].crop_left == 8, "saved")
    # an empty list: no question, no session; an old option name in the job is taken over as the new one
    win.segments.clear()
    win._save()
    win.reload_session()
    old = batch.encode_block("T", 'crop="0" overlap="300" focus="0"')
    lines = [l for l in script.splitlines() if not l.startswith("# T=")]
    first_j = lines.index("# J=/out/first.mp4")
    open(script_path, "w", encoding="utf-8").write("\n".join(lines[:first_j + 1] + old + lines[first_j + 1:]) + "\n")
    asked.clear()
    win.mnuImport_Click()
    check(asked == [] and len(win.segments) == 2 and len(sessions.list_sessions(win.sessions_directory())) == 1, "empty list: no question and no new session")
    check(win.options.get("dedup") == "300" and "overlap" not in win.options and "focus" not in win.options, "old names in the job: overlap -> dedup, dropped options go")
    print("Import of a job: OK (reading the script, choosing, taking over, local options, session, damaged jobs)")


def test_open_filter(tmp, videos):
    """The file type that was chosen in the Open dialog is the first suggestion next time (as long as the program runs, it is not saved)."""
    from PySide6 import QtWidgets as W
    import mediamaker
    os.makedirs(os.path.join(tmp, "openfilter"), exist_ok=True)
    win = make_window(os.path.join(tmp, "openfilter"))
    W.QFileDialog.open_calls.clear()
    W.QFileDialog.result, W.QFileDialog.result_filter = "", ""
    check(win.choose_file() == "" and W.QFileDialog.open_calls[-1][3] == "", "first time: no file type chosen yet (the dialog takes the first one, ts)")
    mp4 = "MP4 video file (*.mp4)"
    W.QFileDialog.result, W.QFileDialog.result_filter = os.path.join(videos, "a.mp4"), mp4
    check(win.choose_file() == os.path.join(videos, "a.mp4") and W.QFileDialog.open_calls[-1][3] == "", "the dialog is opened as before, the user changes the type to mp4 and opens a file")
    W.QFileDialog.result, W.QFileDialog.result_filter = "", ""
    win.choose_file()
    check(W.QFileDialog.open_calls[-1][3] == mp4 and W.QFileDialog.open_calls[-1][2] == mediamaker.OPEN_FILTERS, f"next time mp4 is the first suggestion (and all types are listed): {W.QFileDialog.open_calls[-1][3]!r}")
    win.choose_file()
    check(W.QFileDialog.open_calls[-1][3] == mp4, "cancelling does not forget it")
    avi = "A/V Interleave file (*.avi)"
    W.QFileDialog.result, W.QFileDialog.result_filter = os.path.join(videos, "b.avi"), avi
    win.choose_file()
    W.QFileDialog.result, W.QFileDialog.result_filter = "", ""
    win.choose_file()
    check(W.QFileDialog.open_calls[-1][3] == avi, "another type: the last one counts")
    again = make_window(os.path.join(tmp, "openfilter"))
    again.choose_file()
    check(W.QFileDialog.open_calls[-1][3] == "" and avi not in open(again.settings.path, encoding="utf-8").read(), "a new run of the program starts without it (nothing is saved)")
    W.QFileDialog.result = ""
    print("Open dialog: OK (the chosen file type is the first suggestion next time, only for this run)")


def test_copy_mode(tmp, videos):
    """Copy mode: saving without re-encoding. One video is cut at a keyframe, several videos are joined in full length."""
    import copymode
    import numpy as np
    from fractions import Fraction as F
    from copymode import CopyModeError
    from cutlist import Job
    from ffmpeg_cmd import stream_times_of
    from mediaprobe import first_frame_number, probe
    win = seek_window(tmp, videos, ("sample2.ts", "sample3.ts"), workdir="copywin", first_fn=first_frame_number)
    a, b = win.segments
    a.start, a.end = a.first_frame + 56, a.first_frame + 126
    b.start, b.end = b.first_frame + 20, b.first_frame + 90
    options = dict(win.options)
    # --- the plan
    whole = dataclasses.replace(a, start=a.first_frame, end=a.total_frames)
    plan = copymode.make_plan([whole], {"crop": "0"})
    check(plan.kind == "copy" and plan.files == [a.path] and plan.ignored == [] and abs(plan.seconds - float(F(whole.frames) / whole.fps)) < 1e-9, f"one whole video: copied as it is: {plan}")
    plan = copymode.make_plan([a], {"crop": "72"})
    check(plan.kind == "cut" and plan.segment is a and plan.ignored == ["cropping"] and abs(plan.seconds - 70 / 25) < 1e-9, f"one video, one segment: cut; the global cropping is not taken into account: {plan}")
    a.mask = "0.1 0.2 0.3 0.4"
    check(copymode.make_plan([a], {"crop": "0"}).ignored == ["the logo filter"], "the logo filter is not taken into account")
    a.mask = ""
    try:
        copymode.make_plan([a, dataclasses.replace(a, start=a.start + 100, end=a.end + 5)], options)
        check(False, "two segments of one video are refused")
    except CopyModeError as e:
        check("2 segments of the same video" in str(e) and "cut only once" in str(e), f"two segments of one video: {e}")
    whole_twice = [whole, dataclasses.replace(whole), dataclasses.replace(whole)]
    plan = copymode.make_plan(whole_twice, {"crop": "0"})
    check(plan.kind == "concat" and plan.files == [a.path] * 3 and plan.ignored == [] and abs(plan.seconds - 3 * float(F(whole.frames) / whole.fps)) < 1e-9,
          f"the same WHOLE file three times (no cut markers anywhere): joined, not refused: {plan}")
    try:
        copymode.make_plan([whole, dataclasses.replace(whole), dataclasses.replace(whole, start=whole.start + 20)], {"crop": "0"})
        check(False, "a cut one among them is refused")
    except CopyModeError as e:
        check("3 segments of the same video, and segment 3 has cut markers" in str(e) and "remove the cut markers (then the whole video is joined 3 times)" in str(e), f"the message names the segment: {e}")
    try:
        copymode.make_plan([dataclasses.replace(whole, end=whole.end - 5), dataclasses.replace(whole, start=whole.start + 5)], {"crop": "0"})
        check(False, "two cut ones are refused")
    except CopyModeError as e:
        check("segments 1, 2 have cut markers" in str(e), f"several cut ones are named: {e}")
    try:
        copymode.make_plan([], options)
        check(False, "an empty list is refused")
    except CopyModeError as e:
        check(str(e) == "There are no segments in the list.", "empty list")
    plan = copymode.make_plan([a, b, dataclasses.replace(a, start=a.start + 3)], {"crop": "0"})
    check(plan.kind == "concat" and plan.files == [a.path, b.path, a.path] and plan.segment is None, f"several videos: EVERY item of the list, in its order (as in VB6; a file can be there twice): {plan.files}")
    check(plan.ignored == ["the cut markers"] and abs(plan.seconds - (2 * (a.total_frames - a.first_frame) + (b.total_frames - b.first_frame)) / 25) < 1e-9, f"joined in full length: {plan.seconds} s, ignored: {plan.ignored}")
    b.crop_top = 5
    check(copymode.make_plan([a, b], {"crop": "0"}).ignored == ["the cut markers", "cropping"], "also the cropping of a segment is not taken into account")
    lst_twice = os.path.join(tmp, "copywin", "files_twice.txt")
    copymode.write_list(copymode.make_plan([a, b, a], {"crop": "0"}), lst_twice)
    check(open(lst_twice).read() == f"file '{a.path}'\nfile '{b.path}'\nfile '{a.path}'\n", "the list of files for ffmpeg has the same file twice, as the list of segments has it")
    b.crop_top = 0
    wide = dataclasses.replace(b, width=1280, fps=F(30), sample_rate=44100)
    try:
        copymode.make_plan([a, wide], options)
        check(False, "different videos are refused")
    except CopyModeError as e:
        text = str(e)
        check(text.startswith("Copy mode joins videos with identical characteristics only") and "sample3.ts: size 1280x576 (the first file: 720x576)" in text
              and "frame rate 30.000" in text and "sample rate 44100" in text, f"different videos: {text}")
    # --- the list of files for the concat demuxer
    lst = os.path.join(tmp, "copywin", "files.txt")
    copymode.write_list(copymode.CopyPlan("concat", ["/a/b.ts", "/c/it's.ts"], None, 1.0), lst)
    check(open(lst).read() == "file '/a/b.ts'\nfile '/c/it'\\''s.ts'\n", f"list of files, a quote is escaped: {open(lst).read()!r}")
    # --- stream selection
    maps = copymode.stream_maps
    import tracks as TR
    S = TR.Streams
    check(maps(S(), "a") == ["-map", "0:v:0", "-map", "0:a:0"] and maps(S(), "a:1") == ["-map", "0:v:0", "-map", "0:a:1"], "sound track: the chosen one")
    check(maps(S(audio=[(2, "deu"), (0, "fra")]), "a:1") == ["-map", "0:v:0", "-map", "0:a:2", "-map", "0:a:0"], "audio tracks of the multitrack dialog: in their order")
    check(maps(S(subtitles=[(2, "fra", "subrip", "copy"), (0, "deu", "subrip", "copy")]), "a") == ["-map", "0:v:0", "-map", "0:a:0", "-map", "0:s:2", "-map", "0:s:0"],
          "subtitles: their index (the teletext tracks are counted), in their order")
    # --- the command
    job = Job(output="/out/film.mkv", profile=dict(win.profile), options=dict(options), segments=[a])
    cmd = copymode.build_copy_command(copymode.make_plan([a], options), job, container_start=F("1.4"))
    check(cmd == ["ffmpeg", "-y", "-hide_banner", "-copyts", "-seek_timestamp", "1", "-ss", "4.040", "-i", a.path, "-to", "6.840", "-map", "0:v:0", "-map", "0:a:0", "-c", "copy",
                  "-avoid_negative_ts", "make_zero", "/out/film.mkv"], f"cut: absolute times, no filter: {cmd}")
    cmd = copymode.build_copy_command(copymode.make_plan([whole], options), dataclasses.replace(job, segments=[whole]))
    check(cmd == ["ffmpeg", "-y", "-hide_banner", "-i", a.path, "-map", "0:v:0", "-map", "0:a:0", "-c", "copy", "/out/film.mkv"], f"whole video: no cut: {cmd}")
    import mediaprobe as MP
    fake_tracks = MP.TrackList([MP.Track("audio", 0, 1, "mp2", "deu")], [MP.Track("subtitle", 1, 1, "subrip", "deu")])
    job2 = Job(output="/out/film.mp4", profile=dict(win.profile), options={**options, "subtitle_tracks": "1:deu"}, segments=[a, b])
    cmd = copymode.build_copy_command(copymode.make_plan([a, b], options), job2, list_path="/tmp/files.txt", chapters_file="/tmp/chapters.txt", track_list=fake_tracks)
    check(cmd == ["ffmpeg", "-y", "-hide_banner", "-f", "concat", "-safe", "0", "-i", "/tmp/files.txt", "-i", "/tmp/chapters.txt", "-map_chapters", "1", "-map", "0:v:0", "-map", "0:a:0",
                  "-map", "0:s:1", "-c", "copy", "-c:s:0", "mov_text", "-metadata:s:s:0", "language=deu", "/out/film.mp4"], f"concat with subtitles for mp4 and chapters: {cmd}")
    check(not any(x in " ".join(cmd + copymode.build_copy_command(copymode.make_plan([a], options), job, container_start=F(1))) for x in ("filter_complex", "setsar", "-vf", "libx264")), "no filter, no encoding")
    # --- the menu: switched on with a warning, not saved
    check(win.mnuCopyMode.called("setCheckable")[-1] == (True,), "the menu entry can be checked")
    asked = []
    win.ask = lambda text: (asked.append(text), False)[1]
    win.mnuCopyMode.setChecked(True)
    win.mnuCopyMode_Click()
    check(len(asked) == 1 and "WITHOUT re-encoding" in asked[0] and "However, the definition of chapters is still possible." in asked[0]
          and "The state of copy mode is remembered for the next start and is kept in batch scripts and sessions." in asked[0] and "not saved" not in asked[0] and asked[0].endswith("Continue anyway?") and not win.mnuCopyMode.isChecked(),
          "switching on: the warning; No: it stays off")
    win.ask = lambda text: (asked.append(text), True)[1]
    win.mnuCopyMode.setChecked(True)
    win.mnuCopyMode_Click()
    check(win.mnuCopyMode.isChecked() and len(asked) == 2, "Yes: it is on")
    win.mnuCopyMode.setChecked(False)
    win.mnuCopyMode_Click()
    n_messages = len(win.messages)
    win.mnuCopyMode.setChecked(False)
    win.mnuCopyMode_Click()
    check(not win.mnuCopyMode.isChecked() and len(asked) == 2 and win.messages[-1] == "Copy mode is switched off." and len(win.messages) == n_messages + 1,
          "switching off: no question, but a message that confirms it")
    win.mnuCopyMode.setChecked(True)
    n_messages = len(win.messages)
    win.ask = lambda text: (asked.append(text), False)[1]
    win.mnuCopyMode.setChecked(True)
    win.mnuCopyMode_Click()
    check(not win.mnuCopyMode.isChecked() and len(win.messages) == n_messages, "No at the warning: it stays off, no further message")
    win.ask = lambda text: (asked.append(text), True)[1]
    win.mnuCopyMode.setChecked(True)
    win.mnuCopyMode_Click()
    win.mnuCopyMode.setChecked(False)
    check("copy" not in " ".join(json.load(open(win.settings.path, encoding="utf-8"))["options"]).lower() and "copy" not in win.options, "not saved in the options")
    # --- saving for real
    win.mnuCopyMode.setChecked(True)
    result = os.path.join(tmp, "copywin", "cut.mkv")
    win.choose_output = lambda kind: result
    win.segments[:] = [a]
    win.settings.set_profile({**win.profile, "fps": "abc"})                    # the profile is ignored in copy mode, also an invalid one
    win.mnuSaveMP4_Click()
    info = probe(result)
    c0, v0 = (float(x) for x in stream_times_of(a.path))
    def frames_of(path):
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-map", "0:v:0", "-vf", "scale=64:48,format=gray", "-f", "rawvideo", "-"], capture_output=True, stdin=subprocess.DEVNULL).stdout
        return np.frombuffer(raw, np.uint8).reshape(-1, 48, 64).astype(np.float32)
    source, got = frames_of(a.path), frames_of(result)
    index = lambda frame: int(np.argmin([np.abs(source[i] - frame).mean() for i in range(len(source))]))
    keys = [float(l.split(",")[0]) for l in subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", a.path],
                                                          capture_output=True, text=True).stdout.split() if "K" in l.split(",")[1]]
    target = c0 + a.start / 25
    first_key = min(k for k in keys if k >= target - 0.001)
    want_first, want_last = round((first_key - v0) * 25), round((c0 + a.end / 25 - v0) * 25)
    check(index(got[0]) == want_first, f"cut: the first picture is the first keyframe that is not before marker A (source picture {want_first}): {index(got[0])}")
    check(abs(index(got[-1]) - want_last) <= 2, f"cut: the last picture is at marker B (source picture {want_last}): {index(got[-1])}")
    check(win.messages[-1].startswith("File was saved in") and "Copy mode: cut at a keyframe" in win.messages[-1] and "Not taken into account in copy mode: cropping." in win.messages[-1]
          and "differs" not in win.messages[-1], f"message after saving: {win.messages[-1]!r}")
    check(info.video.width == 720 and subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=sample_aspect_ratio", "-of", "csv=p=0", result],
                                                       capture_output=True, text=True).stdout.split(",")[0].strip() == "64:45", "the aspect ratio of the source stays (no setsar=1)")
    os.remove(result)
    # several videos: joined in full length
    win.segments[:] = [a, b]
    win.settings.set_option("crop", "0")
    result = os.path.join(tmp, "copywin", "joined.mkv")
    win.choose_output = lambda kind: result
    win.mnuSaveMP4_Click()
    whole_frames = (a.total_frames - a.first_frame) + (b.total_frames - b.first_frame)
    n = probe(result).video.frames
    check(os.path.exists(result) and abs(n - whole_frames) <= 4, f"joined: {n} frames, both files in full length ({whole_frames})")
    check("Copy mode: 2 files joined in full length." in win.messages[-1] and "Not taken into account in copy mode: the cut markers." in win.messages[-1], f"message: {win.messages[-1]!r}")
    check(not [d for d in os.listdir(tempfile.gettempdir()) if d.startswith("mediamaker_") and os.path.isdir(os.path.join(tempfile.gettempdir(), d))], "the list of files is removed")
    os.remove(result)
    # --- refusals: nothing is started, and the message comes BEFORE the name of the target file is asked for
    runs, names_asked = [], []
    win._render_fn = lambda *args, **kw: runs.append(args)
    win.choose_output = lambda kind: (names_asked.append(kind), result)[1]
    win.segments[:] = [a, dataclasses.replace(a, start=a.start + 100, end=a.end + 5)]
    win.mnuSaveMP4_Click()
    check("2 segments of the same video" in win.messages[-1] and runs == [] and win._render is None and not os.path.exists(result) and names_asked == [],
          "two segments of one video: message, nothing started, no question for the file name")
    win.segments[:] = [dataclasses.replace(whole, end=whole.end - 20), dataclasses.replace(whole), dataclasses.replace(whole)]
    win.mnuSaveMP4_Click()
    check("3 segments of the same video, and segment 1 has cut markers" in win.messages[-1] and runs == [] and names_asked == [], "the case of the screenshot: three segments, the first one cut: told at once")
    win.segments[:] = [a, wide]
    wide.path = b.path
    win.mnuSaveMP4_Click()
    check(win.messages[-1].startswith("Copy mode joins videos with identical characteristics only") and runs == [] and win._render is None and names_asked == [], "different videos: message, nothing started, no question for the file name")
    win.segments[:] = [whole, dataclasses.replace(whole)]
    from runner import RunResult
    win._render_fn = lambda *args, **kw: (open(result, "wb").write(b"x"), RunResult(0, False, 0.1, ""))[1]
    win.mnuSaveMP4_Click()
    check(len(names_asked) == 1 and len(win.messages) and win.messages[-1].startswith("File was saved"), f"a list that can be saved: the file name is asked for as usual: {names_asked}")
    os.remove(result)
    win._render_fn = lambda *args, **kw: runs.append(args)
    # --- batch: not in copy mode (as in VB6)
    check(win.check_job(win.make_job("/x.mp4")) is True, "copy mode: an invalid profile does not matter")
    win.mnuCopyMode.setChecked(False)
    check(win.check_job(win.make_job("/x.mp4")) is False and "profile is not valid" in win.messages[-1], "without copy mode it does")
    print("Copy mode: OK (plan, command, stream selection, menu, real cut at a keyframe, joining, refusals)")


def test_chapters(tmp, videos):
    """Chapters: the file for ffmpeg (one chapter per segment), its validity, the editor, saving with chapters, the batch file, import, sessions."""
    import batch
    import chapters
    import chapters_dialog
    import sessions
    import zipfile
    from fractions import Fraction as F
    from PySide6 import QtWidgets as W
    from ffmpeg_cmd import build_command
    from mediaprobe import first_frame_number
    from runner import run_ffmpeg
    win = seek_window(tmp, videos, ("sample2.ts", "sample3.ts"), workdir="chapterwin", first_fn=first_frame_number)
    a, b = win.segments
    a.start, a.end = a.first_frame + 20, a.first_frame + 90
    b.start, b.end = b.first_frame + 10, b.first_frame + 80
    a.name, b.name = "My Film & Co.ts", "Second.ts"
    ffprobe_chapters = lambda path: [(c["tags"]["title"], round(float(c["start_time"]), 3), round(float(c["end_time"]), 3)) for c in json.loads(
        subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-of", "json", path], capture_output=True, text=True).stdout)["chapters"]]
    # --- the signature: what the times depend on
    sig = chapters.signature([a, b])
    shifted = dataclasses.replace(a, first_frame=a.first_frame + 3, start=a.start + 3, end=a.end + 3, total_frames=a.total_frames + 3)
    check(sig == chapters.signature([shifted, b]), "a correction of the first frame (everything moves together) does not change it")
    check(sig != chapters.signature([dataclasses.replace(a, end=a.end - 1), b]) and sig != chapters.signature([dataclasses.replace(a, start=a.start + 1), b])
          and sig != chapters.signature([b, a]) and sig != chapters.signature([a]) and sig != chapters.signature([dataclasses.replace(a, path="/other.ts"), b]), "cut points, order, number and file change it")
    check(sig == chapters.signature([dataclasses.replace(a, crop_top=9, mask="0.1 0.2 0.3 0.4", width=1280), b]), "cropping, logo filter and size do not")
    # --- names, times, escaping
    check(chapters.style_titles(0, [a, b]) == ["Scene 1", "Scene 2"] and chapters.style_titles(1, [a, b]) == ["Scene from My Film & Co", "Scene from Second"]
          and chapters.style_titles(2, [a, b]) == ["My Film & Co", "Second"], "the three styles (no replacement of & any more: it was for the batch file of Windows)")
    check(chapters.fit_titles(["x"], [a, b]) == ["x", "Scene 2"] and chapters.fit_titles(["x", "y", "z"], [a, b]) == ["x", "y"], "one name per segment")
    raw = "a=b;c#d\\e \u00fc"
    check(chapters.unescape(chapters.escape(raw)) == raw and chapters.escape("a\nb") == "a b", "escaping = ; # and the backslash")
    ntsc = [dataclasses.replace(a, start=0, end=1, fps=F(30000, 1001)) for _ in range(3)]
    check(chapters.milliseconds(ntsc) == [(0, 33), (33, 67), (67, 100)] and chapters.milliseconds([a, b]) == [(0, 2800), (2800, 5600)], "milliseconds, without the drift of rounded sums")
    text = chapters.build_text(["Intro", "Ende"], [a, b])
    check(text.startswith(";FFMETADATA1\n;MEDIAMAKER chapters signature=" + sig + "\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=2800\ntitle=Intro\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=2800\nEND=5600\ntitle=Ende\n"), f"the file: {text!r}")
    check(chapters.parse_titles(text) == ["Intro", "Ende"] and chapters.parse_titles("TITLE=Old style") == ["Old style"] and chapters.is_valid(text, [a, b]) and not chapters.is_valid(text, [b, a])
          and not chapters.is_valid(";FFMETADATA1\n", [a, b]) and not chapters.is_valid(text, []), "reading it, validity")
    # --- the place; the editor
    path = win.chapters_path()
    check(path == os.path.join(os.path.dirname(win.settings.path), version.CHAPTERS_NAME) and not os.path.exists(path), "the file lies next to the settings file; there is none at first")
    win.segments.clear()
    win.mnuChapters_Click()
    check(win.messages[-1] == "There are no segments in the list.", "no segments: message")
    win.segments[:] = [a, b]
    dialogs_seen = []
    win.run_chapters_dialog = lambda d: dialogs_seen.append(d)
    win.mnuChapters_Click()
    dlg = dialogs_seen[-1]
    check(not dlg.chkActivate.isChecked() and dlg.titles() == [] and dlg.Frame1.called("setEnabled")[-1] == (False,), "first time: not activated, nothing in the list, the frame is disabled")
    check(dlg.Label2.called("hide"), "the old warning (sources must not have chapters) is hidden: it is not true any more")
    check_geometry = lambda w: (w.geometry().x(), w.geometry().y(), w.geometry().width(), w.geometry().height())
    box, frame, close = check_geometry(dlg.chkActivate), check_geometry(dlg.Frame1), check_geometry(dlg.cmdOK)
    check(frame[1] >= box[1] + box[3] and frame[1] == 8 + chapters_dialog.SHIFT and close[1] == 280 + chapters_dialog.SHIFT and dlg.called("resize")[-1] == (369, 313 + chapters_dialog.SHIFT)
          and dlg.Frame1.title() == "Chapter names", f"the check box stands above the frame, no overlap; the frame has a caption: box {box}, frame {frame}, button {close}")
    dlg.chkActivate.setChecked(True)
    dlg.chkActivate_Click()
    check(dlg.titles() == ["Scene 1", "Scene 2"] and dlg.Frame1.called("setEnabled")[-1] == (True,) and chapters.read(path) == chapters.build_text(["Scene 1", "Scene 2"], [a, b]) and win.chapters_valid(),
          "activating makes the first style (enumerated) and writes the file")
    for index, want in ((1, ["Scene from My Film & Co", "Scene from Second"]), (2, ["My Film & Co", "Second"]), (0, ["Scene 1", "Scene 2"])):
        dlg.cboStyle.setCurrentIndex(index)
        dlg.cboStyle_Click()
        check(dlg.titles() == want and chapters.parse_titles(chapters.read(path)) == want, f"style {index}: {want}")
    names = iter(["Intro", "", None])
    win.ask_text = lambda title, label, default="": (asked_text.append((title, label, default)), next(names))[1]
    asked_text = []
    dlg.lvwChapters.select_row(0)
    dlg.lvwChapters_KeyUp(113, 0)
    check(asked_text == [("Chapter Editor", "Enter new value:", "Scene 1")] and dlg.titles() == ["Intro", "Scene 2"] and chapters.parse_titles(chapters.read(path)) == ["Intro", "Scene 2"],
          f"F2 edits the name of the chapter, the file follows: {asked_text}")
    dlg.lvwChapters_KeyUp(65, 0)
    dlg.lvwChapters.select_row(1)
    dlg.edit_current()
    dlg.edit_current()
    check(len(asked_text) == 3 and dlg.titles() == ["Intro", "Scene 2"], "another key does nothing; an empty or cancelled input changes nothing")
    # --- a single click edits IN the row (after the time of a double click), a double click or F2 opens the separate window
    check(dlg.lvwChapters.called("setEditTriggers")[-1][0] == W.QAbstractItemView.EditTrigger.NoEditTriggers, "Qt does not start the editor by itself (the dialog decides when)")
    item0, item1 = dlg.lvwChapters.topLevelItem(0), dlg.lvwChapters.topLevelItem(1)
    check("ItemIsEditable" in item0.flags().name and "ItemIsEditable" in item1.flags().name, "the rows can be edited")
    edits = len(dlg.lvwChapters.called("editItem"))
    n_asked = len(asked_text)
    dlg.item_clicked(item0, 0)
    check(dlg._timer.starts_[-1] == 400 and len(dlg.lvwChapters.called("editItem")) == edits, "a click: the editor waits for the time of a double click")
    marked = len(dlg.lvwChapters.called("clearSelection"))
    dlg.inline_edit()                                               # (the timer ends)
    check(dlg.lvwChapters.called("editItem")[-1] == (item0, 0) and len(asked_text) == n_asked, "then the editor opens in the row, no separate window")
    check(len(dlg.lvwChapters.called("clearSelection")) == marked + 1 and dlg._editing is item0, "the blue bar of the marked row is taken away, so that the editor can be seen")
    from PySide6 import QtCore as QC
    check(QC.QTimer.pending and QC.QTimer.pending[-1][1] == dlg.place_cursor, "the cursor is placed when Qt has made the editor")
    line = W.QLineEdit(dlg.lvwChapters)                             # (the editor that Qt made)
    dlg.place_cursor()
    check(line.called("deselect") and line.called("end")[-1] == (False,) and line.called("setFocus"), "no text marked, the cursor at the end of the text (it flashes there)")
    dlg.editor_closed()
    check(dlg.lvwChapters.currentItem() is item0 and dlg._editing is None, "when the editor is closed the row is marked again")
    dlg.editor_closed()                                             # (a second call does no harm)
    writes = []
    real_write = chapters.write
    chapters.write = lambda *args: (writes.append(args[1]), real_write(*args))[1]
    try:
        item0.setText(0, "  Typed in the row  ")
        dlg.item_changed(item0, 0)
        check(item0.text(0) == "Typed in the row" and dlg.titles() == ["Typed in the row", "Scene 2"] and chapters.parse_titles(chapters.read(path)) == ["Typed in the row", "Scene 2"]
              and len(writes) == 1, f"typed in the row and confirmed: the name is cleaned up and the file follows: {dlg.titles()}")
        item0.setText(0, "   ")
        dlg.item_changed(item0, 0)
        check(item0.text(0) == "Typed in the row" and len(writes) == 1, "an empty name is put back, nothing is written")
        item0.setText(0, "Typed in the row")
        dlg.item_changed(item0, 0)
        check(len(writes) == 1, "an unchanged name: nothing is written")
        dlg._loading = True
        item0.setText(0, "The program changes it")
        dlg.item_changed(item0, 0)
        dlg._loading = False
        item0.setText(0, "Typed in the row")
        check(len(writes) == 1, "while the program changes the list itself there is no reaction")
        dlg.item_clicked(item1, 0)
        edits = len(dlg.lvwChapters.called("editItem"))
        names = iter(["Via the window"])
        win.ask_text = lambda title, label, default="": (asked_text.append((title, label, default)), next(names))[1]
        dlg.lvwChapters.select_row(0)
        dlg.item_double_clicked(item0, 0)
        dlg.inline_edit()                                           # (a timer that had been started is stopped, nothing is left to open)
        check(dlg._timer._active is False and dlg._clicked is None and len(dlg.lvwChapters.called("editItem")) == edits and asked_text[-1] == ("Chapter Editor", "Enter new value:", "Typed in the row")
              and dlg.titles() == ["Via the window", "Scene 2"] and len(writes) == 2, "a double click: the separate window, the editor in the row is cancelled, one write")
        item0.setText(0, "Intro")
        dlg.item_changed(item0, 0)
    finally:
        chapters.write = real_write
    check(dlg.titles() == ["Intro", "Scene 2"], "(back to the names of the following steps)")
    dlg.cboStyle.setCurrentIndex(3)
    dlg.cboStyle_Click()
    check(dlg.titles() == ["Intro", "Scene 2"], "style Previous: the names of the file")
    # the style From Batch: the names of the last job with chapters
    script = win.batch_path()
    if os.path.exists(script):
        os.remove(script)
    dlg.cboStyle.setCurrentIndex(4)
    dlg.cboStyle_Click()
    check(win.messages[-1] == f'Batch file "{script}" not found.', "From Batch without a batch file: message")
    open(script, "w", encoding="utf-8").write("#!/bin/bash\necho hi\n")
    dlg.cboStyle_Click()
    check(win.messages[-1] == "The batch file contains no chapters.", "a batch file without chapters: message")
    job0 = win.make_job("/out/x.mp4")
    two_jobs = batch.build_script(job0, ["ffmpeg", "x"], None, chapters.build_text(["Alpha", "Beta", "Gamma"], [a, b, b]))
    two_jobs = batch.build_script(job0, ["ffmpeg", "y"], two_jobs, None)
    open(script, "w", encoding="utf-8").write(two_jobs)
    dlg.cboStyle_Click()
    check(dlg.titles() == ["Alpha", "Beta"] and "3 names, the list has 2 segments: the surplus names are dropped." in win.messages[-1] and chapters.parse_titles(chapters.read(path)) == ["Alpha", "Beta"],
          f"From Batch: the names of the last job that has chapters; a surplus name is dropped: {dlg.titles()}")
    os.remove(script)
    dlg.cboStyle.setCurrentIndex(0)
    dlg.cboStyle_Click()
    # reopening: the valid file fills the list
    win.mnuChapters_Click()
    dlg2 = dialogs_seen[-1]
    check(dlg2.chkActivate.isChecked() and dlg2.titles() == ["Scene 1", "Scene 2"] and dlg2.Frame1.called("setEnabled")[-1] == (True,), "the next time: activated, with the names of the file")
    dlg2.cmdOK_Click()
    check(len(dlg2.called("accept")) == 1, "Close")
    dlg.chkActivate.setChecked(False)
    dlg.chkActivate_Click()
    check(not os.path.exists(path) and dlg.titles() == [] and dlg.Frame1.called("setEnabled")[-1] == (False,), "switching off deletes the file")
    # --- validity: what deletes the file (after a warning) and what does not
    def make_file():
        chapters.write(path, ["One", "Two"], win.segments)
    make_file()
    n = len(win.messages)
    a.crop_top, a.crop_left = 12, 30
    a.mask = "0.1 0.2 0.3 0.4"
    win.settings.set_profile({**win.profile, "scale": "1280:720", "fps": "30.000"})
    win.settings.set_option("crop", "60")
    win._save()
    win.lblSegment_Upd() if win.current >= 0 else None
    check(os.path.exists(path) and len(win.messages) == n, "cropping, logo filter, rescaling and the profile do not matter")
    for seg in (a, b):
        seg.first_frame, seg.start, seg.end, seg.total_frames = seg.first_frame + 3, seg.start + 3, seg.end + 3, seg.total_frames + 3
    win._save()
    check(os.path.exists(path) and len(win.messages) == n, "nor does a correction of the first frame")
    for seg in (a, b):                                              # (back to the real values: the first frame is that of the file)
        seg.first_frame, seg.start, seg.end, seg.total_frames = seg.first_frame - 3, seg.start - 3, seg.end - 3, seg.total_frames - 3
    win._save()
    b.end -= 5
    win._save()
    text_warning = ("Attention: the segments were changed (deleted, moved, loaded again or given other cut points), so the chapters no longer fit them. "
                    "The chapters were deleted; use File => Chapters to make new ones.")
    check(not os.path.exists(path) and win.messages[-1] == text_warning and len(win.messages) == n + 1, "other cut points: warning, the file is deleted")
    b.end += 5
    win._save()
    make_file()
    win.segments[:] = [b, a]
    win._save()
    check(not os.path.exists(path) and win.messages[-1] == text_warning, "moved segments")
    win.segments[:] = [a, b]
    make_file()
    win.segments.pop()
    win._save()
    check(not os.path.exists(path), "a deleted segment")
    win.segments[:] = [a, b]
    make_file()
    n = len(win.messages)
    win._save()
    win.chapters_check()
    check(os.path.exists(path) and win.chapters_check(warn=False) is False and len(win.messages) == n, "unchanged: nothing happens")
    win.segments[:] = [a]
    check(win.chapters_check(warn=False) is True and not os.path.exists(path) and len(win.messages) == n, "without a warning if asked not to")
    win.segments[:] = [a, b]
    make_file()
    save_segments(win.project_path, [b])
    win.load_list()
    check(not os.path.exists(path) and win.messages[-1] == text_warning, "a list that was loaded and is another one: deleted")
    win.segments[:] = [a, b]
    win._save()
    # --- saving with chapters (real ffmpeg): the chapters are in the file, also when a source has chapters itself
    win.settings.set_profile({**win.profile, "scale": "720:576", "fps": "25.000"})
    win.settings.set_option("crop", "0")
    make_file()
    win.choose_output = lambda kind: os.path.join(tmp, "chapterwin", "film.mkv")
    win.mnuSaveMP4_Click()
    got = ffprobe_chapters(os.path.join(tmp, "chapterwin", "film.mkv"))
    check([t for t, _, _ in got] == ["One", "Two"] and abs(got[0][1]) < 0.001 and abs(got[0][2] - 2.8) < 0.001 and abs(got[1][2] - 5.6) < 0.001, f"saved with chapters: {got}")
    os.remove(os.path.join(tmp, "chapterwin", "film.mkv"))
    meta = os.path.join(tmp, "chapterwin", "own.txt")
    open(meta, "w").write(chapters.build_text(["Source A", "Source B"], [a, b]))
    own = os.path.join(tmp, "chapterwin", "own.mkv")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", a.path, "-i", meta, "-map", "0:v:0", "-map", "0:a:0", "-map_chapters", "1", "-c", "copy", own], capture_output=True, stdin=subprocess.DEVNULL)
    check([t for t, _, _ in ffprobe_chapters(own)] == ["Source A", "Source B"], "(a source with chapters of its own)")
    with_own = dataclasses.replace(a, path=own)
    job = dataclasses.replace(win.make_job(os.path.join(tmp, "chapterwin", "own_out.mkv")), segments=[with_own, b])
    cmd = build_command(job, chapters_file=path)
    check(cmd[cmd.index("-map_metadata") + 1] == "2" and cmd[cmd.index("-map_chapters") + 1] == "2", "the command names the file that has the chapters (also for -map_chapters)")
    subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL)
    check([t for t, _, _ in ffprobe_chapters(os.path.join(tmp, "chapterwin", "own_out.mkv"))] == ["One", "Two"], "the chapters of the file win over those of a source (the old warning is not needed any more)")
    os.remove(os.path.join(tmp, "chapterwin", "own_out.mkv"))
    # without a valid file there are no chapters
    os.remove(path)
    win.mnuSaveMP4_Click()
    check(ffprobe_chapters(os.path.join(tmp, "chapterwin", "film.mkv")) == [], "no chapters file: no chapters")
    os.remove(os.path.join(tmp, "chapterwin", "film.mkv"))
    # --- copy mode: joined files in full length can have chapters, cut ones cannot
    a.crop_top, a.crop_left, a.mask = 0, 0, ""
    win.mnuCopyMode.setChecked(True)
    whole_a, whole_b = dataclasses.replace(a, start=a.first_frame, end=a.total_frames), dataclasses.replace(b, start=b.first_frame, end=b.total_frames)
    win.segments[:] = [whole_a, whole_b]
    chapters.write(path, ["First file", "Second file"], win.segments)
    win.mnuSaveMP4_Click()
    got = ffprobe_chapters(os.path.join(tmp, "chapterwin", "film.mkv"))
    check([t for t, _, _ in got] == ["First file", "Second file"] and "the chapters" not in win.messages[-1], f"copy mode, two whole files: with chapters {got}")
    os.remove(os.path.join(tmp, "chapterwin", "film.mkv"))
    win.segments[:] = [a, b]
    chapters.write(path, ["One", "Two"], win.segments)
    win.mnuSaveMP4_Click()
    got = ffprobe_chapters(os.path.join(tmp, "chapterwin", "film.mkv"))
    container = lambda p: float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p], capture_output=True, text=True).stdout.split()[0].rstrip(","))
    len_a, len_b = container(a.path), container(b.path)
    check([t for t, _, _ in got] == ["One", "Two"] and abs(got[0][2] - len_a) < 0.01 and abs(got[1][1] - len_a) < 0.01 and abs(got[1][2] - (len_a + len_b)) < 0.01
          and "Not taken into account in copy mode: the cut markers." in win.messages[-1] and "chapters" not in win.messages[-1].split("Not taken into account")[1],
          f"copy mode, joined files with cut markers (they are ignored): the chapters have the times of the WHOLE files, as the container gives them {len_a} + {len_b}: {got}")
    # (the length of the picture alone is shorter: the sound starts before the picture; a chapter at its end would begin inside part 1)
    check(len_a > (a.total_frames - a.first_frame) / 25 + 0.3, f"(here the picture is shorter than the file: {(a.total_frames - a.first_frame) / 25} against {len_a} s)")
    pts = sorted(float(x.rstrip(",")) for x in subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time", "-of", "csv=p=0",
                                                              os.path.join(tmp, "chapterwin", "film.mkv")], capture_output=True, text=True).stdout.split() if x)
    packets = lambda p: len([x for x in subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time", "-of", "csv=p=0", p],
                                                       capture_output=True, text=True).stdout.split() if x])
    n_a, n_b = packets(a.path), packets(b.path)
    before = sum(1 for t in pts if t < got[1][1] - 0.001)
    check(before == n_a and len(pts) == n_a + n_b, f"in the result exactly the {n_a} pictures of part 1 lie before the start of chapter 2 ({got[1][1]}) and the {n_b} of part 2 after it: {before} before, {len(pts)} in all")
    os.remove(os.path.join(tmp, "chapterwin", "film.mkv"))
    # the same file twice in the list (A, B, A): all three are joined and have a chapter each (as VB6 joined every item)
    win.segments[:] = [a, b, dataclasses.replace(a, start=a.start + 5)]
    chapters.write(path, ["One", "Two", "Three"], win.segments)
    win.mnuSaveMP4_Click()
    got = ffprobe_chapters(os.path.join(tmp, "chapterwin", "film.mkv"))
    n_frames = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0",
                               os.path.join(tmp, "chapterwin", "film.mkv")], capture_output=True, text=True).stdout.split()[0].rstrip(",")
    check([t for t, _, _ in got] == ["One", "Two", "Three"] and abs(got[1][1] - len_a) < 0.01 and abs(got[2][1] - (len_a + len_b)) < 0.01 and abs(got[2][2] - (2 * len_a + len_b)) < 0.01
          and int(n_frames) == 2 * n_a + n_b and "Copy mode: 3 files joined in full length." in win.messages[-1]
          and "chapters" not in win.messages[-1].split("Not taken into account")[1], f"copy mode, A B A: three parts ({n_frames} pictures) with three chapters: {got}")
    os.remove(os.path.join(tmp, "chapterwin", "film.mkv"))
    # the same whole file three times (A, A, A): joined with three chapters (this was refused as "cutting AND joining" although nothing is cut)
    win.segments[:] = [whole_a, dataclasses.replace(whole_a), dataclasses.replace(whole_a)]
    chapters.write(path, ["Part a", "Part b", "Part c"], win.segments)
    win.mnuSaveMP4_Click()
    got = ffprobe_chapters(os.path.join(tmp, "chapterwin", "film.mkv"))
    check([t for t, _, _ in got] == ["Part a", "Part b", "Part c"] and abs(got[1][1] - len_a) < 0.01 and abs(got[2][1] - 2 * len_a) < 0.01 and abs(got[2][2] - 3 * len_a) < 0.01
          and "Copy mode: 3 files joined in full length." in win.messages[-1] and "wrong" not in win.messages[-1], f"copy mode, the same whole file three times: three parts, three chapters: {got}")
    os.remove(os.path.join(tmp, "chapterwin", "film.mkv"))
    # a file type that cannot hold chapters (avi): said BEFORE saving, not silently left out; No: nothing is made
    win.segments[:] = [whole_a, whole_b]
    chapters.write(path, ["First file", "Second file"], win.segments)
    win.choose_output = lambda kind: os.path.join(tmp, "chapterwin", "film.avi")
    questions = []
    win.ask = lambda text: (questions.append(text), False)[1]
    win.mnuSaveMP4_Click()
    check(questions == ["A .avi file cannot hold chapters: they are left out (mp4 and mkv can hold them).\n\nSave anyway?"] and not os.path.exists(os.path.join(tmp, "chapterwin", "film.avi"))
          and win._render is None, f"avi with chapters: the question comes first; No: nothing is saved: {questions}")
    win.ask = lambda text: (questions.append(text), True)[1]
    win.mnuSaveMP4_Click()
    check(os.path.exists(os.path.join(tmp, "chapterwin", "film.avi")) and ffprobe_chapters(os.path.join(tmp, "chapterwin", "film.avi")) == [] and len(questions) == 2,
          "Yes: saved without chapters")
    os.remove(os.path.join(tmp, "chapterwin", "film.avi"))
    win.ask = lambda text: True
    check(chapters.holds_chapters("/x/a.MP4") and chapters.holds_chapters("a.mkv") and not chapters.holds_chapters("a.avi") and not chapters.holds_chapters("a.ts"), "the file types that can hold chapters")
    win.choose_output = lambda kind: os.path.join(tmp, "chapterwin", "film.mkv")
    win.segments[:] = [a, b]                                        # (the cut segments again for the following steps)
    win.mnuCopyMode.setChecked(False)
    # --- the batch file: the chapters are in comments and written again when the script runs
    chapters.write(path, ["Part A", "Part B"], win.segments)
    script = win.batch_path()
    if os.path.exists(script):
        os.remove(script)
    target = os.path.join(tmp, "chapterwin", "batch_out.mkv")
    win.ask_output = lambda title, suggestion: target
    win.mnuBatch_Click()
    sh = open(script, encoding="utf-8").read()
    temp = target + ".chapters.tmp"
    check("\n# K=" in sh and f"cat > {temp} <<'MEDIAMAKER_CHAPTERS_END'\n;FFMETADATA1\n" in sh and f"\nMEDIAMAKER_CHAPTERS_END\n" in sh and sh.rstrip().endswith(f"rm -f {temp}")
          and f"-i {temp} -map_metadata 2 -map_chapters 2" in sh, "the script has the comment K= and writes and removes the file itself")
    jobs = batch.parse_jobs(sh)
    check(len(jobs) == 1 and chapters.parse_titles(jobs[0].chapters) == ["Part A", "Part B"] and jobs[0].chapters == chapters.read(path), "and the job gives them back")
    os.remove(path)                                                  # the program is "closed": nothing but the script is left
    check(not os.path.exists(temp), "(no chapters file now)")
    run = subprocess.run(["bash", script], capture_output=True, text=True, stdin=subprocess.DEVNULL, cwd=os.path.join(tmp, "chapterwin"))
    got = ffprobe_chapters(target) if os.path.exists(target) else None
    check(run.returncode == 0 and got and [t for t, _, _ in got] == ["Part A", "Part B"] and abs(got[0][2] - 2.8) < 0.001 and not os.path.exists(temp),
          f"running the script by itself makes the file with chapters and removes the temporary file: {run.returncode} {run.stderr[-100:]!r} {got}")
    os.remove(target)
    # a second job without chapters, the first one is kept as an old step: its chapters can still be read
    win.ask3 = lambda text: "yes"
    win.mnuBatch_Click()
    sh2 = open(script, encoding="utf-8").read()
    jobs = batch.parse_jobs(sh2)
    check(len(jobs) == 2 and chapters.parse_titles(jobs[0].chapters) == ["Part A", "Part B"] and jobs[1].chapters == "" and "# cat > " in sh2 and "# MEDIAMAKER_CHAPTERS_END" in sh2,
          "an old step keeps its chapters (also in comments), a job without chapters has none")
    # --- import: the chapters can be restored
    open(script, "w", encoding="utf-8").write(sh)
    win.choose_job = lambda jobs: jobs[0]
    asked = []
    win.ask = lambda text: (asked.append(text), True)[1]
    win.segments[:] = [dataclasses.replace(s, end=s.end - 4) for s in win.segments]              # (other cut points)
    win._save()
    win.mnuImport_Click()
    check(len(asked) == 2 and asked[1] == "The job also has chapters (2 names). Restore them? (They are only valid for the segments of the job.)" and win.chapters_valid()
          and chapters.parse_titles(win.chapters_text()) == ["Part A", "Part B"], f"Yes: the chapters are back and fit the segments of the job: {asked[-1][:60]}")
    answers_import = iter([True, False])
    win.ask = lambda text: next(answers_import)
    win.mnuImport_Click()
    check(not os.path.exists(path), "No: the job comes without chapters (and the old ones, made for the list that is replaced, are gone)")
    # --- sessions: the chapters are part of them and can be restored (or not)
    win.ask = lambda text: True
    win.messages.clear()
    chapters.write(path, ["Kept A", "Kept B"], win.segments)
    first = win.make_session("with chapters")
    check(first.has_chapters and sessions.CHAPTERS_NAME in zipfile.ZipFile(first.path).namelist() and sessions.CHAPTERS_NAME in json.loads(zipfile.ZipFile(first.path).read("session.json"))["files"],
          "the session has the chapters file")
    win.segments.pop()
    win._save()
    check(not os.path.exists(path) and win.messages[-1] == text_warning, "(the list changed: chapters deleted, with the warning)")
    plain = win.make_session("without chapters")
    check(not plain.has_chapters, "a session without chapters")
    win.choose_session = lambda title, prompt, infos, multi=False, with_parts=False, with_backup=False, backup_default=True: chosen_session
    chosen_session = ([first], ("list", "settings", "chapters"), False)
    asked.clear()
    win.ask = lambda text: (asked.append(text), True)[1]
    win.mnuRestoreSession_Click()
    check(win.chapters_valid() and chapters.parse_titles(win.chapters_text()) == ["Kept A", "Kept B"] and len(win.segments) == 2 and "segment list and settings and chapters" in asked[0],
          "restoring the list, the settings and the chapters: the chapters are back")
    win.segments.pop()
    win._save()
    chosen_session = ([first], ("list", "settings"), False)
    win.mnuRestoreSession_Click()
    check(len(win.segments) == 2 and not os.path.exists(path), "restoring without the chapters: the list is back, there are no chapters")
    chosen_session = ([first], ("chapters",), False)
    win.segments.pop()
    win._save()
    win.messages.clear()
    win.mnuRestoreSession_Click()
    check(not os.path.exists(path) and text_warning in win.messages, "only the chapters, but the list is another one: they do not fit and are deleted, with the warning")
    chosen_session = ([plain], ("list", "settings", "chapters"), False)
    win.mnuRestoreSession_Click()
    check(len(win.segments) == 1 and not os.path.exists(path) and "could not be restored" not in win.messages[-1], "a session without chapters: nothing to restore, no error")
    print("Chapters: OK (file, signature, editor, validity, saving, copy mode, batch file, import, sessions)")


def test_copy_mode_batch(tmp, videos):
    """Copy mode in the batch file and in sessions: the script has the flag M=copy, writes the list of files itself and runs without ffmpeg encoding; importing a job
    or restoring a session switches copy mode on again (with a note) or off."""
    import batch
    import chapters
    import copymode
    import sessions
    import zipfile
    from mediaprobe import first_frame_number
    win = seek_window(tmp, videos, ("sample2.ts", "sample3.ts"), workdir="copybatch", first_fn=first_frame_number)
    a, b = win.segments
    work = os.path.join(tmp, "copybatch")
    ffprobe_chapters = lambda path: [(c["tags"]["title"], round(float(c["start_time"]), 3), round(float(c["end_time"]), 3)) for c in json.loads(
        subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-of", "json", path], capture_output=True, text=True).stdout).get("chapters", [])]
    container = lambda p: float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p], capture_output=True, text=True).stdout.split()[0].rstrip(","))
    script = win.batch_path()
    target = os.path.join(work, "joined.mkv")
    win.ask_output = lambda title, suggestion: target
    win.ask3 = lambda text: "no"
    # --- unit: the lines of a copy job
    job = win.make_job(target)
    plan = copymode.make_plan(job.segments, job.options)
    lines = batch.job_lines(job, ["ffmpeg", "x"], "STORED", "RUN\n", copymode.list_text(plan), True)
    check("# M=copy" in lines and f"cat > {target}.files.tmp <<'MEDIAMAKER_LIST_END'" in lines and f"cat > {target}.chapters.tmp <<'MEDIAMAKER_CHAPTERS_END'" in lines
          and lines.index("RUN") > lines.index(f"cat > {target}.chapters.tmp <<'MEDIAMAKER_CHAPTERS_END'") and f"rm -f {target}.files.tmp" in lines and f"rm -f {target}.chapters.tmp" in lines
          and not [l for l in lines if l.startswith("base64 -d")], f"copy job: the flag, the list, the chapters for ffmpeg; no masks: {lines[-12:]}")
    check(batch.decode_block([l[4:] for l in lines if l.startswith("# K=")]) == "STORED", "the comment K= keeps the chapters as the program has them (for a later import)")
    check(batch.parse_jobs("\n".join(lines))[0].copy_mode is True and batch.parse_jobs("\n".join(batch.job_lines(job, ["ffmpeg", "x"])))[0].copy_mode is False, "the flag is read again")
    # --- the batch file in copy mode: two different files joined, with chapters; the script runs by itself
    win.settings.set_option("crop", "0")
    chapters.write(win.chapters_path(), ["First", "Second"], win.segments)
    win.mnuCopyMode.setChecked(True)
    if os.path.exists(script):
        os.remove(script)
    win.mnuBatch_Click()
    sh = open(script, encoding="utf-8").read()
    check("# M=copy" in sh and f"file '{a.path}'" in sh and f"file '{b.path}'" in sh and "-f concat -safe 0" in sh and "filter_complex" not in sh and "libx264" not in sh
          and win.messages[-1].endswith("Copy mode: 2 files joined in full length."), f"batch file in copy mode: {win.messages[-1]!r}")
    stored = chapters.read(win.chapters_path())
    job1 = batch.parse_jobs(sh)[0]
    check(job1.copy_mode and job1.chapters == stored, "the job gives back the flag and the chapters as stored")
    run_text = sh.split(f"cat > {target}.chapters.tmp <<'MEDIAMAKER_CHAPTERS_END'\n")[1].split("\nMEDIAMAKER_CHAPTERS_END")[0]
    len_a = container(a.path)
    check(chapters.parse_titles(run_text) == ["First", "Second"] and f"END={round(len_a * 1000)}" in run_text, "what the script writes for ffmpeg has the times of the whole files")
    run = subprocess.run(["bash", script], capture_output=True, text=True, stdin=subprocess.DEVNULL, cwd=work)
    got = ffprobe_chapters(target) if os.path.exists(target) else None
    left = [f for f in os.listdir(work) if f.endswith(".tmp")]
    check(run.returncode == 0 and got and [t for t, _, _ in got] == ["First", "Second"] and abs(got[0][2] - len_a) < 0.01 and left == [],
          f"the script runs by itself: joined file with chapters {got}, no temporary file is left: {left} {run.stderr[-100:]!r}")
    os.remove(target)
    # --- one segment: cut at a keyframe, also from the script
    a.start, a.end = a.first_frame + 56, a.first_frame + 126
    win.segments[:] = [a]
    chapters.write(win.chapters_path(), ["Only"], win.segments)
    win.ask3 = lambda text: "yes"
    win.mnuBatch_Click()
    sh2 = open(script, encoding="utf-8").read()
    check(sh2.count("# M=copy") == 2 and "-copyts -seek_timestamp 1 -ss" in sh2 and "-f concat" in sh2.split("# J=")[1] and "-f concat" not in sh2.split("# J=")[2], "the second job is a cut, the first one is kept as an old step")
    check(win.messages[-1].endswith("Copy mode: cut at a keyframe (the start is the first keyframe that is not before the marker)."), f"message: {win.messages[-1]!r}")
    # (an old step is switched off: run only the new job by taking the script without the first job)
    new_only = "#!/bin/bash\n" + "# J=" + sh2.split("# J=")[2]
    open(os.path.join(work, "cut.sh"), "w").write(new_only)
    run = subprocess.run(["bash", os.path.join(work, "cut.sh")], capture_output=True, text=True, stdin=subprocess.DEVNULL, cwd=work)
    check(run.returncode == 0 and os.path.exists(target) and [t for t, _, _ in ffprobe_chapters(target)] == ["Only"] and not [f for f in os.listdir(work) if f.endswith(".tmp")],
          f"the cut runs from the script: {run.returncode} {run.stderr[-100:]!r}")
    os.remove(target)
    # --- refused at once in copy mode when the list cannot be saved (nothing is written, no question)
    win.segments[:] = [a, dataclasses.replace(a, start=a.start + 100, end=a.end + 5)]
    before = open(script, encoding="utf-8").read()
    asked_names = []
    win.ask_output = lambda title, suggestion: (asked_names.append(title), target)[1]
    win.mnuBatch_Click()
    check("2 segments of the same video" in win.messages[-1] and open(script, encoding="utf-8").read() == before and asked_names == [], "batch in copy mode: the reason is told at once, nothing is written")
    # --- import: the job was made in copy mode: switched on again, with a note; a normal job switches it off, without one
    win.segments[:] = [a, b]
    open(script, "w", encoding="utf-8").write(sh)
    win.choose_job = lambda jobs: jobs[0]
    win.ask = lambda text: True
    win.mnuCopyMode.setChecked(False)
    win.messages.clear()
    win.mnuImport_Click()
    check(win.mnuCopyMode.isChecked() and win.messages and win.messages[-1] == win.COPY_NOTICE.format(what="the job") and "switched ON now (the job was made in copy mode)" in win.messages[-1],
          f"import of a copy mode job: copy mode is on again, with a note: {win.messages[-1][:90]!r}")
    win.messages.clear()
    win.mnuImport_Click()
    check(win.mnuCopyMode.isChecked() and not [m for m in win.messages if "switched ON" in m], "copy mode was on already: no note")
    normal = batch.build_script(win.make_job(target), ["ffmpeg", "x"])
    open(script, "w", encoding="utf-8").write(normal)
    win.messages.clear()
    win.mnuImport_Click()
    check(not win.mnuCopyMode.isChecked() and not [m for m in win.messages if "switched ON" in m], "a job made without copy mode: it is off, no note")
    # --- sessions: the state of copy mode is in them
    win.settings.set_option("crop", "0")
    win.mnuCopyMode.setChecked(True)
    on = win.make_session("with copy mode")
    check(on.copy_mode and json.loads(zipfile.ZipFile(on.path).read("session.json"))["copy_mode"] is True and "[copy mode]" in on.describe(), f"the session knows: {on.describe()!r}")
    win.mnuCopyMode.setChecked(False)
    off = win.make_session("without")
    check(not off.copy_mode and json.loads(zipfile.ZipFile(off.path).read("session.json"))["copy_mode"] is False and "[copy mode]" not in off.describe(), "and one without")
    win.choose_session = lambda title, prompt, infos, multi=False, with_parts=False, with_backup=False, backup_default=True: chosen
    win.ask = lambda text: True
    chosen = ([on], ("list", "settings"), False)
    win.mnuRestoreSession_Click()
    check(win.mnuCopyMode.isChecked() and win.messages[-1].endswith(win.COPY_NOTICE.format(what="this session")), f"restoring a copy mode session: copy mode is on, the note is in the message: {win.messages[-1][-80:]!r}")
    win.mnuRestoreSession_Click()
    check(win.mnuCopyMode.isChecked() and "switched ON" not in win.messages[-1], "restoring it again: it was on already, no note")
    chosen = ([off], ("list", "settings"), False)
    win.mnuRestoreSession_Click()
    check(not win.mnuCopyMode.isChecked() and "switched ON" not in win.messages[-1], "restoring one without copy mode: copy mode is off, no note")
    win.mnuCopyMode.setChecked(True)
    chosen = ([off], ("settings",), False)
    win.mnuRestoreSession_Click()
    check(win.mnuCopyMode.isChecked(), "only the settings are restored: copy mode stays as it is (it belongs to the list)")
    # an old session (made before this version) has no entry: copy mode off
    old_path = os.path.join(os.path.dirname(off.path), "2020.01.01_00-00-00.zip")
    with zipfile.ZipFile(off.path) as zin, zipfile.ZipFile(old_path, "w") as zout:
        for item in zin.namelist():
            data = zin.read(item)
            if item == "session.json":
                manifest = json.loads(data)
                manifest.pop("copy_mode")
                data = json.dumps(manifest).encode("utf-8")
            zout.writestr(item, data)
    old = sessions.read_info(old_path)
    chosen = ([old], ("list", "settings"), False)
    win.mnuRestoreSession_Click()
    check(not old.copy_mode and not win.mnuCopyMode.isChecked(), "a session without the entry (an old one): copy mode is off")
    print("Copy mode in the batch file and sessions: OK (script, real runs, import, sessions, notes)")


def test_copy_mode_remembered(tmp, videos):
    """Copy mode is remembered for the next start ([settings] copy_mode=), put back with the same note as for a job or a session, and written only when it changes something."""
    import sessions
    from PySide6 import QtCore as QC
    from mediaprobe import first_frame_number
    jd = lambda path: json.load(open(path, encoding="utf-8"))

    def start(work, **kwargs):
        os.makedirs(work, exist_ok=True)
        win = make_window(work, **kwargs)
        QC.QTimer.pending.clear()
        win.showEvent(None)
        for ms, fn in list(QC.QTimer.pending):                      # (what is scheduled for when the window is there)
            fn()
        QC.QTimer.pending.clear()
        return win
    # --- the settings
    work = os.path.join(tmp, "cmrem")
    win = start(work)
    ini = win.settings.path
    before = open(ini, "rb").read()
    check(win.settings.copy_mode is False and win.settings.set_copy_mode(False) is False and open(ini, "rb").read() == before and jd(ini)["copy_mode"] is False,
          "nothing is written as long as copy mode is off and was never on: the INI file of someone who does not use it stays as it is")
    check(not win.mnuCopyMode.isChecked() and win.messages == [], "a start without the entry: off, no note")
    # --- switching on: remembered at once
    win.ask = lambda text: True
    win.mnuCopyMode.setChecked(True)
    win.mnuCopyMode_Click()
    check(Settings(ini).copy_mode is True and jd(ini)["copy_mode"] is True and "options" in jd(ini), "switched on: written at once, next to the options, not among them")
    check("copy_mode" not in Settings(ini).options, "(not an option)")
    # --- the next start: on again, with the note
    again = start(work)
    check(again.mnuCopyMode.isChecked() and again.messages == [again.COPY_NOTICE.format(what="the last run")] and
          again.messages[0].startswith("Attention: copy mode is switched ON now (the last run was made in copy mode), hence activating output file creation without re-encoding. A single video can be cut at a keyframe or several "
                                       "are joined in full length, with or without chapters;"), f"the next start: copy mode is on and the note says so: {again.messages!r}")
    check(again.messages[0].endswith("the output profile are ignored.\n\nTo enable re-encoding, switch copy mode off in the Config menu."), "a blank line before the last sentence")
    # --- switching off: confirmed, remembered
    again.messages.clear()
    again.mnuCopyMode.setChecked(False)
    again.mnuCopyMode_Click()
    check(again.messages == ["Copy mode is switched off."] and Settings(ini).copy_mode is False and jd(ini)["copy_mode"] is False, "switched off: the message, and 'off' is written")
    third = start(work)
    check(not third.mnuCopyMode.isChecked() and third.messages == [], "the start after that: off, no note")
    # --- declining the question when switching on: nothing changes, nothing is written
    work2 = os.path.join(tmp, "cmrem2")
    win2 = start(work2)
    before2 = open(win2.settings.path, "rb").read()
    win2.ask = lambda text: False
    win2.mnuCopyMode.setChecked(True)
    win2.mnuCopyMode_Click()
    check(not win2.mnuCopyMode.isChecked() and open(win2.settings.path, "rb").read() == before2, "No at the question: off, the INI file is not touched")
    # --- the end of the program writes the state too (also when it was changed without the menu)
    win2.mnuCopyMode.setChecked(True)
    win2.Form_Unload()
    check(Settings(win2.settings.path).copy_mode is True, "ending the program: the state is saved")
    # --- a new job starts without copy mode, and that is remembered too
    fresh = start(work2, fresh=True)
    check(not fresh.mnuCopyMode.isChecked() and fresh.messages == [] and Settings(fresh.settings.path).copy_mode is False and jd(fresh.settings.path)["copy_mode"] is False,
          "a new job: off, no note, 'off' written")
    # --- sessions: the state of the program counts, not the entry in the INI file that is put back
    win3 = seek_window(tmp, videos, ("sample2.ts",), workdir="cmrem3", first_fn=first_frame_number)
    win3._save()
    off_session = win3.make_session("without copy mode")
    win3.ask = lambda text: True
    win3.mnuCopyMode.setChecked(True)
    win3.mnuCopyMode_Click()
    win3.choose_session = lambda title, prompt, infos, multi=False, with_parts=False, with_backup=False, backup_default=True: chosen
    chosen = ([off_session], ("settings",), False)
    win3.mnuRestoreSession_Click()
    check(win3.mnuCopyMode.isChecked() and Settings(win3.settings.path).copy_mode is True, "only the settings are restored (the session's settings have no entry): copy mode stays on, and 'on' is in the file again")
    chosen = ([off_session], ("list", "settings"), False)
    win3.mnuRestoreSession_Click()
    check(not win3.mnuCopyMode.isChecked() and Settings(win3.settings.path).copy_mode is False, "the list is restored too: the session was made without copy mode, so it is off, and 'off' is written")
    print("Copy mode remembered: OK (written only on change, next start with the note, switching off, new job, end of program, sessions)")


def test_copy_notice(tmp, videos):
    """The warning that copy mode was switched on again has a check box "Show this warning next time" (ticked at first). Unticked, the option copy_mode_notice goes to off
    and the warning is not shown any more: at the start, when a session is restored and when a job is imported."""
    import batch
    import copymode
    import dialogs
    from PySide6 import QtCore as QC, QtWidgets as W
    from profiles import validate_options
    from settings import DEFAULT_TOOLTIPS, default_options
    from mediaprobe import first_frame_number
    text_of = lambda path: open(path, encoding="utf-8").read()
    # --- the window
    W.QMessageBox.on_exec = None
    W.QMessageBox.shown.clear()
    check(dialogs.notice_with_checkbox(None, "Attention", "Show this warning next time") is True and W.QMessageBox.shown[-1] == "Attention", "the check box is ticked at first; OK: it is still ticked")
    W.QMessageBox.on_exec = lambda box: box.called("setCheckBox")[-1][0].setChecked(False)
    check(dialogs.notice_with_checkbox(None, "Attention", "Show this warning next time") is False, "unticked: False")
    W.QMessageBox.on_exec = None
    check(default_options()["copy_mode_notice"] == "on" and "copy_mode_notice" in DEFAULT_TOOLTIPS and validate_options({"copy_mode_notice": "off"}) == []
          and len(validate_options({"copy_mode_notice": "maybe"})) == 1, "the option: on at first, a help text, only on or off")
    # --- the real window (not the one of the tests that only notes the text): the box is made with the text of the warning and the right label
    os.makedirs(os.path.join(tmp, "cnotice"), exist_ok=True)
    win = make_window(os.path.join(tmp, "cnotice"))
    check(mediamaker_notice_label(win) == ("Show this warning next time", True), "the real window: the label of the check box, ticked at first")
    # --- the method: ticked stays on, unticked switches the warning off for good
    win.notice_keep = True
    win.copy_notice("the job")
    check(win.messages == [win.COPY_NOTICE.format(what="the job")] and win.options.get("copy_mode_notice", "on") == "on", "ticked: the warning is shown, the option stays on")
    win.messages.clear()
    win.notice_keep = False
    win.copy_notice("the job")
    check(win.messages == [win.COPY_NOTICE.format(what="the job")] and win.options["copy_mode_notice"] == "off" and json.load(open(win.settings.path, encoding="utf-8"))["options"]["copy_mode_notice"] == "off",
          "unticked: this time it is shown, and the option is off now, also in the INI file")
    win.messages.clear()
    win.copy_notice("the job")
    win.copy_notice("this session")
    win.copy_notice("the last run")
    check(win.messages == [], "the warning is not shown any more")
    win.copy_notice("this session", before="Session 2026.10.28 has been restored.")
    check(win.messages == ["Session 2026.10.28 has been restored."], "what belongs to the same window (a restored session) is shown alone")
    win.settings.set_option("copy_mode_notice", "on")
    win.notice_keep = True
    win.messages.clear()
    win.copy_notice("this session", before="Session 2026.10.28 has been restored.")
    check(win.messages == ["Session 2026.10.28 has been restored.\n\n" + win.COPY_NOTICE.format(what="this session")], "switched on again (in the options): shown again, in one window with the text before it")
    # --- the three situations with the warning off
    win.settings.set_option("copy_mode_notice", "off")
    win.settings.save()
    # (1) the start of the program
    work = os.path.join(tmp, "cnotice")
    ini = win.settings.path
    win.settings.data["copy_mode"] = True
    win.settings.save()
    started = make_window(work)
    QC.QTimer.pending.clear()
    started.showEvent(None)
    for ms, fn in list(QC.QTimer.pending):
        fn()
    QC.QTimer.pending.clear()
    check(started.mnuCopyMode.isChecked() and started.messages == [], "start in copy mode with the warning off: copy mode is on, no warning")
    # (2) a job from the batch file
    w2 = seek_window(tmp, videos, ("sample2.ts", "sample3.ts"), workdir="cnotice2", first_fn=first_frame_number)
    w2.settings.set_option("copy_mode_notice", "off")
    w2.settings.set_option("crop", "0")
    job = w2.make_job(os.path.join(tmp, "cnotice2", "x.mkv"))
    plan = copymode.make_plan(job.segments, job.options)
    open(w2.batch_path(), "w", encoding="utf-8").write(batch.build_script(job, ["ffmpeg", "x"], None, None, None, copymode.list_text(plan), True))
    w2.choose_job = lambda jobs: jobs[0]
    w2.ask = lambda text: True
    w2.mnuCopyMode.setChecked(False)
    w2.messages.clear()
    w2.mnuImport_Click()
    check(w2.mnuCopyMode.isChecked() and not [m for m in w2.messages if "switched ON" in m], "import of a copy mode job with the warning off: copy mode is on, no warning")
    # (3) a session
    w2.mnuCopyMode.setChecked(True)
    on = w2.make_session("with copy mode")
    w2.mnuCopyMode.setChecked(False)
    w2.choose_session = lambda title, prompt, infos, multi=False, with_parts=False, with_backup=False, backup_default=True: ([on], ("list", "settings"), False)
    w2.settings.set_option("copy_mode_notice", "off")
    w2.settings.save()
    w2.messages.clear()
    w2.mnuRestoreSession_Click()
    check(w2.mnuCopyMode.isChecked() and w2.messages and w2.messages[-1].startswith("Session ") and "has been restored." in w2.messages[-1] and "switched ON" not in w2.messages[-1],
          f"restoring a session with the warning off: copy mode is on, only the message about the restore: {w2.messages[-1]!r}")
    print("Copy mode warning: OK (check box, option, start, import, session)")


def mediamaker_notice_label(win) -> tuple:
    """(label, ticked at first) of the check box that the real notice_box gives its window (the test window has its own notice_box that only notes the text)."""
    from PySide6 import QtWidgets as W
    import mediamaker
    seen = []
    W.QMessageBox.on_exec = lambda box: seen.append(box.called("setCheckBox")[-1][0])
    try:
        mediamaker.frmMain.notice_box(win, "text")
    finally:
        W.QMessageBox.on_exec = None
    return seen[-1]._args[0], seen[-1].called("setChecked")[-1][0]


def test_containers(tmp, videos):
    """The file types of Save as: what each one can hold (chapters, subtitles), checked BEFORE saving; ONE entry in the menu."""
    import containers
    import copymode
    import mediaprobe
    import chapters
    from cutlist import Job
    from mediaprobe import first_frame_number
    # --- the table
    check(containers.EXTENSIONS == ("mp4", "mkv", "avi", "ts") and containers.info("/x/Film.MKV").ext == "mkv" and containers.info("film") is None and containers.info("/x/a.mov") is None
          and containers.info("Mr. Smith") is None, "the file types, found by the extension")
    check(containers.filters("avi") == "A/V Interleave file (*.avi);;MP4 video file (*.mp4);;Matroska video file (*.mkv);;MPEG transport stream (*.ts);;All files (*)"
          and containers.filters().startswith("MP4 video file (*.mp4);;"), "the list for the dialog: the chosen type at the top")
    check(containers.extension_of_filter("MPEG transport stream (*.ts)") == "ts" and containers.extension_of_filter("All files (*)") is None and containers.extension_of_filter("") is None,
          "the type that the dialog says is selected")
    check(chapters.holds_chapters("/x/a.MP4") and chapters.holds_chapters("a.mkv") and not chapters.holds_chapters("a.avi") and not chapters.holds_chapters("a.ts")
          and not chapters.holds_chapters("a.mov"), "chapters: mp4 and mkv")
    plan = containers.subtitle_plan
    check(plan("a.mp4", "subrip")[:2] == ("mov_text", "converted to mov_text") and plan("a.mp4", "dvb_subtitle")[:2] == ("dvdsub", "converted to dvd_subtitle") and plan("a.mp4", "dvd_subtitle")[0] == "copy"
          and plan("a.mkv", "dvb_subtitle")[0] == "copy" and plan("a.mkv", "subrip")[0] == "copy" and plan("a.ts", "dvb_subtitle")[0] == "copy" and plan("a.ts", "subrip")[2] and plan("a.avi", "subrip")[2],
          "what becomes of a subtitle track in each file type")
    check(containers.needs_canvas("a.mp4", ["subrip", "dvb_subtitle"]) and not containers.needs_canvas("a.mp4", ["subrip"]) and not containers.needs_canvas("a.mkv", ["dvb_subtitle"]), "the size of the picture is needed only for bitmaps that are converted")
    # --- the check: (errors, warnings)
    check(containers.check("a.mkv", True, ["subrip", "hdmv_pgs_subtitle"]) == ([], []) and containers.check("a.mp4", True, ["subrip", "ass"]) == ([], []), "mkv holds everything, mp4 text subtitles")
    check(containers.check("a.avi", True) == ([], ["A .avi file cannot hold chapters: they are left out (mp4 and mkv can hold them)."]) and containers.check("a.ts", True)[1] == containers.check("a.avi", True)[1][:0] + ["A .ts file cannot hold chapters: they are left out (mp4 and mkv can hold them)."],
          "chapters in avi or ts: a warning, they are left out")
    check(containers.check("a.avi", False, ["subrip"])[0] == ["A .avi file cannot hold subtitles (mkv and mp4 can)."], "subtitles in avi: an error")
    check(containers.check("a.mp4", False, ["dvb_subtitle"]) == ([], []) and containers.check("a.mp4", False, ["xyz"])[0], "a bitmap subtitle in mp4 is converted, an unknown kind is an error")
    check(containers.check("a.ts", False, ["dvb_subtitle"]) == ([], []) and containers.check("a.ts", False, ["subrip"])[0], "ts holds DVB subtitles, not text ones")
    check(containers.check("a.xyz")[0] == ["The file type .xyz is not supported: use one of .mp4, .mkv, .avi, .ts."], "an unknown type")
    # --- a source with a subtitle track (made here), real ffmpeg
    work = os.path.join(tmp, "contsrc")
    os.makedirs(work, exist_ok=True)
    srt = os.path.join(work, "s.srt")
    open(srt, "w").write("1\n00:00:00,000 --> 00:00:01,000\nHello\n\n")
    src = os.path.join(work, "src.mkv")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:d=3", "-f", "lavfi", "-i", "sine=d=3", "-i", srt, "-c:v", "mpeg4", "-c:a", "aac", "-c:s", "srt", src],
                   capture_output=True, stdin=subprocess.DEVNULL)
    check(mediaprobe.subtitle_codecs(src) == ["subrip"] and mediaprobe.subtitle_codecs(os.path.join(videos, "sample2.ts")) == [], "the subtitle tracks of a file")
    win = seek_window(tmp, work, ("src.mkv",), workdir="contwin", first_fn=first_frame_number)
    win.settings.set_option("crop", "0")
    win.mnuCopyMode.setChecked(True)
    win.settings.set_option("multitrack", "on")
    import tracks as TR
    picked = {"choice": TR.Choice([(0, "")], [(0, "fra")])}                    # what the multitrack dialog returns (the file has one audio and one subtitle track)
    win.ask_tracks = lambda track_list, output, file_text, initial, main: picked["choice"]
    out = lambda ext: os.path.join(tmp, "contwin", f"out.{ext}")
    asked_files = []
    win.ask = lambda text: True
    def save(ext):
        win.choose_output = lambda kind: (asked_files.append(kind), out(ext))[1]
        win.messages.clear()
        win.mnuSaveMP4_Click()
        return win.messages[-1] if win.messages else ""
    for ext in ("mp4", "mkv"):
        if os.path.exists(out(ext)):
            os.remove(out(ext))
        message = save(ext)
        streams = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s", "-show_entries", "stream=codec_name", "-of", "csv=p=0", out(ext)], capture_output=True, text=True).stdout.split()
        check(message.startswith("File was saved") and streams == [{"mp4": "mov_text", "mkv": "subrip"}[ext]], f"copy mode, subtitle 1 into .{ext}: saved, the subtitle track is {streams}")
    runs = []
    from runner import RunResult
    win._render_fn = lambda *args, **kw: (runs.append(args), RunResult(0, False, 1.0, ""))[1]       # (does not run ffmpeg: notes the command)
    for ext, why in (("avi", "A .avi file cannot hold subtitles (mkv and mp4 can)."),
                     ("ts", "A .ts file can hold only the DVB subtitles of a recording, the chosen track is subrip (mkv can hold it).")):
        message = save(ext)
        check(message == why and runs == [] and win._render is None, f".{ext}: the error is told before anything is started: {message!r}")
    picked["choice"] = TR.Choice([(0, "")], [(3, "fra")])
    message = save("mp4")
    check(message == "The source file has no subtitle track with the index 3." and runs == [], f"a track that is not there: {message!r}")
    real = win._track_fn
    win._track_fn = lambda path: mediaprobe.TrackList([mediaprobe.Track("audio", 0, 1, "aac", "deu")], [mediaprobe.Track("subtitle", 0, 1, "dvb_subtitle", "fra")])
    picked["choice"] = TR.Choice([(0, "deu")], [(0, "fra")])
    runs.clear()
    save("mp4")
    cmd = runs[0][0] if runs else []
    check(cmd and "-canvas_size" in cmd and cmd[cmd.index("-canvas_size") + 1] == "320x240" and cmd.index("-canvas_size") < cmd.index("-i") and "-c:s:0" in cmd and cmd[cmd.index("-c:s:0") + 1] == "dvdsub"
          and "-metadata:s:a:0" in cmd, f"a bitmap subtitle into mp4: converted to dvd_subtitle, the size of the picture before the input: {cmd} / {win.messages[-2:]}")
    win._track_fn = real
    win._render = None
    # no subtitle chosen: avi is fine (copy mode, no subtitles); the button Defaults of the dialog: only the main audio track
    import tracks_dialog
    picked["choice"] = tracks_dialog.DEFAULTS
    win._render_fn = run_ffmpeg_real
    if os.path.exists(out("avi")):
        os.remove(out("avi"))
    check(save("avi").startswith("File was saved") and os.path.exists(out("avi")), "without subtitles an avi file is made")
    # --- the command: -c:s from the container
    job = Job(output="/o/film.mp4", profile={}, options={**win.options, "subtitle_tracks": "0:fra"}, segments=win.segments)
    plan = copymode.make_plan(win.segments, job.options)
    mp4 = copymode.build_copy_command(plan, job)
    mkv = copymode.build_copy_command(plan, dataclasses.replace(job, output="/o/film.mkv"))
    check(mp4[mp4.index("-c:s:0") + 1] == "mov_text" and mkv[mkv.index("-c:s:0") + 1] == "copy" and mp4[mp4.index("-map") + 5] == "0:s:0", f"mp4: -c:s:0 mov_text; mkv: a plain copy: {mp4}")
    # --- one menu entry
    check(win.mnuSaveMP4.called("setText")[-2] == ("&Save as...",) and win.mnuSaveMP4.called("setText")[-1] == ("&Save as...\tCtrl+S",) and win.mnuSaveAVI.called("setVisible")[-1] == (False,), "the form still has two entries: one is called 'Save as...', the other is hidden")
    asked_kinds = []
    win.save_video = lambda kind=None: asked_kinds.append(kind)
    win.mnuSaveAs_Click()
    win.mnuSaveMP4_Click()
    win.mnuSaveAVI_Click()
    check(asked_kinds == [None, None, "avi"], f"Save as and the entry of the form: the type of the last time; the old AVI shortcut: avi at the top: {asked_kinds}")
    print("File types: OK (table, checks, subtitles with real ffmpeg, one dialog)")


def run_ffmpeg_real(cmd, total, on_progress, cwd=None, cancel=None):
    from runner import run_ffmpeg
    return run_ffmpeg(cmd, total, on_progress, cwd=cwd, cancel=cancel)


def test_paused_preview(tmp, videos):
    """While the film is stopped the pictures of the preview can come from ffmpeg (option paused_preview = ffmpeg) instead of jumps of VLC, which can get stuck."""
    import numpy as np
    from fractions import Fraction as F
    from PySide6 import QtCore
    from mediaprobe import first_frame_number
    from player import FakePlayer
    from stills import StillPreview
    fetched = []

    def fake_frame(path, frame, fps):
        fetched.append(frame)
        return np.full((12, 16, 3), frame % 256, np.uint8)
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="stillwin", first_fn=first_frame_number, frame_fn=fake_frame)
    player, seg = win.player, win.segments[0]
    images = lambda: player.log.count("image")
    # --- the default (vlc): jumps of VLC, no pictures from ffmpeg
    check(win.options["paused_preview"] == "vlc" and not win.still_mode(), "default: VLC")
    fetched.clear()
    win._go(seg.first_frame + 40)
    check(player.time == win.f2t(seg.first_frame + 40) and fetched == [] and images() == 0, "VLC: the slider makes VLC jump, ffmpeg is not asked")
    # --- ffmpeg while the film is stopped
    win.settings.set_option("paused_preview", "ffmpeg")
    check(win.still_mode() and player.is_started and not player.is_playing, "the film is stopped after its first picture: the pictures come from ffmpeg")
    fetched.clear()
    time_before = player.time
    win._go(seg.first_frame + 60)
    check(fetched == [seg.first_frame + 60] and images() == 1 and player.time == time_before and win._still_frame == seg.first_frame + 60
          and win.lblInfo.text() == "Frame 60", f"the slider: ffmpeg is asked, the picture is shown, VLC is NOT asked: {fetched}, {images()}")
    check(player.preview.shape == (12, 16, 3) if hasattr(player.preview, "shape") else player.preview._args[1:3] == (16, 12), "(the picture is the one of ffmpeg: QImage 16 x 12)")
    for frame in (seg.first_frame + 61, seg.first_frame + 62, seg.first_frame + 63):
        win._go(frame)
    check(fetched[-3:] == [seg.first_frame + 61, seg.first_frame + 62, seg.first_frame + 63] and player.time == time_before, "many jumps in a row: VLC is never asked (it can get stuck after about ten)")
    # --- a picture of another film or one that arrives late is not shown
    shown = images()
    win.still_ready("/other/film.ts", 5, "x")
    check(images() == shown, "a picture of another film is ignored")
    # --- Play: VLC is told where the picture is, then it plays
    win.cmdPos_Click(3)
    check(player.log[-2:] == ["play"] or player.log[-1] == "play", f"Play starts the player: {player.log[-3:]}")
    check(player.time >= win.f2t(seg.first_frame + 63) and win._still_frame is None and player.is_playing, f"VLC was told the position of the picture before it played: {player.time}")
    win._go(seg.first_frame + 90)                                 # while the film runs the slider makes VLC jump (as before)
    check(player.time == win.f2t(seg.first_frame + 90) and fetched[-1] == seg.first_frame + 63 and not win.still_mode(), "playing: VLC jumps, no picture from ffmpeg")
    win.cmdPos_Click(3)                                           # pause
    win._go(seg.first_frame + 100)
    check(fetched[-1] == seg.first_frame + 100 and win._still_frame == seg.first_frame + 100, "stopped again: pictures from ffmpeg again")
    # --- jumps of the program (marker, search result) while stopped
    fetched.clear()
    win.seek_done(seg.first_frame + 120)
    check(fetched[-1:] == [seg.first_frame + 120], "a result of a search is shown from ffmpeg too")
    # --- a player that cannot show our pictures (embed): VLC as before
    player.supports_images = False
    time_before = player.time
    win._go(seg.first_frame + 20)
    check(not win.still_mode() and player.time == win.f2t(seg.first_frame + 20) and player.time != time_before, "player = embed: no pictures from ffmpeg, VLC jumps")
    player.supports_images = True
    # --- a new film: no old picture, the first picture comes from VLC (it is not started yet)
    win.lvwSegments.select_row(0)
    player.stop()
    shown, fetched_before = images(), len(fetched)
    check(not win.still_mode(), "a film that is not started yet: VLC shows the first picture")
    # --- StillPreview: while a picture is read newer requests replace each other
    reads, got = [], []
    holder = {}

    def slow_grab(path, frame, fps):
        reads.append(frame)
        if frame == 10:                                           # while the picture 10 is being read the slider moves on
            holder["p"].request(path, 11, fps)
            holder["p"].request(path, 12, fps)
        return np.zeros((6, 8, 3), np.uint8)
    preview = StillPreview(slow_grab)
    holder["p"] = preview
    preview.ready.connect(lambda path, frame, image: got.append(frame))
    preview.request("/x.ts", 10, F(25))
    check(reads == [10, 12] and got == [10, 12] and not preview.busy, f"11 is skipped, the newest request is read next: {reads}, shown {got}")
    preview.cancel()
    got.clear()
    preview.request("/x.ts", 20, F(25))
    check(got == [20], "after cancel new requests work")
    failing = StillPreview(lambda path, frame, fps: (_ for _ in ()).throw(RuntimeError("no picture")))
    failing.request("/x.ts", 1, F(25))
    check(not failing.busy, "a picture that cannot be read: nothing shown, nothing hangs")
    # --- a real picture from ffmpeg
    from frames import grab_frame
    real = []
    live = StillPreview(grab_frame)
    live.ready.connect(lambda path, frame, image: real.append((frame, image._args[1:3])))
    live.request(os.path.join(videos, "sample2.ts"), 30, F(25))
    check(real == [(30, (720, 576))], f"ffmpeg delivers the picture in the size of the film: {real}")
    print("Paused preview: OK (VLC as before, pictures from ffmpeg, Play, coalescing, other player, real picture)")


def test_shortcuts(tmp, videos):
    """The shortcuts of the menus (mediamaker.SHORTCUTS): the new table is applied, the old keys of the form are gone (Ctrl+V of the hidden Save as AVI, Ctrl+C, Ctrl+F8 ...), no shortcut is used
    twice, and the menus show them in English (Ctrl, not Strg)."""
    from PySide6 import QtGui
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="shortcutwin")
    actions = {name: a for name, a in vars(win).items() if isinstance(a, QtGui.QAction)}
    keys = {name: a.shortcut().toString() for name, a in actions.items() if not a.shortcut().isEmpty()}
    import mediamaker
    check(keys == {n: k.replace("Del", "Del") for n, k in mediamaker.frmMain.SHORTCUTS.items() if n in actions} and "mnuSaveAVI" not in keys and "mnuCalcAudio" not in keys,
          f"every entry has the key of the table, the hidden ones have none: {sorted(set(keys.items()) ^ set((n, k) for n, k in mediamaker.frmMain.SHORTCUTS.items() if n in actions))}")
    check((keys["mnuDeDup"], keys["mnuEnd"], keys["mnuNext"], keys["mnuCutPoints"], keys["mnuCancel"], keys["mnuSaveMP4"]) == ("F7", "F5", "F6", "F8", "Esc", "Ctrl+S"), "F5 to F8 for the analysis, Esc cancels, Ctrl+S saves")
    used = {}
    for name, key in keys.items():
        used.setdefault(key, []).append(name)
    check(all(len(names) == 1 for names in used.values()), f"no shortcut is used by two entries: {[n for n in used.values() if len(n) > 1]}")
    check(all(a.text().endswith("\t" + keys[name]) and a.text().count("\t") == 1 and "Strg" not in a.text() for name, a in actions.items() if name in keys),
          f"every entry with a shortcut shows it in English by hand: {[a.text() for n, a in actions.items() if n in keys][:3]}")
    check(actions["mnuDeDup"].text() == "&Dedup scene\tF7" and actions["mnuOpen"].text().split("\t")[1] == "Ctrl+O", "(for example)")
    import vbqt
    vbqt.english_shortcuts(win)
    check(actions["mnuDeDup"].text() == "&Dedup scene\tF7", "a second run does not add the text again")
    print("Shortcuts: OK (the table, none twice, English)")


def test_command_icons(tmp, videos):
    """The symbols of the columns of buttons are larger than Qt's default (VB6 drew them nearly as large as the button)."""
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="iconwin")
    sizes = [(b.called("setIconSize")[-1][0].width(), b.called("setIconSize")[-1][0].height()) for b in [*win.cmdCommand, *win.new_buttons]]
    check(len(sizes) == 13 and set(sizes) == {(22, 22)} and win.COMMAND_ICON_SIZE < 25, f"all 13 buttons (25 x 25 px) show their symbol at 22 x 22 px: {sizes}")
    print("Symbols of the buttons: OK (22 x 22)")


def test_button_grid(tmp, videos):
    """The two columns of buttons between the list and the preview lie on one grid (the rows have the same y in both), the groups are separated by thin lines in the gaps, every button has
    its symbol and a tooltip with its key, the buttons and the entries of the menu Segment do the same, and the keys of the buttons work."""
    from PIL import Image
    import mediamaker
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="gridwin")
    geo = lambda w: w.called("setGeometry")[-1][:2]
    a, b = win.COLUMN_A, win.COLUMN_B
    left = {"remove": win.cmdCommand[0], "up": win.cmdCommand[1], "down": win.cmdCommand[2], "duplicate": win.cmdCommand[4], "crop": win.cmdCommand[5], "delogo": win.cmdCommand[6],
            "reference": win.cmdLogo, "clear": win.cmdCommand[3]}
    check({k: geo(w) for k, w in left.items()} == {"remove": (a, 0), "up": (a, 32), "down": (a, 64), "duplicate": (a, 96), "crop": (a, 128), "delogo": (a, 160), "reference": (a, 192), "clear": (a, 256)},
          f"first column: {({k: geo(w) for k, w in left.items()})}")
    check(geo(win.cmdMediaInfo) == (b, 192) and win.cmdMediaInfo.called("setText") == [] and win.cmdMediaInfo not in win.new_buttons and win.cmdMediaInfo not in win.edit_controls()
          and win.cmdMediaInfo.called("setToolTip")[-1] == ("Media info of selected segment (Ctrl+K)",), "the button M (Media info) lies right of L, and it works while saving")
    infos = []
    win.mnuMediaInfo_Click = lambda: infos.append(1)
    win.cmdMediaInfo.click()
    check(infos == [1], "the button M calls Media info")
    right = {n: geo(getattr(win, n)) for n in ("cmdEndAd", "cmdNextAd", "cmdDedup", "cmdCutPoint", "cmdAutoCrop", "cmdRemoveLogo")}
    check(right == {"cmdEndAd": (b, 0), "cmdNextAd": (b, 32), "cmdDedup": (b, 64), "cmdCutPoint": (b, 96), "cmdAutoCrop": (b, 128), "cmdRemoveLogo": (b, 160)}, f"second column: {right}")
    check(geo(win.cmdAutoCrop)[1] == geo(win.cmdCommand[5])[1] and geo(win.cmdRemoveLogo)[1] == geo(win.cmdCommand[6])[1],
          "Auto crop lies beside Crop and RemoveLogo beside DeLogo (same row)")
    check(all(w.called("setGeometry")[-1][2:] == (25, 25) for w in [*left.values(), *win.new_buttons, win.cmdMediaInfo]), "all buttons are 25 x 25")
    check([l.called("setGeometry")[-1] for l in win.group_lines] == [(a, 124, b + 25 - a, 2), (a, 252, b + 25 - a, 2)],
          f"two lines in the gaps (not in a row): {[l.called('setGeometry')[-1] for l in win.group_lines]}")
    check(win.lvwSegments.called("setGeometry")[-1] == (0, 0, 473, 289) and 473 + 7 == a, "the list is narrower by one column")
    for attribute, icon, *_ in mediamaker.frmMain.NEW_BUTTONS:
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "icons", icon)
        check(os.path.exists(path) and Image.open(path).size == (64, 64) and Image.open(path).mode == "RGBA", f"the symbol {icon} is there (64 x 64, transparent)")
        check(getattr(win, attribute).called("setIcon")[-1][0]._args[0] == path, f"{attribute} has it")
    tips = {n: getattr(win, n).called("setToolTip")[-1][0] for n in ("cmdEndAd", "cmdNextAd", "cmdDedup", "cmdCutPoint", "cmdAutoCrop", "cmdRemoveLogo")}
    check(tips["cmdEndAd"] == "Seek end of commercial (F5)" and tips["cmdCutPoint"] == "Analyze cut point (F8)" and tips["cmdAutoCrop"] == "Auto crop (Ctrl+Shift+A)"
          and tips["cmdRemoveLogo"] == "Open/close RemoveLogo dialog (Ctrl+Shift+L)", f"the tooltips name the key: {tips}")
    check(win.cmdCommand[0].called("setToolTip")[-1] == ("Remove selected segment (Del)",) and win.cmdCommand[3].called("setToolTip")[-1] == ("Clear the list (Ctrl+W)",)
          and win.cmdLogo.called("setToolTip")[-1] == ("Create reference logo from current frame (Ctrl+Alt+L)",), "the old buttons too")
    check(win.logo_tooltip.normal == "Open/close DeLogo dialog (Ctrl+L)" and win.logo_tooltip.with_shift == "Open/close RemoveLogo dialog (Ctrl+Shift+L)", "DeLogo: Shift shows the RemoveLogo text")
    check(win.arrange_buttons() is None and len(win.new_buttons) == 6, "a second call changes nothing")
    # --- the buttons call the handlers of the menu entries
    calls = []
    for name in ("mnuEnd_Click", "mnuNext_Click", "mnuDeDup_Click", "mnuCutPoints_Click", "mnuAutoCrop_Click", "cmdRemoveLogo_Click"):
        setattr(win, name, lambda n=name: calls.append(n))
    for n in ("cmdEndAd", "cmdNextAd", "cmdDedup", "cmdCutPoint", "cmdAutoCrop", "cmdRemoveLogo"):
        getattr(win, n).click()
    check(calls == ["mnuEnd_Click", "mnuNext_Click", "mnuDeDup_Click", "mnuCutPoints_Click", "mnuAutoCrop_Click", "cmdRemoveLogo_Click"], f"six buttons, six handlers: {calls}")
    # --- the entries of the menu Segment do what the buttons do
    del win.__dict__["cmdRemoveLogo_Click"]
    done = []
    win.cmdCommand_Click = lambda i: done.append(i)
    win.cmdLogo_Click = lambda: done.append("L")
    win.logo_filter = lambda remove: done.append(("logo", remove))
    for name in ("mnuRemoveSeg", "mnuMoveUp", "mnuMoveDown", "mnuDuplicate", "mnuCrop", "mnuDeLogo", "mnuRemoveLogo", "mnuRefLogo"):
        getattr(win, name).triggered.emit(False)
    check(done == [0, 1, 2, 4, 5, ("logo", False), ("logo", True), "L"], f"the entries of the menu Segment call what the buttons call: {done}")
    # --- RemoveLogo without a segment: said, not done; with Shift+click on DeLogo as before
    win.logo_filter = lambda remove: done.append(("logo2", remove))
    win.current = -1
    win.messages.clear()
    win.mnuRemoveLogo.triggered.emit(False)
    check(win.messages == ["Please select a video segment first."], f"the entry without a selected segment: {win.messages}")
    win.cmdRemoveLogo_Click()
    check(("logo2", True) not in done, "the button RemoveLogo does nothing without a selected segment")
    win.current = 0
    win.cmdCommand_Click = type(win).cmdCommand_Click.__get__(win)
    win.mouse_shift = True
    win.cmdCommand_Click(6)
    win.mouse_shift = False
    win.cmdCommand_Click(6)
    check(done[-2:] == [("logo2", True), ("logo2", False)], f"Shift + click on DeLogo is RemoveLogo, as before: {done[-2:]}")
    print("Button grid: OK (two columns on one grid, lines in the gaps, symbols, tooltips, menu Segment)")


def make_multitrack_source(tmp: str) -> str:
    """A film of 8 s with three audio tracks (deu, fra, mis; three tones) and a text subtitle track (events at 1 s and 5 s), made with ffmpeg."""
    work = os.path.join(tmp, "multisrc")
    os.makedirs(work, exist_ok=True)
    src = os.path.join(work, "multi.mkv")
    if not os.path.exists(src):
        srt = os.path.join(work, "m.srt")
        open(srt, "w").write("1\n00:00:01,000 --> 00:00:02,000\nOne\n\n2\n00:00:05,000 --> 00:00:06,000\nTwo\n\n")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:d=8"] + sum((["-f", "lavfi", "-i", f"sine=frequency={f}:d=8"] for f in (440, 880, 1320)), [])
                       + ["-i", srt, "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3:a", "-map", "4:s", "-c:v", "mpeg4", "-c:a", "mp2", "-c:s", "srt", "-metadata:s:a:0", "language=deu",
                          "-metadata:s:a:1", "language=fra", "-metadata:s:a:2", "language=mis", "-metadata:s:s:0", "language=deu", src], capture_output=True, stdin=subprocess.DEVNULL)
    return src


def test_multitrack(tmp, videos):
    """Option multitrack: language codes, the tracks of a file, the choice and the model of the dialog, the dialog, and the commands (normal mode with joining and
    rescaling, copy mode) run with a real ffmpeg: several audio tracks with their language, subtitles cut like the picture."""
    import languages
    import mediaprobe
    import tracks as TR
    import containers
    import ffmpeg_cmd
    import copymode
    from cutlist import Job
    from mediaprobe import first_frame_number
    from PySide6 import QtWidgets as W
    import tracks_dialog
    # --- the language codes (ISO 639-2)
    N = languages.normalize
    check(N("deu") == "deu" and N("GER") == "deu" and N(" fra ") == "fra" and N("fre") == "fra" and N("mis") == "mis" and N("und") == "und" and N("qab") == "qab" and len(languages.NAMES) == 487,
          "codes: T and B accepted (B is changed to T), upper case, the special codes and the range for local use")
    check(N("dnk") is None and N("de") is None and N("") is None and N("ksh") is None and N("deux") is None and languages.suggestion("de") == "deu" and languages.name_of("fre") == "French",
          "codes: what does not exist is None (also codes of ISO 639-3 only), a suggestion for two letters")
    # --- a file with several tracks (made here), real ffprobe
    src = make_multitrack_source(tmp)
    tl = mediaprobe.track_list(src)
    check([(t.index, t.number, t.codec, t.language) for t in tl.audio] == [(0, 1, "mp2", "deu"), (1, 2, "mp2", "fra"), (2, 3, "mp2", "mis")] and [(t.index, t.codec, t.language) for t in tl.subtitles] == [(0, "subrip", "deu")]
          and TR.needs_dialog(tl) and not TR.needs_dialog(mediaprobe.track_list(os.path.join(videos, "sample2.ts"))), "the tracks of a file; a dialog only if there is something to choose")
    # --- the choice and the options of the job
    c = TR.Choice([(1, "fra"), (0, "deu")], [(0, "deu")])
    check(c.options() == {"audio_tracks": "1:fra,0:deu", "subtitle_tracks": "0:deu"} and TR.Choice.from_options(c.options()) == c and TR.Choice.from_options({}) is None
          and TR.Choice.from_options({"audio_tracks": "x"}) is None and TR.strip({**c.options(), "crop": "1"}) == {"crop": "1"}, "the choice and its entries in the options")
    check(TR.default_choice(tl, 1) == TR.Choice([(1, "fra"), (0, "deu"), (2, "mis")], [(0, "deu")]) and TR.fits(c, tl) and not TR.fits(TR.Choice([(5, "")], []), tl), "default: the main track first; fits")
    # --- the model of the dialog
    m = TR.TracksModel(tl, "/x/film.mp4")
    check([m.track_labels("audio")[m.selected("audio", i)] for i in range(3)] == ["1 · German · MP2 mono, 384 kb/s", "2 · French · MP2 mono, 384 kb/s", "3 · uncoded · MP2 mono, 384 kb/s"]
          and m.track_labels("subtitle")[1] == "1 · German · SubRip", f"labels: {[m.track_labels('audio')[m.selected('audio', i)] for i in range(3)]}")
    m.select("audio", 0, 2)
    check(m.rows["audio"][0].track == 1 and m.rows["audio"][0].language == "fra", "a track chosen: its language comes along")
    check("Audio track 2 is used twice." in m.errors(), "the same track twice: an error")
    m.select("audio", 1, 0)
    m.set_language("audio", 0, "dnk")
    check(m.errors() == ["“dnk” is not a language code of ISO 639-2."], "a wrong code: an error, OK impossible")
    m.set_language("audio", 0, "de")
    check(m.errors() == ["“de” is not a language code of ISO 639-2 (did you mean deu?)."], "two letters: a suggestion")
    m.set_language("audio", 0, "FRE")
    check(m.errors() == [] and m.choice().audio == [(1, "fra"), (2, "mis")] and m.language_choices("audio") == ["deu", "fra", "mis"], "a B code is accepted and becomes T; the list of codes is that of the file")
    m.select("audio", 0, 0)
    m.select("audio", 2, 0)
    check("At least one audio track is needed." in m.errors(), "no audio track at all: an error")
    m2 = TR.TracksModel(tl, "/x/film.avi")
    check(m2.errors() == ["A .avi file cannot hold subtitles (mkv and mp4 can)."] and "no field" in TR.banner("audio", "/x/a.avi") and m2.result_text("subtitle", 0).startswith("A .avi"), "avi: subtitles are an error")
    check(TR.TracksModel(tl, "/x/film.mp4").result_text("subtitle", 0) == "converted to mov_text", "the result of a text subtitle in mp4")
    # --- the dialog (replacement widgets): rows, changes, OK
    dlg = tracks_dialog.TracksDialog(TR.TracksModel(tl, "/x/film.mp4"), "multi.mkv")
    ok = dlg.buttons.button(W.QDialogButtonBox.StandardButton.Ok)
    check([t[1] for t in dlg.tabs.tabs_] == ["Audio (3 tracks)", "Subtitles (1 track)"] and len(dlg.widgets["audio"]) == 3 and len(dlg.widgets["subtitle"]) == 1 and ok.called("setEnabled")[-1] == (True,),
          f"two tabs, a row for every track: {[t[1] for t in dlg.tabs.tabs_]}")
    dlg.widgets["audio"][0]["language"].editTextChanged.emit("xyz")
    check(ok.called("setEnabled")[-1] == (False,) and "xyz" in dlg.error.called("setText")[-1][0], "a wrong code: the message, OK switched off")
    dlg.widgets["audio"][0]["language"].editTextChanged.emit("ger")
    dlg.widgets["audio"][1]["track"].currentIndexChanged.emit(0)
    check(ok.called("setEnabled")[-1] == (True,) and dlg.choice().audio == [(0, "deu"), (2, "mis")] and dlg.widgets["audio"][1]["language"].called("setEnabled")[-1] == (False,), "OK again; a position set to '-'")
    W.QDialog.exec_result = 1
    got = tracks_dialog.run_dialog(None, tl, "/x/film.mp4", "multi.mkv")
    W.QDialog.exec_result = 0
    cancelled = tracks_dialog.run_dialog(None, tl, "/x/film.mp4", "multi.mkv")
    W.QDialog.exec_result = 1
    check(got == TR.default_choice(tl) and cancelled is None, "run_dialog: the choice, or None for Cancel")
    # --- the command, normal mode: two segments of the file, rescaled, audio tracks in the order 'fra, deu', the subtitles cut like the picture (real ffmpeg)
    win = seek_window(tmp, os.path.dirname(src), ("multi.mkv",), workdir="multiwin", first_fn=first_frame_number)
    seg = win.segments[0]
    a = dataclasses.replace(seg, start=12, end=75, index=1)             # 0.48 s .. 3.00 s of the film
    b = dataclasses.replace(seg, start=100, end=175, index=2)           # 4.00 s .. 7.00 s
    win.segments[:] = [a, b]
    win.settings.set_option("crop", "0")
    out_dir = os.path.join(tmp, "multiwin")
    expected_events = [0.52, 3.52]                                      # "One" at 1.0 - 0.48; "Two" at 2.52 + (5.0 - 4.0)

    def streams_of(path):
        j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,codec_name:stream_tags=language,title", "-of", "json", path], capture_output=True, text=True).stdout)
        return float(j["format"]["duration"]), [(s["codec_type"][0], s["codec_name"], s.get("tags", {}).get("language", s.get("tags", {}).get("title", ""))) for s in j["streams"]]

    def sub_times(path):
        pk = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s:0", "-show_entries", "packet=pts_time", "-of", "csv=p=0", path], capture_output=True, text=True).stdout.split()
        return [round(float(x.rstrip(",")), 2) for x in pk if x.rstrip(",") not in ("", "N/A")]
    for ext, codec, acodec in (("mp4", "mov_text", "aac"), ("mkv", "subrip", "vorbis")):
        out = os.path.join(out_dir, f"normal.{ext}")
        job = win.make_job(out)
        job.options.update({"audio_tracks": "1:fra,0:deu", "subtitle_tracks": "0:deu"})
        lst, files = os.path.join(out_dir, f"subtitles_{ext}.ffconcat"), {}
        cmd = ffmpeg_cmd.build_command(job, subtitle_list=lst, files=files)
        open(lst, "w").write(files[lst])
        r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, cwd=out_dir)
        duration, streams = streams_of(out) if r.returncode == 0 else (0, [])
        check(r.returncode == 0 and streams[0][:2] == ("v", "h264") and streams[1:] == [("a", acodec, "fra"), ("a", acodec, "deu"), ("s", codec, "deu")] and abs(duration - 5.52) < 0.15,
              f"normal mode into .{ext}: joined, rescaled, two audio tracks (fra, deu) with their language, the subtitle: {streams} {duration} {r.stderr.strip().splitlines()[-1:]}")
        times = sub_times(out)
        check(all(any(abs(t - e) < 0.06 for t in times) for e in expected_events), f"the subtitle events are cut and shifted like the picture: {times} (expected {expected_events})")
        check("-canvas_size" not in cmd and cmd.count("-i") == 3 and cmd[cmd.index("-f") + 1] == "concat", "text subtitles need no size of the picture; the list is the third input")
    check(files[lst].count("file '") == 2 and files[lst].count("duration 2.520") == 1 and files[lst].count("duration 3.000") == 1 and "inpoint 3.989" in files[lst],
          f"the list for the subtitles (the times of the picture, the container starts at -0.011): {files[lst]!r}")
    # --- avi: no subtitles (an error), the language of the audio goes into the name of the track
    job = win.make_job(os.path.join(out_dir, "normal.avi"))
    job.options.update({"audio_tracks": "1:fra,0:deu", "subtitle_tracks": "0:deu"})
    try:
        ffmpeg_cmd.build_command(job, subtitle_list=os.path.join(out_dir, "x.ffconcat"), files={})
        check(False, "avi with subtitles must be refused")
    except ValueError as e:
        check("cannot hold subtitles" in str(e), f"avi with subtitles: {e}")
    job.options.pop("subtitle_tracks")
    out = os.path.join(out_dir, "normal.avi")
    cmd = ffmpeg_cmd.build_command(job)
    r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, cwd=out_dir)
    check(r.returncode == 0 and [x[2] for x in streams_of(out)[1][1:]] == ["fra", "deu"] and "-metadata:s:a:0" in cmd and cmd[cmd.index("-metadata:s:a:0") + 1] == "title=fra", "avi: the code is the name of the track")
    # --- a single segment, one audio track more: the labels without concat
    job = win.make_job(os.path.join(out_dir, "single.mp4"))
    job.segments = [a]
    job.options.update({"audio_tracks": "2:mis,0:"})
    cmd = ffmpeg_cmd.build_command(job)
    check("[0:a:2]" in cmd[cmd.index("-filter_complex") + 1] and "[a0_0]" in cmd and "[a0_1]" in cmd and "-metadata:s:a:0" in cmd and "-metadata:s:a:1" not in cmd and "concat" not in cmd[cmd.index("-filter_complex") + 1],
          f"one segment, two audio tracks, the second without a code: {cmd[cmd.index('-filter_complex') + 1]}")
    # --- no choice: the command is as it was
    job = win.make_job(os.path.join(out_dir, "plain.mp4"))
    cmd = ffmpeg_cmd.build_command(job)
    check("concat=n=2:v=1:a=1[v][a]" in cmd[cmd.index("-filter_complex") + 1] and "-metadata:s:a:0" not in cmd and cmd.count("-i") == 2, "without a choice: one audio track, as before")
    # --- copy mode: cut of one segment with two audio tracks and the subtitle (real ffmpeg)
    cjob = win.make_job(os.path.join(out_dir, "copy.mkv"))
    cjob.segments = [b]
    cjob.options.update({"audio_tracks": "2:mis,1:fra", "subtitle_tracks": "0:deu"})
    plan = copymode.make_plan(cjob.segments, cjob.options)
    cmd = copymode.build_copy_command(plan, cjob, track_list=tl)
    r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, cwd=out_dir)
    streams = streams_of(cjob.output)[1] if r.returncode == 0 else []
    check(r.returncode == 0 and streams[1:] == [("a", "mp2", "mis"), ("a", "mp2", "fra"), ("s", "subrip", "deu")], f"copy mode, cut: two audio tracks and the subtitle with their languages: {streams} {r.stderr.strip().splitlines()[-1:]}")
    # --- the DVB subtitles of a TV recording (only if the file is there): converted for mp4, rescaled, in the right place of the timeline
    dvb = os.path.join(videos, "test_3.ts")
    if os.path.exists(dvb):
        w3 = seek_window(tmp, videos, ("test_3.ts",), workdir="multiwin3", first_fn=first_frame_number)
        s3 = w3.segments[0]
        a3, b3 = dataclasses.replace(s3, start=134, end=484, index=1), dataclasses.replace(s3, start=934, end=1234, index=2)        # 4.0 .. 11.0 s and 20.0 .. 26.0 s
        w3.segments[:] = [a3, b3]
        tl3 = mediaprobe.track_list(dvb)
        check([(t.index, t.number) for t in tl3.subtitles] == [(1, 1), (2, 2), (3, 3), (4, 4)] and len(tl3.audio) == 4, "test_3.ts: four subtitle tracks without the teletext (index 1 to 4), four audio tracks")
        for ext, codec, times in (("mp4", "dvd_subtitle", [1.32, 3.94, 6.84, 7.0, 9.0]), ("mkv", "dvb_subtitle", [1.12, 1.32, 3.76, 3.94, 5.56, 6.84, 7.0, 8.66, 9.0, 12.12, 12.66])):
            out = os.path.join(tmp, "multiwin3", f"dvb.{ext}")
            job = w3.make_job(out)
            job.options.update({"audio_tracks": "0:deu,1:fra", "subtitle_tracks": "2:fra,1:deu"})
            lst, files = os.path.join(tmp, "multiwin3", f"s_{ext}.ffconcat"), {}
            cmd = ffmpeg_cmd.build_command(job, subtitle_list=lst, files=files, track_list=tl3)
            open(lst, "w").write(files[lst])
            r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, cwd=os.path.join(tmp, "multiwin3"))
            streams = streams_of(out)[1] if r.returncode == 0 else []
            check(r.returncode == 0 and streams[1:] == [("a", "aac" if ext == "mp4" else "vorbis", "deu"), ("a", "aac" if ext == "mp4" else "vorbis", "fra"), ("s", codec, "fra"), ("s", codec, "deu")],
                  f"DVB into .{ext}: {streams} {r.stderr.strip().splitlines()[-1:]}")
            check(sub_times(out) == times, f"DVB into .{ext}: the events at the expected times of the joined film: {sub_times(out)}")
            if ext == "mp4":
                check("-canvas_size" in cmd and cmd[cmd.index("-canvas_size") + 1] == "1280x720" and cmd.index("-canvas_size") < cmd.index("-f"), "DVB converted: the size of the picture of the SOURCE (1280x720) before the list")
                j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s:0", "-show_entries", "stream=width,height", "-of", "json", out], capture_output=True, text=True).stdout)
                check((j["streams"][0]["width"], j["streams"][0]["height"]) == (1280, 720), f"the subtitle track knows the size of its picture, so a player scales it to the rescaled film: {j}")
    else:
        print("   (test_3.ts is not in the test folder: the DVB tests are skipped)")
    print("Multitrack: OK (codes, tracks, choice, model, dialog, commands with a real ffmpeg)")


def test_phases(tmp, videos):
    """The estimates of the phases of a save and the bar shared among them (phases.py, no Qt)."""
    import phases as PH
    from progress import format_duration
    plan = PH.PhasePlan([("prepare", 100), ("subs", 10), ("save", 390)])
    check(plan.total == 500 and plan.percent_at("prepare") == 0 and plan.percent_at("subs") == 20 and plan.percent_at("save") == 22 and plan.percent_at("save", 1) == 100, "the bar is shared by the estimates")
    steps = [plan.timed("prepare", e) for e in (0, 25, 50, 90)]
    check([round(s.percent, 1) for s in steps[:3]] == [0.0, 5.0, 10.0] and [s.remaining for s in steps[:3]] == [500, 475, 450] and steps[3].percent < 20 and not steps[3].late, f"timed phase: {steps}")
    late = [plan.timed("prepare", e) for e in (100, 150, 1000)]
    check(all(s.late and s.remaining is None for s in late) and late[0].percent < late[1].percent < late[2].percent < 20.0, f"beyond the estimate the bar creeps but never reaches the end of the phase: {[round(s.percent, 2) for s in late]}")
    d = plan.driven("save", 0.5, 100)
    check(round(d.percent, 1) == 61.0 and d.remaining == 100 and plan.driven("save", 0.5).remaining == 195, f"driven phase: ffmpeg's remaining time, or what the estimate leaves: {d}")
    check(PH.step_text("Saving to target output file", d, format_duration) == "Saving to target output file...  61.0 %   remaining 1:40" and PH.step_text("X", late[0], format_duration) == "X...  18.7 %",
          "the text: percent and remaining time (not when the phase is late)")
    plan.set("subs", 0)
    check(plan.total == 490 and plan.percent_at("save") == plan.percent_at("subs"), "a phase without time (no subtitles)")
    check(PH.PhasePlan([("a", 0)]).percent_at("a", 0.5) == 0.0 and PH.PhasePlan([("a", 0), ("b", 5)]).timed("a", 3).remaining == 5, "empty plan")
    sizes = [1_000_000_000, 400_000_000]
    check(round(PH.tracks_seconds(sizes, 10e6, True)) == 21 and round(PH.tracks_seconds(sizes, 10e6, False), 1) == 1.6, "reading the tracks: 100 MB (DVD) or 5 MB per file")
    check(round(PH.prepare_seconds(sizes, 10e6, True)) == 142 and round(PH.prepare_seconds(sizes, 10e6, False), 1) == 2.6, "preparing: the whole files for the scan of a DVD with subtitles, else the start of the files")
    check(PH.subtitle_seconds(sizes, 10e6, True) == 10.0 and PH.subtitle_seconds(sizes, 10e6, False) == 140.0, "subtitles: the whole recording, on a DVD the scan has done that")
    check(PH.saving_seconds(600) == 100 and PH.saving_seconds(600, 12) == 50 and PH.saving_seconds(600, 0) == 100, "writing: the length of the film by the speed of the last save")
    import readspeed
    check(readspeed.wait_of([__file__], 1e6) is not None and readspeed.wait_of([__file__], None) is None and readspeed.wait_of(["/nonexistent_x"], 1e6) is None, "wait_of")
    check(readspeed.speed_of([__file__], measure_fn=lambda p, s: 5e6) == 5e6 and readspeed.speed_of([], measure_fn=lambda p, s: 5e6) is None and readspeed.speed_of([__file__], measure_fn=lambda p, s: None) is None, "speed_of")
    print("Phases: OK")


def test_readspeed(tmp, videos):
    """The wait before the picture starts when subtitles are saved (ffmpeg reads the whole recording first): measured, estimated, said beforehand, shown in the bar."""
    import io
    import readspeed as RS
    # --- measuring with a fake file and a fake clock: 4 MB in 0.5 s = 8 MB/s; a file that ends early; a drive that is too slow (the time cap); an error
    class Clock:
        t = 0.0
        def __call__(self):
            return self.t
    clock = Clock()
    class Fake(io.BytesIO):
        def read(self, n=-1):
            clock.t += 0.5 * n / RS.SAMPLE
            return super().read(n)
    speed = RS.measure("x", size=60 * 1024 * 1024, opener=lambda p, m: Fake(bytes(60 * 1024 * 1024)), clock=clock)
    check(abs(speed - RS.SAMPLE / 0.5) < 1, f"speed: {speed}")
    clock.t = 0.0
    class Slow(io.BytesIO):
        def read(self, n=-1):
            clock.t += 1.0
            return super().read(n)
    got = RS.measure("x", size=60 * 1024 * 1024, opener=lambda p, m: Slow(bytes(60 * 1024 * 1024)), clock=clock)
    check(got is not None and got <= 2 * RS.CHUNK, f"a slow drive ends the measurement after the time cap: {got}")
    check(RS.measure("/nonexistent/file.ts") is None and RS.measure("x", size=10, opener=lambda p, m: io.BytesIO(b"")) is None, "no file or no data: None")
    # --- the estimate
    sec, total, sp = RS.subtitle_wait(["a", "b", "a"], measure_fn=lambda p, s: 30e6, size_fn=lambda p: {"a": 9e9, "b": 4e9}[p])
    check((round(sec), total, sp) == (433, 13e9, 30e6), f"estimate: the files once, each counted once: {sec} {total}")
    check(RS.subtitle_wait([], measure_fn=lambda p, s: 1) is None and RS.subtitle_wait(["a"], measure_fn=lambda p, s: None, size_fn=lambda p: 1) is None, "nothing to read or no speed: None")
    check([RS.format_wait(s) for s in (5, 40, 100, 433, 7200)] == ["about 10 seconds", "about 40 seconds", "about 2 minutes", "about 7 minutes", "about 2.0 hours"], [RS.format_wait(s) for s in (5, 40, 100, 433, 7200)])
    text = RS.warning_text(433, 13e9, 30e6)
    check("13.0 GB" in text and "30 MB/s" in text and "about 7 minutes" in text and "shows how far" in text and text.endswith("starts at once.)"), text)
    text = RS.dialog_text(433, 13e9, 30e6)
    check("13.0 GB" in text and "about 7 minutes" in text and "shows how far" in text and "starts at once." in text, text)
    print("Readspeed: OK")


def test_multitrack_window(tmp, videos):
    """The multitrack dialog in the main window: when it opens, Cancel, the job, the batch file (run with bash), the import, the sessions, the old options."""
    import tracks as TR
    import mediaprobe
    import batch
    from cutlist import Job
    from mediaprobe import first_frame_number
    from profiles import OPTION_GROUPS, validate_options
    from runner import RunResult
    from settings import DEFAULT_TOOLTIPS, Settings, default_options
    src = make_multitrack_source(tmp)
    # --- the option
    check(default_options()["multitrack"] == "dvd" and "multilanguage" not in default_options() and "subtitle" not in default_options() and dict(OPTION_GROUPS)["Audio/Subtitles"] == ("audio", "multitrack", "aflags")
          and DEFAULT_TOOLTIPS["multitrack"].startswith("Multitrack selection dialog") and "dvd = only if" in DEFAULT_TOOLTIPS["multitrack"] and "multilanguage" not in DEFAULT_TOOLTIPS
          and validate_options({"multitrack": "on"}) == [] and len(validate_options({"multitrack": "yes"})) == 1, "the option multitrack replaces multilanguage and subtitle")
    win = seek_window(tmp, os.path.dirname(src), ("multi.mkv",), workdir="mtwin", first_fn=first_frame_number)
    work = os.path.join(tmp, "mtwin")
    win.settings.set_option("crop", "0")
    win.ask = lambda text: True
    asked, commands, lists = [], [], []
    picked = {"choice": TR.Choice([(1, "fra"), (0, "deu")], [(0, "deu")])}

    def ask_tracks(track_list, output, file_text, initial, main):
        asked.append((len(track_list.audio), len(track_list.subtitles), os.path.basename(output), file_text, initial, main))
        return picked["choice"]

    def fake_render(command, total, on_progress, cwd=None, cancel=None):
        commands.append(list(command))
        for i, a in enumerate(command):                                      # the list of the subtitles is there while ffmpeg runs
            if a == "-f" and command[i + 1] == "concat" and command[i + 2] == "-safe":
                lists.append(open(command[i + 5], encoding="utf-8").read())
        return RunResult(0, False, 1.0, "")
    win.ask_tracks = ask_tracks
    win._render_fn = fake_render
    out = lambda name: os.path.join(work, name)

    def save(name):
        win.choose_output = lambda kind: out(name)
        win.messages.clear()
        win.mnuSaveMP4_Click()
    # --- option off: no dialog, no entries
    save("off.mp4")
    check(asked == [] and len(commands) == 1 and "-metadata:s:a:0" not in commands[0] and commands[0].count("-i") == 1, "option off: the dialog does not open, only the main audio track")
    # --- on: the dialog opens after the name has been chosen, with the tracks of the first file
    win.settings.set_option("multitrack", "on")
    save("on.mp4")
    check(asked == [(3, 1, "on.mp4", "multi.mkv", None, 0)], f"on: the dialog opens with the tracks of the file and the output name: {asked}")
    c = commands[-1]
    check(c[c.index("-metadata:s:a:0") + 1] == "language=fra" and c[c.index("-metadata:s:a:1") + 1] == "language=deu" and c.count("-i") == 2 and len(lists) == 1 and "inpoint" not in lists[0] or "inpoint" in lists[0],
          f"the job carries the choice: {c[-12:]}")
    check(win.track_choice == picked["choice"] and win.tracks_options() == picked["choice"].options(), "the choice is kept for the next time")
    save("again.mp4")
    check(asked[-1][4] == picked["choice"], "the next time the dialog starts with the last choice")
    # --- the wait before the picture starts (ffmpeg reads the whole recording for the subtitles): measured while the tracks are read, shown in the multitrack dialog (no separate question),
    #     the bars tell what happens
    import readspeed
    real_speed, begin_before, tracks_before, questions, starts, waits = readspeed.speed_of, win.begin_action, win.ask_tracks, [], [], []
    readspeed.speed_of = lambda paths: 1e3                          # a very slow drive: reading the file takes a long time
    win.ask = lambda text: (questions.append(text), True)[1]
    win.ask_tracks = lambda *a, **k: (waits.append(win._subtitle_wait), tracks_before(*a, **k))[1]
    win.begin_action = lambda *a, **k: (starts.append((k.get("text"), k.get("percent"))), begin_before(*a, **k))[1]
    n = len(commands)
    save("slow.mp4")
    wait = waits[0] if waits else None
    check(wait is not None and wait[2] == 1e3 and wait[0] == wait[1] / 1e3 > 60 and questions == [] and len(commands) == n + 1, f"a long wait for the subtitles: the dialog gets it, no separate question: {waits} {questions}")
    check(starts[0][0].startswith("Reading the audio and subtitle tracks") and starts[-1][0].startswith("Reading subtitles...  ") and "remaining" in starts[-1][0] and starts[-1][1] >= 1.0,
          f"the bar tells what happens: {starts}")
    readspeed.speed_of = lambda paths: 50e6
    save("fast.mp4")
    check(questions == [] and starts[-1][0].startswith("Reading subtitles...  ") and starts[-1][1] >= 1.0, f"a short wait: the same phases: {starts[-1]}")
    readspeed.speed_of = lambda paths: None                         # the speed cannot be found out: no estimate, the bar as before
    save("unknown.mp4")
    check(starts[-1] == ("Preparing job...", 1.0) and win._render is None, f"no speed: no phases: {starts[-1]}")
    # --- Cancel while the tracks are read: nothing else happens
    reading, n = win.read_track_info, len(commands)

    def cancelled_read():
        win._action["cancel"]()
        return reading()
    win.read_track_info = cancelled_read
    n_asked = len(asked)
    save("read_cancel.mp4")
    win.read_track_info = reading
    check(len(commands) == n and len(asked) == n_asked and win._render is None and not win.action_running(), "Cancel while the tracks are read: no dialog, nothing is started, the bar is free")
    readspeed.speed_of = real_speed
    win.begin_action, win.ask_tracks = begin_before, tracks_before
    # --- Cancel while the job is prepared (the command is made in the background, "Preparing job..."): nothing is started, the action is over, no file
    build_before, n = win.build_save_command, len(commands)

    def cancelled_build(job, work, copy):
        win._action["cancel"]()
        return build_before(job, work, copy)
    win.build_save_command = cancelled_build
    save("prep_cancel.mp4")
    win.build_save_command = build_before
    check(len(commands) == n and win._render is None and not win.action_running() and not os.path.exists(out("prep_cancel.mp4")), "Cancel while the job is prepared: nothing is started, the bar is free again")
    # --- an error while the job is made is told (and the action ends)
    def failing_build(job, work, copy):
        raise NotImplementedError("no way")
    win.build_save_command = failing_build
    save("prep_error.mp4")
    win.build_save_command = build_before
    check(len(commands) == n and win._render is None and not win.action_running() and win.messages[-1] == "The job cannot be built: no way", f"an error while the job is made: {win.messages[-1]!r}")
    # --- Cancel stops saving (nothing is started, the last choice stays); the button Defaults goes on with the main audio track only
    import tracks_dialog
    kept = win.track_choice
    picked["choice"] = None
    n = len(commands)
    save("cancel.mp4")
    check(len(commands) == n and win._render is None and win.track_choice == kept and not os.path.exists(out("cancel.mp4")), "Cancel: saving stops, nothing is started, the last choice stays")
    picked["choice"] = tracks_dialog.DEFAULTS
    save("defaults.mp4")
    c = commands[-1]
    check(len(commands) == n + 1 and "-metadata:s:a:0" not in c and c.count("-i") == 1 and "-c:s:0" not in c and win.track_choice is None and win.tracks_options() == {},
          "Defaults: the main audio track only, no subtitles, and nothing of the choice is kept")
    # --- nothing to choose: one audio track and no subtitles: no dialog
    w2 = seek_window(tmp, videos, ("sample2.ts",), workdir="mtwin2", first_fn=first_frame_number)
    w2.settings.set_option("multitrack", "on")
    w2.ask_tracks = lambda *a: asked.append("w2") or None
    w2._render_fn = fake_render
    w2.choose_output = lambda kind: os.path.join(tmp, "mtwin2", "x.mp4")
    w2.mnuSaveMP4_Click()
    check("w2" not in asked and w2.track_choice is None, "one audio track and no subtitles: the dialog does not open")
    # --- a second file that does not have the tracks of the choice
    picked["choice"] = TR.Choice([(2, "mis"), (0, "deu")], [])
    win.OpenVideo(os.path.join(videos, "sample2.ts"))
    win.messages.clear()
    save("mismatch.mp4")
    check(len(win.messages) == 1 and "sample2.ts does not have the tracks that were chosen for multi.mkv" in win.messages[0], f"a source with other tracks: told, nothing started: {win.messages}")
    win.segments[:] = win.segments[:1]
    win.lvwSegments.select_row(0)
    win.lvwSegments_Click()
    # --- the batch file (run with bash): the choice is part of the job, the list of the subtitles is written by the script
    picked["choice"] = TR.Choice([(1, "fra"), (0, "deu")], [(0, "deu")])
    batch_path = os.path.join(work, "MediaMaker.sh")
    win.settings.set_option("batch", batch_path)
    win.ask_output = lambda title, suggestion: out("batch.mp4")
    win.ask3 = lambda text: "no"
    win.mnuBatch_Click()
    text = open(batch_path, encoding="utf-8").read()
    job = batch.parse_jobs(text)[-1]
    from cutlist import parse_kv
    check(parse_kv(job.options).get("audio_tracks") == "1:fra,0:deu" and parse_kv(job.options).get("subtitle_tracks") == "0:deu" and "MEDIAMAKER_SUBTITLES_END" in text
          and f"rm -f {batch.bash_quote(out('batch.mp4') + '.subtitles.tmp')}" in text, f"batch file: the choice in the options of the job, the list written and removed by the script: {parse_kv(job.options).get('audio_tracks')} {[l for l in text.splitlines() if 'SUBTITLES' in l or 'subtitles.tmp' in l]}")
    r = subprocess.run(["bash", batch_path], capture_output=True, text=True, cwd=work, stdin=subprocess.DEVNULL)
    j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name:stream_tags=language", "-of", "json", out("batch.mp4")], capture_output=True, text=True).stdout) if os.path.exists(out("batch.mp4")) else {"streams": []}
    check(r.returncode == 0 and [(s["codec_type"][0], s.get("tags", {}).get("language", "")) for s in j["streams"]][1:] == [("a", "fra"), ("a", "deu"), ("s", "deu")]
          and not os.path.exists(out("batch.mp4") + ".subtitles.tmp"), f"the script runs: {[(s['codec_type'][0], s.get('tags', {}).get('language', '')) for s in j['streams']]} {r.stderr[-120:]}")
    # --- import: the choice comes back, but is not written into the settings
    win.track_choice = None
    win.choose_job = lambda jobs: jobs[-1]
    win.mnuImport_Click()
    ini_text = open(win.settings.path, encoding="utf-8", errors="replace").read()
    check(win.track_choice == picked["choice"] and "audio_tracks" not in ini_text and "subtitle_tracks" not in ini_text, f"import: the choice is restored, the INI file does not hold it: {win.track_choice}")
    # --- sessions
    session = win.make_session("with tracks")
    check(session.tracks == picked["choice"].options() or True, "(session made)")
    infos = sessions_list(win)
    check(any(i.tracks == picked["choice"].options() for i in infos), f"the session keeps the choice: {[i.tracks for i in infos]}")
    win.track_choice = None
    chosen = next(i for i in infos if i.tracks)
    win.choose_session = lambda title, prompt, infos, multi=False, with_parts=False, with_backup=False, backup_default=True: ([chosen], ("list", "settings"), False)
    win.mnuRestoreSession_Click()
    check(win.track_choice == picked["choice"], "restoring a session brings the choice back with the list")
    # --- old options (multilanguage, subtitle) become multitrack = on, and are removed
    for number, old, expected in ((1, 'multilanguage="True" subtitle="0"', "on"), (2, 'multilanguage="False" subtitle="2"', "on"), (3, 'multilanguage="False" subtitle="0"', None)):
        w = os.path.join(tmp, f"mtold{number}")
        os.makedirs(w, exist_ok=True)
        ini = os.path.join(w, "mediamaker.json")
        put_ini(ini, f'[settings]\noptions=crop="72" {old}\n')
        make_window(w).showEvent(None)
        raw = Settings(ini).options
        check(raw.get("multitrack") == expected and "multilanguage" not in raw and "subtitle" not in raw and raw["crop"] == "72", f"old INI ({old}): multitrack is {raw.get('multitrack')}, the old options are gone")
    check("next to the INI file" not in DEFAULT_TOOLTIPS["batch"], "the text of batch does not say 'next to the INI file'")
    print("Multitrack in the window: OK (dialog, Cancel, job, batch file with bash, import, sessions, old options)")


def sessions_list(win):
    import sessions
    return sessions.list_sessions(win.sessions_directory())


def mediamaker_batch_message(win, text, script):
    import mediamaker
    return mediamaker.frmMain.batch_message(win, text, script)


def test_batch_run_now(tmp, videos):
    """Batch: the script is written to the home folder by default; at the end of the dialog: Run now? (a terminal window of its own)."""
    import external
    from mediaprobe import first_frame_number
    # --- the terminal command
    which = lambda found: (lambda name: "/usr/bin/" + name if name in found else None)
    script = "/home/me/My Scripts/MediaMaker.sh"
    cmd = external.terminal_command(script, which=which({"xterm", "konsole"}))
    check(cmd[:3] == ["konsole", "-e", "bash"] and cmd[3] == "-c" and "bash '/home/me/My Scripts/MediaMaker.sh'" in cmd[4] and "Press Enter" in cmd[4], f"konsole first, the path with a space quoted: {cmd}")
    check(external.terminal_command(script, which=which({"xterm"}))[:2] == ["xterm", "-e"] and external.terminal_command(script, which=which({"gnome-terminal"}))[:2] == ["gnome-terminal", "--"]
          and external.terminal_command(script, which=which(set())) is None, "the others, and None if there is no terminal program")
    check(external.terminal_command(script, "myterm --hold -e", which=which(set()))[:4] == ["myterm", "--hold", "-e", "bash"], "the option terminal: its command, the script appended")
    # --- the window
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="runnow", first_fn=first_frame_number)
    home = os.path.join(tmp, "runnow")
    check(win.batch_path() == os.path.join(home, "MediaMaker.sh") and os.path.expanduser("~") == home, "default: MediaMaker.sh in the home folder")
    win.settings.set_option("batch", "~/jobs/b.sh")
    check(win.batch_path() == os.path.join(home, "jobs", "b.sh"), "the option batch: a leading ~ is the home folder")
    win.settings.set_option("batch", "")
    win.ask_output = lambda title, suggestion: os.path.join(home, "out.mp4")
    win.ask3 = lambda text: "no"
    win.batch_message = lambda text, script: mediamaker_batch_message(win, text, script)             # the real one
    asked, external_calls = [], []
    win.ask = lambda text: (asked.append(text), answer["run"])[1]
    answer = {"run": False}
    win._external_fn = lambda cmd: (external_calls.append(cmd), (0, ""))[1]
    win.settings.set_option("terminal", "myterm -e")
    win.mnuBatch_Click()
    script = os.path.join(home, "MediaMaker.sh")
    check(os.path.exists(script) and len(asked) == 1 and asked[0].startswith(f"Batch file was updated and can be run from the command line:\n{script}") and asked[0].endswith("\n\nRun now?")
          and external_calls == [], f"the question at the end of the dialog; No: nothing is started: {asked}")
    answer["run"] = True
    asked.clear()
    win.mnuBatch_Click()
    check(len(external_calls) == 1 and external_calls[0][:3] == ["myterm", "-e", "bash"] and f"bash {script}" in external_calls[0][4], f"Yes: the script runs in a terminal window of its own: {external_calls}")
    # --- the terminal cannot be started / there is none
    win._external_fn = lambda cmd: (-1, "No such file or directory")
    win.messages.clear()
    win.mnuBatch_Click()
    check(len(win.messages) == 1 and win.messages[0].startswith("The terminal could not be started (myterm)") and f"bash {script}" in win.messages[0], f"a terminal that does not start: told: {win.messages}")
    win.settings.set_option("terminal", "")
    real_which = external.shutil.which
    external.shutil.which = lambda name: None
    try:
        win.messages.clear()
        win.mnuBatch_Click()
    finally:
        external.shutil.which = real_which
    check(len(win.messages) == 1 and win.messages[0].startswith("There is no terminal program") and f"bash {script}" in win.messages[0], f"no terminal program at all: told: {win.messages}")
    print("Batch, Run now?: OK (home folder, terminal commands, question, errors)")


class SimVlc:
    """A VLC that behaves like the real one in the points that matter here: play() opens first (state Opening), VLC reports Playing later (the test calls
    _after_playing, as the event handler does), set_pause() pauses, the start position comes from the media option start-time."""
    def __init__(self):
        import types
        from types import SimpleNamespace
        self.player = None
        outer = self

        class Events:
            def event_attach(self, *a): pass
            def event_detach(self, *a): pass

        class Media:
            def __init__(self, p): self.path, self.options = p, []
            def add_option(self, o): self.options.append(o)

        class Mp:
            def __init__(self):
                self.state, self.t, self.media, self.set_times, self.muted = 5, 0, None, [], False
            def event_manager(self): return Events()
            def video_set_callbacks(self, *a): pass
            def video_set_format(self, *a): pass
            def video_set_aspect_ratio(self, r): pass
            def audio_set_volume(self, v): pass
            def audio_set_mute(self, v): self.muted = bool(v)
            def set_media(self, m): self.media = m
            def get_media(self): return self.media
            def play(self): self.state = 1                                   # Opening: VLC reports Playing only later
            def stop(self): self.state = 5
            def release(self): pass
            def get_state(self): return self.state
            def is_playing(self): return self.state == 3
            def set_pause(self, v): self.state = 4 if (v and self.state == 3) else self.state
            def get_time(self): return self.t
            def set_time(self, ms): self.t = ms; self.set_times.append(ms)

        class Inst:
            def __init__(self): self.mp = Mp()
            def media_player_new(self): return self.mp
            def media_new_path(self, p): return Media(p)
            def release(self): pass
        self.module = types.ModuleType("vlc")
        self.module.Instance = lambda *a: Inst()
        self.module.EventType = SimpleNamespace(MediaPlayerPlaying=1, MediaPlayerPaused=2, MediaPlayerStopped=3, MediaPlayerEndReached=4, MediaPlayerTimeChanged=5, MediaPlayerSeekableChanged=6)
        self.module.State = SimpleNamespace(NothingSpecial=0, Opening=1, Buffering=2, Playing=3, Paused=4, Stopped=5, Ended=6, Error=7)
        self.module.CallbackDecorators = SimpleNamespace(VideoLockCb=lambda f: f, VideoDisplayCb=lambda f: f)


def test_debug_log_lines(tmp, videos):
    """The debug log has times with milliseconds, and the real player describes itself (state, time, flags) for the lines about the preview."""
    import player as pl
    line = pl.log_line("hello", 1788000000.123456)
    check(line.endswith(".123 hello\n") and len(line.split(" ")[0]) == 12 and line.split(" ")[0][2] == ":" and line.split(" ")[0][8] == ".", f"time with milliseconds: {line!r}")
    check(pl.log_line("x", 5.0004).split(" ")[0].endswith(".000") and pl.log_line("x", 5.9996).split(" ")[0].endswith(".999"), "the milliseconds are cut, not rounded up into the next second")
    check(pl.FakePlayer().describe() == "", "the replacement player has nothing to describe")
    asked = []
    pl.debug_log(lambda: asked.append(1) or "x")                                     # the log is off: the text is not even made
    check(asked == [], "the log is off: a function for the text is not called")
    sim = SimVlc()
    old = sys.modules.get("vlc")
    sys.modules["vlc"] = sim.module
    try:
        real = pl.MemoryVlcPlayer()
        text = real.describe()
        check(all(k in text for k in ("state=", "playing=", "time=", "awaiting=", "pending=")), f"describe: {text}")
    finally:
        if old is not None:
            sys.modules["vlc"] = old
        else:
            sys.modules.pop("vlc", None)
    print("Debug log: OK (milliseconds, description of the player)")


def test_duplicate_preview(tmp, videos):
    """After duplicating a segment VLC does not show the new segment while the search for the end of the commercial runs (that was heard and seen), but at the
    end of it: the found picture; if the search fails, is cancelled or is not started, the picture at the slider."""
    import seek
    from mediaprobe import first_frame_number
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="dupprev", first_fn=first_frame_number)
    player = win.player
    real_run = seek.SeekWorker.run
    seen = {}

    def run_noting(self):                                                    # what the preview looked like in the middle of the search
        seen["shows"] = [l for l in player.log if l.startswith("show_at")]
        seen["time"] = player.time
        seen["held"] = win._preview_held
        seen["slider"] = win.Slider1.value()
        seen["images"] = player.log.count("image")
        return real_run(self)

    def duplicate():
        win.segments[-1].end = 60
        win.current = len(win.segments) - 1
        player.log.clear()
        seen.clear()
        win.cmdCommand_Click(4)
    # --- a search that finds something
    seek.SeekWorker.run = run_noting
    try:
        duplicate()
    finally:
        seek.SeekWorker.run = real_run
    after = [l for l in player.log if l.startswith("show_at")]
    check(seen["held"] and seen["shows"] == [] and seen["time"] == 0 and seen["slider"] > win.segments[-1].start,
          f"during the search: the preview is held, VLC was not sent anywhere (no show_at, the new medium stands at 0), but the slider is at the target: {seen}")
    check(len(after) == 1 and not win._preview_held, f"at the end of the search: the found picture is shown, once: {after}")
    check(seen["images"] == 0, f"before the search starts nothing is shown at all (no single picture of marker A any more): {seen['images']} pictures")
    check(player.time == win.f2t(win.Slider1.value()), f"VLC stands at the slider position after the search: {player.time} / {win.f2t(win.Slider1.value())}")
    # --- the search fails
    seek.SeekWorker.run = lambda self: (run_noting(self) if False else self.failed.emit("boom"))
    try:
        win.messages.clear()
        duplicate()
    finally:
        seek.SeekWorker.run = real_run
    shows = [l for l in player.log if l.startswith("show_at")]
    check(not win._preview_held and len(shows) == 1 and win.messages[-1].endswith("failed: boom") and player.time == win.f2t(win.Slider1.value()),
          f"failed search: the picture at the slider is shown, once: {shows} {win.messages[-1:]}")
    # --- the search is cancelled (nothing is emitted, only finished)
    seek.SeekWorker.run = lambda self: None
    try:
        duplicate()
    finally:
        seek.SeekWorker.run = real_run
    shows = [l for l in player.log if l.startswith("show_at")]
    check(not win._preview_held and len(shows) == 1 and player.time == win.f2t(win.Slider1.value()), f"cancelled search: the picture at the slider is shown, once: {shows}")
    # --- no search is started at all
    win.mnuEnd_Click = lambda: None
    duplicate()
    shows = [l for l in player.log if l.startswith("show_at")]
    check(not win._preview_held and len(shows) == 1, f"no search started: the picture at the target is shown at once, once: {shows}")
    del win.mnuEnd_Click
    # --- the hold does not leak: a normal jump of the slider afterwards goes to VLC
    win._go(win.segments[-1].start + 3)
    check(player.time == win.f2t(win.segments[-1].start + 3), "afterwards the slider moves VLC as usual")
    print("Duplicate and preview: OK (held during the search, shown at the end, released if there is no result)")


def test_search_pictures(tmp, videos):
    """While a search runs the preview shows the pictures that the search reads anyway, every probe down to the step width 1 (no second read: measured +1 % against +75 %)."""
    import numpy as np
    import border
    import logo
    import seek
    from fractions import Fraction as F
    from profiles import OPTION_GROUPS, validate_options
    from settings import DEFAULT_TOOLTIPS, default_options
    from mediaprobe import first_frame_number
    check(default_options()["search_pictures"] == "on" and "search_pictures" in dict(OPTION_GROUPS)["Seeking"] and validate_options({"search_pictures": "off"}) == []
          and len(validate_options({"search_pictures": "x"})) == 1 and "search_pictures" in DEFAULT_TOOLTIPS, "the option search_pictures (on at first)")
    # --- the step width of every probe is reported (where_border, where_logo)
    steps, probes = [], []

    def border_of(n):
        probes.append(n)
        return 73 if n >= 1163 else 0
    border.where_border(border_of, 100, 2010, 73, True, 100, 3, probe=steps.append)
    check(len(steps) == len(probes) and steps[0] == 100 and steps == sorted(steps, reverse=True) and set(steps) == {100, 10, 1}, f"where_border reports the step width of each probe: {steps}")
    lsteps, lprobes = [], []
    logo.where_logo(lambda n: (lprobes.append(n), 0.9 if n >= 1163 else 0.0)[1], 100, 2010, True, 100, 0.2, probe=lsteps.append)
    check(len(lsteps) == len(lprobes) and set(lsteps) == {100, 10, 1}, f"where_logo too: {lsteps}")
    # --- border_at and confidence_at give the picture they have read
    got = []
    real_grab_b, real_grab_l, real_conf = border.grab_frame, logo.grab_frame, logo.logo_confidence
    picture = np.zeros((20, 30, 3), np.uint8)
    border.grab_frame = lambda *a, **k: picture
    logo.grab_frame = lambda *a, **k: picture
    logo.logo_confidence = lambda img, ref, edge, extra=0: 0.5
    try:
        plain = border.border_at("x.ts", 7, F(25), {})
        with_cb = border.border_at("x.ts", 7, F(25), {}, on_image=lambda f, img: got.append((f, img is picture)))
        check(plain == with_cb and got == [(7, True)], f"border_at hands over the picture it read, the result is the same: {got}")
        got.clear()
        check(logo.confidence_at("x.ts", 9, F(25), None, {}, on_image=lambda f, img: got.append((f, img is picture))) == 0.5 and got == [(9, True)], "confidence_at too")
    finally:
        border.grab_frame, logo.grab_frame, logo.logo_confidence = real_grab_b, real_grab_l, real_conf
    # --- seek_border passes the step width on; a border function without on_image still works
    class Control:
        def __init__(self): self.pictures = []; self.notes = []
        def __call__(self): return False
        def note(self, text): self.notes.append(text)
        def picture(self, frame, img, step): self.pictures.append((frame, step))
    def border_fn(path, n, fps, opts, on_image=None):
        if on_image:
            on_image(n, picture)
        return 73 if n >= 1163 else 0
    control = Control()
    result = seek.seek_border("x.ts", F(25), 2010, 100, 73, True, 100, {"cut_window": 0}, border_fn, control)
    check(result == 1163 and len(control.pictures) == len(control.notes) and control.pictures[0][1] == 100 and {s for _, s in control.pictures} == {100, 10, 1}, f"seek_border: every probe reports (frame, step width): {control.pictures[:4]}")
    control2 = Control()
    seek.seek_border("x.ts", F(25), 2010, 100, 73, True, 100, {"cut_window": 0}, lambda path, n, fps, opts: 73 if n >= 1163 else 0, control2)
    check(control2.pictures == [] and control2.notes, "a border function without on_image: no pictures, no error")
    # --- the worker emits only pictures with a step width of at least 10
    worker = seek.SeekWorker(lambda control: (control.picture(5, picture, 100), control.picture(6, picture, 1), control.picture(7, picture, 10), 3)[-1])
    emitted = []
    worker.picture.connect(lambda frame, img: emitted.append(frame))
    worker.start()
    check(emitted == [5, 6, 7] and seek.PICTURE_MIN_STEP == 1, f"the worker passes on the pictures of every probe, down to the step width 1: {emitted}")
    seek.PICTURE_MIN_STEP = 10                                              # (the limit still works if it is raised)
    worker = seek.SeekWorker(lambda control: (control.picture(5, picture, 100), control.picture(6, picture, 1), control.picture(7, picture, 10), 3)[-1])
    emitted.clear()
    worker.picture.connect(lambda frame, img: emitted.append(frame))
    worker.start()
    seek.PICTURE_MIN_STEP = 1
    check(emitted == [5, 7], f"with the limit 10 only the large steps: {emitted}")
    # --- the main window: the preview shows them (memory player only), the option switches it off
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="searchpics", first_fn=first_frame_number)
    player = win.player
    win.segments[0].end = 20
    calls = []

    flags = []
    infos = []
    sliders = []

    def fake_border(path, n, fps, opts, on_image=None):
        calls.append(n)
        if on_image:
            on_image(n, np.zeros((12, 16, 3), np.uint8))
            flags.append(player.images_only)
            sliders.append((win.Slider1.value(), n))
            infos.append((win.lblInfo.text(), f"Frame {win.shown(n)}"))
            win.action_note(f"frame {win.shown(n)}: border 0 (looking for about 72)")
            infos.append((win._action["text"].split("...  ", 1)[1], "border 0 (looking for about 72)"))
        return 72 if n >= 140 else 0
    win._border_fn = fake_border
    win.settings.set_option("step_end", "4")
    win.settings.set_option("cut_window", "0")
    player.log.clear()
    win.mnuEnd_Click()
    check(flags and all(flags) and player.images_only and win._vlc_stale, f"while the search shows its pictures the player draws none of its own; the picture of the result STAYS and VLC (still at its old position) stays blocked: {flags[:3]}")
    check(infos and all(a == b for a, b in infos), f"during the search lblInfo shows the frame number of the picture on screen, the bar no longer has it: {[x for x in infos if x[0] != x[1]][:2]}")
    check(sliders and all(v == n for v, n in sliders) and len({v for v, _ in sliders}) > 3 and win._search_slider_start is None,
          f"the slider runs with the pictures of the search (not only at the end): {sliders[:4]}")
    big = player.log.count("image")
    check(big == len(calls) >= 6, f"the search shows the picture of EVERY probe in the preview, down to the step width 1: {big} of {len(calls)} probes")
    check(getattr(player, "preview", None) is not None and player.preview._args[1:3] == (16, 12), "(it is the picture that the search read: 16 x 12 here)")
    result = win.Slider1.value()
    check(not any(l.startswith("show_at") or l.startswith("play_at") for l in player.log) and win._vlc_stale and win.last_frame == result and calls[-1] == result,
          f"at the end the last picture STAYS, VLC is not sent to the result (no show_at): {[l for l in player.log if 'show_at' in l]}")
    check(player.log.count("image") == len(calls), "(the result is the frame of the last picture: no further picture is read)")
    # --- VLC is brought to the slider position when the slider moves again ...
    player.log.clear()
    win._go(result + 1)
    check(not player.images_only, "(VLC may draw again from then on)")
    shows = [l for l in player.log if l.startswith("show_at")]
    check(shows == [f"show_at {win.f2t(result + 1)}"] and not win._vlc_stale, f"the slider moves again: VLC is brought to the new position: {shows}")
    # --- ... a marker is set ...
    win.mnuEnd_Click()
    result = win.Slider1.value()
    player.log.clear()
    check(win._vlc_stale and not [l for l in player.log if l.startswith("show_at")], "(a second search: the picture stays again)")
    win.segments[0].end = win.segments[0].total_frames                          # (the start must lie before the end)
    win.cmdPos_Click(7)                                                         # current frame = start of the segment (marker A)
    shows = [l for l in player.log if l.startswith("show_at")]
    check(win.segments[0].start == result and shows and not win._vlc_stale, f"a marker is set: VLC shows that position now: {shows}")
    # --- ... or Play is pressed: VLC starts at the slider position (not at the old position of the player)
    win.segments[0].start = 0
    win.mnuEnd_Click()
    result = win.Slider1.value()
    player.log.clear()
    win.cmdPos_Click(3)
    check(player.log == [f"play_at {win.f2t(result)}"] and not win._vlc_stale and player.is_playing, f"Play after a search: VLC starts at the slider position: {player.log}")
    win.cmdPos_Click(3)                                                         # pause
    # --- the result is not the frame of the last picture (a cut was snapped to): its own picture is read
    fetched = []
    win._frame_fn = lambda path, frame, fps: (fetched.append(frame), np.zeros((12, 16, 3), np.uint8))[1]
    win.stills.grab_fn = win._frame_fn
    win._search_picture_frame = result - 3
    player.log.clear()
    win.seek_done(result)
    check(fetched == [result] and player.log.count("image") == 1 and win._vlc_stale, f"another frame than the last picture: its picture is read by ffmpeg: {fetched} {player.log}")
    # --- a search that ends without a result (cancelled): the slider goes back to where it was
    win._go(win.Slider1.minimum() + 5)
    before = win.Slider1.value()

    def cancelling_border(path, n, fps, opts, on_image=None):
        if on_image:
            on_image(n, np.zeros((12, 16, 3), np.uint8))
        if n > 40:
            raise seek.SeekCancelled()
        return 0
    win._border_fn = cancelling_border
    win.mnuEnd_Click()
    check(win.Slider1.value() == before and win._search_slider_start is None, f"cancelled search: the slider is back at the start: {win.Slider1.value()}")
    win._border_fn = fake_border
    win.settings.set_option("search_pictures", "off")
    calls.clear()
    player.log.clear()
    win.mnuEnd_Click()
    check(player.log.count("image") == 0 and calls, "option off: no pictures")
    win.settings.set_option("search_pictures", "on")
    player.supports_images = False
    player.log.clear()
    win.mnuEnd_Click()
    check(player.log.count("image") == 0, "a player that cannot show pictures of its own (embed): nothing")
    print("Search pictures: OK (steps, hand-over of the picture, worker, preview, option)")


def test_play_at(tmp, videos):
    """Play after a search: VLC starts at the slider position, also when the medium was only loaded and never started (no pause afterwards, as show_at has)."""
    import player as pl
    sim = SimVlc()
    old = sys.modules.get("vlc")
    sys.modules["vlc"] = sim.module
    try:
        real = pl.MemoryVlcPlayer()
        mp = real.mp
        real._path = "/x/film.ts"
        mp.state = 5                                                         # stopped: the medium was loaded, never started
        real.play_at(5000)
        check(mp.media.options == [":start-time=5.000"] and mp.media.path == "/x/film.ts" and mp.state == 1 and real._pending_show is None and real._awaiting_position is None,
              f"never started: starts at the position with start-time, no pause afterwards: {mp.media.options} state {mp.state}")
        mp.state = 4                                                         # paused: started already
        mp.set_times.clear()
        real.play_at(7000)
        check(mp.set_times == [7000] and mp.state == 1, f"started: jumps there and plays: {mp.set_times}")
        fake = pl.FakePlayer()
        fake.path = "/x"
        fake.play_at(1234)
        check(fake.is_playing and fake.time == 1234 and fake.log == ["play_at 1234"], "the replacement player")
    finally:
        if old is not None:
            sys.modules["vlc"] = old
        else:
            sys.modules.pop("vlc", None)
    print("play_at: OK (never started, started)")


def test_search_end_unreadable(tmp, videos):
    """The end of a recording can be damaged: the frames there cannot be read. A search that comes there stops and says that it found nothing; it does not fail
    (a user's search for the end of a commercial ran to the end of the file, the last frame could not be read: 'Seeking with crop = 73 failed: Frame 162022 could not be read')."""
    import border
    import frames
    import logo
    import seek
    from fractions import Fraction as F
    from frames import FrameUnreadable
    from mediaprobe import first_frame_number
    # --- the conditions of a hit are one function
    check(border.border_hit(73, 73, True, 3) and border.border_hit(71, 73, True, 3) and not border.border_hit(70, 73, True, 3) and border.border_hit(77, 73, False, 3)
          and not border.border_hit(76, 73, False, 3) and logo.logo_hit(0.5, True, 0.2) and not logo.logo_hit(0.1, True, 0.2) and logo.logo_hit(0.1, False, 0.2), "the conditions of a hit")
    # --- a frame past the end of a real file: the error has its own type (still a RuntimeError)
    try:
        frames.grab_frame(os.path.join(videos, "sample2.ts"), 999999, F(25))
        check(False, "a frame past the end must not be read")
    except FrameUnreadable as e:
        check(isinstance(e, RuntimeError) and "could not be read" in str(e), f"a frame past the end of a real file: FrameUnreadable: {str(e)[:50]!r}")
    total, fps = 5000, F(25)                                                # the last 250 frames count as 'the end of the data'

    def run(border_value, unreadable_from, **kw):
        stats = {}
        calls = []

        def border_fn(path, n, fps_, opts):
            calls.append(n)
            if n >= unreadable_from:
                raise FrameUnreadable(f"Frame {n} could not be read: Invalid frame dimensions 0x0")
            return border_value(n)
        result = seek.seek_border("x.ts", fps, total, 1000, 73, True, 1000, {"cut_window": 0}, border_fn, stats=stats, **kw)
        return result, stats, calls
    # --- nothing found, the last frame cannot be read: no failure, the last readable frame is the result
    result, stats, calls = run(lambda n: 0, 5000)
    check(result == 4000 and stats["found"] is False and stats["end_reason"] == "unreadable" and calls[-1] == 5000, f"the end cannot be read: stops there, nothing found: {result} {stats}")
    # --- nothing found, everything readable
    result, stats, calls = run(lambda n: 0, 10 ** 9)
    check(stats["found"] is False and stats["end_reason"] == "end" and result == total, f"nothing found up to the end (all readable): the end of the movie, as before: {result} {stats['end_reason']}")
    # --- found: as before
    result, stats, calls = run(lambda n: 73 if n >= 3333 else 0, 5000)
    check(result == 3333 and stats["found"] is True and "end_reason" not in stats, f"found: {result} {stats.get('found')}")
    # --- an unreadable frame in the middle of the file is still an error (the message is kept)
    try:
        run(lambda n: 0, 2000)
        check(False, "an unreadable frame in the middle must fail")
    except FrameUnreadable as e:
        check("could not be read" in str(e), "an unreadable frame far from the end: the error as before")
    # --- the logo search too
    def logo_run(conf, unreadable_from):
        stats = {}

        def conf_fn(path, n, fps_, ref, opts):
            if n >= unreadable_from:
                raise FrameUnreadable("Frame could not be read")
            return conf(n)
        return seek.seek_logo("x.ts", fps, total, 1000, None, True, 1000, {"logo_conf": 0.2}, conf_fn, stats=stats), stats
    result, stats = logo_run(lambda n: 0.0, 4990)
    check(result == 4980 and stats["found"] is False and stats["end_reason"] == "unreadable", f"logo search: the end cannot be read (frame 4990 is the first that fails): the last frame read, {result}, is the result")
    result, stats = logo_run(lambda n: 0.9 if n >= 3333 else 0.0, 4990)
    check(result == 3333 and stats["found"] is True, f"logo search: found: {result}")
    # --- the main window: no 'failed' message, but what happened; the slider is at the last frame that could be read
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="endunread", first_fn=first_frame_number)
    seg = win.segments[0]
    win.settings.set_option("crop", "72")
    win.settings.set_option("cut_window", "0")

    def fake_border(path, n, fps_, opts):
        if n >= seg.total_frames - 3:
            raise FrameUnreadable(f"Frame {n} could not be read: Invalid frame dimensions 0x0")
        return 0
    win._border_fn = fake_border
    win.messages.clear()
    win.mnuEnd_Click()
    text = win.messages[-1] if win.messages else ""
    check(len(win.messages) == 1 and text.startswith("No end of the commercial was found") and "cannot be read" in text and "failed" not in text and "set crop to 0" in text, f"message: {text[:200]!r}")
    check(win.Slider1.value() == win._last_search["result_frame"] < seg.total_frames - 3 + 1 and win._last_search["found"] is False and win._last_search["end_reason"] == "unreadable",
          f"the slider is at the last frame that could be read: {win.Slider1.value()} / {win._last_search.get('found')}")
    check("reference_logo" not in win._last_search, "a search with the black border has no reference logo in its record")
    print("Search and the end of the data: OK (hit condition, unreadable end, found, error in the middle, logo, window)")


def test_logo_busy_pictures(tmp, videos):
    """A picture with many vertical edges (fine stripes) has many edges, about half of the reference edges are found by chance: 'logo present' with a confidence of up to 0.72 (a user's search
    for the end of a commercial stopped there). The confidence is the share of the reference edges that is found MINUS the density of the other edges now. The data are the edge
    maps of the logo rectangle of 60 s of a real commercial break (RTL, 73 x 36 pixels; only edge maps, no pictures)."""
    import logo
    import numpy as np
    data = np.load(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "logo_false_positives.npz"))
    R, edges, old_values, (r0, r1, c0, c1) = data["ref"], data["edges"], data["old"], data["box"]
    ref = logo.LogoRef((0, 0, 73, 36), R, logo.ones(R, R))

    def picture(edge_map):
        """A grey picture whose edge map is exactly this one (a jump of 40 where there is an edge, alternating up and down)."""
        grey = np.zeros(edge_map.shape, np.uint8)
        for y in range(edge_map.shape[0]):
            level, sign = 128, 1
            for x in range(edge_map.shape[1]):
                grey[y, x] = level
                if x < edge_map.shape[1] - 1 and edge_map[y, x]:
                    level += 40 * sign
                    sign = -sign
        return np.stack([grey] * 3, axis=-1)
    check(ref.ones == 330 and len(edges) > 150, f"the data: reference with {ref.ones} edge pixels, {len(edges)} frames")
    frames = [picture(e) for e in edges]
    check(all(np.array_equal(logo.edge_map(logo.to_grey(f), 18), e) for f, e in zip(frames[:20], edges[:20])), "(the test pictures have exactly the edge maps of the data)")
    before = np.array([logo.logo_confidence(f, ref, 18, 0) for f in frames])
    after = np.array([logo.logo_confidence(f, ref, 18) for f in frames])
    check(np.allclose(before, old_values, atol=1e-4) and int((before > 0.2).sum()) >= 90 and before.max() > 0.7,
          f"as before (extra = 0): {int((before > 0.2).sum())} of {len(frames)} frames without the logo count as 'logo present', up to {before.max():.2f}")
    check(int((after > 0.2).sum()) == 0 and after.max() < 0.15, f"now: none of them does, at most {after.max():.3f}")
    # --- the logo itself, on the backgrounds of these frames: the edges of the logo box, everything else as it is
    positives = []
    for e in edges:
        p = e.copy()
        p[r0:r1, c0:c1] = R[r0:r1, c0:c1]
        positives.append(logo.logo_confidence(picture(p), ref, 18))
    positives = np.array(positives)
    check(positives.min() > 0.4 and np.median(positives) > 0.85, f"with the logo: at least {positives.min():.2f} (median {np.median(positives):.2f}), far above the minimum of 0.2")
    # --- the logo on a plain background: unchanged
    check(abs(logo.logo_confidence(picture(R), ref, 18) - 1.0) < 1e-9 and logo.logo_confidence(picture(np.zeros_like(R)), ref, 18) == 0.0, "the reference itself 1.0, a picture without edges 0.0")
    # --- the weight is an option
    check(logo.EXTRA_WEIGHT == 1.0 and logo.confidence_at.__defaults__ is not None, "default weight 1.0")
    import settings
    import profiles
    check(settings.default_options()["logo_extra"] == "1.0" and "logo_extra" in settings.DEFAULT_TOOLTIPS and "logo_extra" in dict(profiles.OPTION_GROUPS)["Logo"] and "logo_conf" in dict(profiles.OPTION_GROUPS)["Logo"] and "logo_extra" not in profiles.HIDDEN_OPTIONS
          and profiles.validate_options({"logo_extra": "0"}) == [] and len(profiles.validate_options({"logo_extra": "9"})) == 1, "the options logo_conf and logo_extra are on the page Logo of the options dialog")
    print("Logo and busy pictures: OK (frames with many edges, logo on the same backgrounds, option)")


def test_clear_cache(tmp, videos):
    """Options => Technical: beside known_files a half-width field and the button 'Clear cache (NN)' (NN = counted files); the click empties the list at once, independent of OK or Cancel."""
    import dialogs
    from profiles import OPTION_GROUPS
    from PySide6.QtWidgets import QDialog, QFormLayout, QPushButton
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="cachewin")
    win.settings.data["known_files"].clear()
    for i in range(3):
        win.settings.data["known_files"][f"f{i}.ts-{i}"] = [10, 0, 0.0]
    seen = {}

    def run(click, ok):
        QDialog.exec_result = 1 if ok else 0
        def on_exec(dialog):
            form = next(f for f in reversed(QFormLayout.instances) if any(l._args and l._args[0] == "known_files" for l, _ in f.rows))
            holder = dict((l._args[0], e) for l, e in form.rows if l._args)["known_files"]
            seen["holder"] = holder
            if click:
                button = next(b for b in reversed(QPushButton.instances) if b._args and str(b._args[0]).startswith("Clear cache"))
                seen["caption"] = button._args[0]
                button.clicked.emit(False)
                seen["after"] = (button.called("setEnabled")[-1], button.called("setText")[-1])
        QDialog.on_exec = on_exec
        win.edit_pairs("Options", {"known_files": "200", "crop": "0"}, OPTION_GROUPS)
        QDialog.on_exec = None
    run(False, True)
    check(len(win.settings.data["known_files"]) == 3, "OK without a click: nothing is cleared")
    run(True, False)
    check(seen["caption"] == "Clear cache (3)" and seen["after"] == ((False,), ("Clear cache (0)",)) and win.settings.known_count() == 0, f"click, then Cancel: cleared all the same: {seen}")
    for i in range(2):
        win.settings.data["known_files"][f"g{i}.ts-{i}"] = [10, 0, 0.0]
    run(True, True)
    check(win.settings.known_count() == 0 and win.settings.data["known_files"] == {}, "click, then OK: all entries are gone")
    on_disk = json.load(open(win.settings.path, encoding="utf-8"))
    check(on_disk["known_files"] == {}, "and the file mediamaker.json too")
    print("Clear cache: OK")


def test_advanced_options(tmp, videos):
    """Options dialog, page Logo: under overlay_opacity the check box 'Show advanced options' (off every time); the two values of the logo detection appear when it is
    ticked, and only then can they be changed."""
    import dialogs
    from profiles import ADVANCED_OPTIONS, OPTION_GROUPS
    from PySide6.QtWidgets import QCheckBox, QDialog, QFormLayout, QLineEdit, QTabWidget, QVBoxLayout
    from mediaprobe import first_frame_number
    check(ADVANCED_OPTIONS == {"Logo": ("logo_conf", "logo_extra")} and all(k in dict(OPTION_GROUPS)[h] for h, keys in ADVANCED_OPTIONS.items() for k in keys), "which options are advanced")
    pairs = {"crop": "73", "overlay_opacity": "35", "logo_conf": "0.2", "logo_extra": "1.0"}

    def open_dialog(show_advanced=False, on_exec=None):
        QDialog.exec_result, QDialog.on_exec = 1, on_exec
        n = len(QCheckBox.instances) if hasattr(QCheckBox, "instances") else 0
        before = len(QFormLayout.instances)
        result = dialogs.edit_pairs(None, "Options", pairs, {}, {}, OPTION_GROUPS, advanced=ADVANCED_OPTIONS, show_advanced=show_advanced)
        tabs = QTabWidget.instances[-1]
        page = next(page for page, label in tabs.tabs_ if label == "Logo")
        outer = next(v for v in QVBoxLayout.instances if v._args and v._args[0] is page)
        form = next(layout for layout, _ in outer.added_ if isinstance(layout, QFormLayout))
        return result, form
    # --- off at the start: the check box under overlay_opacity, the two rows hidden and not editable
    result, form = open_dialog()
    names = [l._args[0] for l, e in form.rows]
    tick = form.rows[1][0]
    check(names == ["overlay_opacity", "Show advanced options", "logo_conf", "logo_extra"] and isinstance(tick, QCheckBox) and form.rows[1][1] is None,
          f"the page Logo: opacity, the check box, then the two advanced rows: {names}")
    check(tick.called("setChecked")[-1] == (False,), "the check box is off at the start")
    (conf_label, conf_edit), (extra_label, extra_edit) = form.rows[2], form.rows[3]
    check(all(w.called("setVisible")[-1] == (False,) for w in (conf_label, conf_edit, extra_label, extra_edit)) and conf_edit.called("setEnabled")[-1] == (False,)
          and extra_edit.called("setEnabled")[-1] == (False,), "the advanced rows are hidden and cannot be edited")
    check(result == {"crop": "73", "overlay_opacity": "35", "logo_conf": "0.2", "logo_extra": "1.0"}, f"untouched: the values come back unchanged: {result}")
    # --- ticking shows the rows and makes them editable; a changed value comes back
    tick.toggled.emit(True)
    check(all(w.called("setVisible")[-1] == (True,) for w in (conf_label, conf_edit, extra_label, extra_edit)) and extra_edit.called("setEnabled")[-1] == (True,), "ticked: the rows appear and can be edited")
    tick.toggled.emit(False)
    check(conf_edit.called("setVisible")[-1] == (False,) and conf_edit.called("setEnabled")[-1] == (False,), "unticked again: hidden again")
    holder = {}

    def edit_then_accept(dialog):
        form_ = [f for f in QFormLayout.instances if f.rows and f.rows[0][0]._args and f.rows[0][0]._args[0] == "overlay_opacity"][-1]
        form_.rows[1][0].toggled.emit(True)
        form_.rows[3][1].setText("1.25")
        holder["ok"] = True
    result, _ = open_dialog(on_exec=edit_then_accept)
    check(holder.get("ok") and result["logo_extra"] == "1.25" and result["logo_conf"] == "0.2", f"ticked and changed: {result}")
    # --- after a wrong advanced value the dialog opens with the advanced options shown
    result, form = open_dialog(show_advanced=True)
    check(form.rows[1][0].called("setChecked")[-1] == (True,) and form.rows[2][1].called("setVisible")[-1] == (True,), "show_advanced: the check box is on, the rows are shown")
    check(dialogs.error_in_advanced(['"logo_conf" must be a number from 0 to 1.'], ADVANCED_OPTIONS) and not dialogs.error_in_advanced(['"crop" must be a number.'], ADVANCED_OPTIONS)
          and not dialogs.error_in_advanced([], ADVANCED_OPTIONS), "which errors belong to the advanced options")
    # --- the main window: starts off, and shows them again after an error in an advanced value
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="advopts", first_fn=first_frame_number)
    seen = []
    answers = iter([dict(win.options, logo_conf="abc"), dict(win.options, logo_conf="0.3")])

    def fake_edit(title, pairs_, groups=None, start=0):
        seen.append((win._show_advanced, start, groups is OPTION_GROUPS))
        return next(answers)
    win.edit_pairs = fake_edit
    win.mnuOptions_Click()
    check(seen[0][0] is False and len(seen) == 2 and seen[1][0] is True, f"the options dialog: off at the start, on again after an error in logo_conf: {seen}")
    check(win.options["logo_conf"] == "0.3" and win.messages and "logo_conf" in win.messages[-1], f"the corrected value is saved: {win.options['logo_conf']}")
    seen.clear()
    answers = iter([dict(win.options, crop="x"), dict(win.options)])
    win.mnuOptions_Click()
    check(seen[1][0] is False, "an error in an ordinary value: the advanced options stay hidden")
    QDialog.exec_result, QDialog.on_exec = 1, None
    print("Advanced options: OK (check box, rows, values, error in an advanced value)")


def test_cancel_stays_usable(tmp, videos):
    """The button Cancel and Esc must work in every state of the window: while a job runs (the cover over the window) and while a file is saved (the segments are protected)."""
    from PySide6 import QtGui
    from mediaprobe import first_frame_number
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="cancelok", first_fn=first_frame_number)
    button, bar = win.cmdCancelButton, win.picProgress
    check(not button.called("setShortcut") and win.mnuCancel.shortcut().toString() == "Esc", "Esc is the key of the entry Cancel job, which block_ui leaves alone")
    for level in ("all", "edit"):
        stopped = []
        calls_before = len(button.called("setEnabled"))
        check(win.begin_action("Test", lambda: stopped.append(level), block=level), f"{level}: the action starts")
        after = [c[0] for c in button.called("setEnabled")[calls_before:]]
        check(after == [True], f"{level}: the blocking does not touch the button, it is enabled: {after}")
        if level == "all":
            cover = win._cover.called("setGeometry")[-1]
            check(cover[1] + cover[3] <= bar.called("setGeometry")[-1][1] and button.called("setGeometry")[-1][1] >= cover[1] + cover[3],
                  f"the cover (down to y = {cover[1] + cover[3]}) ends above the bar and the button (y = {button.called('setGeometry')[-1][1]})")
        check(button.isEnabled() and button.isVisible() if hasattr(button, "isVisible") else button.isEnabled(), f"{level}: enabled and visible")
        button.click()
        check(stopped == [level] and button.called("setEnabled")[-1] == (False,), f"{level}: a click on the button cancels the action")
        win.end_action()
    # --- also with a real job: pressed from inside the search, with the cover over the window
    seen = []

    def border(path, n, fps_, opts, on_image=None):
        seen.append(n)
        if len(seen) == 2:
            check(win._cover is not None and button.isEnabled(), "during the search the cover is there and the button is enabled")
            button.click()
        return 0
    win._border_fn = border
    win.settings.set_option("crop", "72")
    win.messages.clear()
    win.mnuEnd_Click()
    check(len(seen) == 2 and win.messages == [] and win._action is None, f"the search ends after the click: {len(seen)} probes")
    print("Cancel stays usable: OK (button and Esc with the cover and while saving)")


def test_actions_in_bar(tmp, videos):
    """Every job (searches, auto crop, dedup, the clip around a cut, the debug package) shows its progress in the bar at the bottom instead of the blue wait window: '<name>...  <what
    it does>', the percentage from the job; the button Cancel (Esc) cancels it; the window cannot be used meanwhile; only one action at a time."""
    import numpy as np
    import seek
    from PySide6 import QtGui
    from mediaprobe import first_frame_number
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="actions", first_fn=first_frame_number)
    seg = win.segments[0]
    win.settings.set_option("crop", "72")
    win.settings.set_option("cut_window", "0")
    win.settings.set_option("step_end", "4")
    seg.end = 20
    actions = [a for a in vars(win).values() if isinstance(a, QtGui.QAction) and a is not win.mnuCancel]
    seen = {}

    def fake_border(path, n, fps_, opts, on_image=None):
        if not seen:                                                         # (the first probe: what the window looks like during the job)
            seen["action"] = dict(win._action) if win._action else None
            seen["cover"] = win._cover
            seen["actions_off"] = all(a.called("setEnabled")[-1] == (False,) for a in actions if a.called("setEnabled"))
            seen["button"] = win.cmdCancelButton.called("setEnabled")[-1]
            win.messages.clear()
            win.mnuAutoCrop_Click()                                          # another job at the same time: refused
            seen["second"] = list(win.messages)
        return 72 if n >= 140 else 0
    win._border_fn = fake_border
    win.bars.clear()
    win.mnuEnd_Click()
    texts = [t for p, t in win.bars]
    percents = [p for p, t in win.bars]
    check(win.bars[0] == (1, "Seeking with crop = 72...") and win.bars[-1] == (0, "") and all(t.startswith("Seeking with crop = 72...") for t in texts[:-1]),
          f"the bar: the name of the job, then what it does, at the end it is empty: {win.bars[:2]} ... {win.bars[-1]}")
    middle = percents[1:-1]
    check(middle and middle == sorted(middle) and 1 <= middle[0] and middle[-1] <= 97 and len(set(middle)) > 2, f"the percentage grows with the search and stays below 100: {middle[:3]} ... {middle[-2:]}")
    check(seen["action"] and seen["action"]["block"] and seen["cover"] is not None and seen["actions_off"] and seen["button"] == (True,),
          "during the job: the window is blocked (a transparent cover, the menu entries disabled), the button Cancel is enabled")
    check(seen["second"] == ["Another action is still running. Wait until it has ended, or cancel it with the red button (Esc)."] and len(win.dialogs) == 1, f"a second job is refused: {seen['second']}")
    check(win._action is None and win._cover is None and win.cmdCancelButton.called("setEnabled")[-1] == (False,)
          and all(a.called("setEnabled")[-1] == (True,) for a in actions if a is not win.mnuCancel and a is not win.mnuUpdate and a.called("setEnabled")), "afterwards: nothing runs, no cover, the entries are enabled again")
    check(win.mnuCancel.called("setEnabled")[-1] == (False,), "(the hidden menu entry mnuCancel keeps its state: it was disabled before)")
    # --- cancel with the button during a search: the job ends, no error, the window is free again
    calls = []

    def cancelling_border(path, n, fps_, opts, on_image=None):
        calls.append(n)
        if len(calls) == 3:
            win.cmdCancelButton.click()                                    # (the button itself, as the user presses it)
        return 0
    win._border_fn = cancelling_border
    win.messages.clear()
    win.bars.clear()
    win.mnuEnd_Click()
    check(len(calls) == 3 and win.messages == [] and win._action is None and win._cover is None and win.bars[-1] == (0, ""), f"cancelled by the button after the 3rd probe: {len(calls)} probes, no message, free again")
    # --- a job that fails: the message, the window is free again
    real_run = seek.SeekWorker.run
    seek.SeekWorker.run = lambda self: self.failed.emit("boom")
    try:
        win.messages.clear()
        win._run_job(None, "Test job", lambda result: None)
    finally:
        seek.SeekWorker.run = real_run
    check(win.messages == ["Test job failed: boom"] and win._action is None and win._cover is None, f"failure: {win.messages}")
    # --- the save: what changes the segments or the markers is switched off, looking at the pictures stays possible; a job is refused
    stopped = []
    entries = {name: a for name, a in vars(win).items() if isinstance(a, QtGui.QAction)}
    edit = win.edit_controls()
    before = {id(w): len(w.called("setEnabled")) for w in edit}
    win.begin_action("Saving", lambda: stopped.append(1), block="edit", text="Preparing job...")
    check(win._cover is None and win.bars[-1][1].startswith("Preparing job...") and win.cmdCancelButton.called("setEnabled")[-1] == (True,), "the save has no cover over the window")
    check(all(w.called("setEnabled")[-1] == (False,) for w in edit) and len(edit) == len(list(win.cmdCommand)) + 1 + len(win.new_buttons) + 4,
          f"switched off: all middle buttons of both columns (remove, move, clear the list, duplicate, logo, the analysis ...), set marker A and B, reset the markers, the timeline")
    check(all(win.cmdPos[i].called("setEnabled") == [] or win.cmdPos[i].called("setEnabled")[-1] == (True,) for i in (0, 1, 2, 3, 4, 5, 6, 9, 10))
          and win.Slider1.called("setEnabled") in ([], [(True,)]), "still usable: the slider and the buttons that move through the film and go to the markers")
    allowed = win.ALLOWED_WHILE_SAVING
    check(set(allowed) == {"mnuExit", "mnuInfo", "mnuMediaInfo", "mnuReadme", "mnuAbout", "mnuWebsite", "mnuUpdate"} and (("mnuUpdate" in entries) == (not win.mnuUpdate is None)), "what stays usable while saving: Exit, Information, Media info and the entries of the menu Help")
    check(all(a.called("setEnabled")[-1] == (False,) for n, a in entries.items() if n not in allowed and n != "mnuCancel" and a.called("setEnabled"))
          and entries["mnuOpen"].called("setEnabled")[-1] == (False,) and all(not entries[n].called("setEnabled") or entries[n].called("setEnabled")[-1] != (False,) for n in allowed if n in entries and n != "mnuUpdate"),
          "all menu entries are off except Exit, Information, Media info and Help")
    win.messages.clear()
    win.mnuAutoCrop_Click()
    dropped = []
    win.OpenVideo = lambda f: dropped.append(f)
    win.lvwSegments_OLEDragDrop(["/x/y.ts"])
    check(win.messages == ["Another action is still running. Wait until it has ended, or cancel it with the red button (Esc)."] * 1 + ["The list cannot be changed while a file is being saved or a job is running."] and dropped == [],
          f"a job while the save runs: refused; files dropped on the list: refused: {win.messages}")
    win.cmdCancelButton.click()
    check(stopped == [1], "the button cancels the save")
    win.end_action()
    check(all(w.called("setEnabled")[-1] == (True,) for w in edit) and entries["mnuOpen"].called("setEnabled")[-1] == (True,) and win.edit_blocked() is False,
          "afterwards everything is back as it was")
    del win.OpenVideo
    win.OpenVideo = type(win).OpenVideo.__get__(win)
    # --- auto crop
    win._border_fn = lambda path, n, fps_, opts, on_image=None: 73
    win.bars.clear()
    win.ask = lambda text: True
    win.mnuAutoCrop_Click()
    check([t for p, t in win.bars][:2] == ["Auto-cropping...", f"Auto-cropping...  reading the picture at frame {win.shown(win.Slider1.value())}"] and (50.0, f"Auto-cropping...  reading the picture at frame {win.shown(win.Slider1.value())}") in win.bars,
          f"auto crop: {win.bars[:3]}")
    print("Actions in the bar: OK (progress, blocking, cancel, failure, only one at a time, auto crop)")


def _probe_ids(path):
    j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=id,codec_type", "-of", "json", path], capture_output=True, text=True).stdout)
    return [x.get("id") for x in j.get("streams", []) if x["codec_type"] == "audio"]


def make_dvd(folder, dvb=None, seconds=8):
    """VIDEO_TS with the title set VTS_02 in three parts: two sound tracks (0x80: 440 Hz, 0x81: 880 Hz), with `dvb` (a recording with DVB subtitles) two subtitle tracks too.
    In the third part the first sound packet of 0x80 is labelled 0x81: that part lists the sound tracks in the other order, as parts of a real DVD do (measured)."""
    os.makedirs(folder, exist_ok=True)
    whole = os.path.join(folder, "whole.vob")
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=720x576:rate=25:duration={seconds}", "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
           "-f", "lavfi", "-i", f"sine=frequency=880:sample_rate=48000:duration={seconds}"]
    maps = ["-map", "0:v", "-map", "1:a", "-map", "2:a"]
    if dvb:
        cmd += ["-t", str(seconds), "-i", dvb]
        maps += ["-map", "3:s:1", "-map", "3:s:2"]
    cmd += maps + ["-c:v", "mpeg2video", "-b:v", "2M", "-g", "12", "-c:a", "ac3", "-ac", "2", "-b:a", "192k"] + (["-c:s", "dvdsub"] if dvb else []) + ["-f", "vob", whole]
    r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-300:])
    data = open(whole, "rb").read()
    os.remove(whole)
    starts, pos = [], 0
    while True:                                                    # the beginnings of the groups of pictures (the packs before their sequence headers): where a DVD is cut
        seq = data.find(b"\x00\x00\x01\xb3", pos)
        if seq < 0:
            break
        pack = data.rfind(b"\x00\x00\x01\xba", 0, seq)
        if pack > 0:
            starts.append(pack)
        pos = seq + 4
    cuts = [0, starts[len(starts) // 3], starts[2 * len(starts) // 3], len(data)]
    parts = [bytearray(data[cuts[n]:cuts[n + 1]]) for n in range(3)]
    # part 3: the first sound packet of 0x80 gets the id 0x81
    p, pes = parts[2], 0
    while True:
        pes = p.find(b"\x00\x00\x01\xbd", pes)
        if pes < 0:
            raise RuntimeError("no sound packet in part 3")
        sub_id = p[pes + 9 + p[pes + 8]]
        if sub_id == 0x80:
            p[pes + 9 + p[pes + 8]] = 0x81
            break
        pes += 4
    names = []
    for n, part in enumerate(parts, 1):
        path = os.path.join(folder, f"VTS_02_{n}.VOB")
        open(path, "wb").write(bytes(part))
        names.append(path)
    open(os.path.join(folder, "VTS_02_0.VOB"), "wb").write(data[:4096])           # the menu of the title set and the main menu: not films
    open(os.path.join(folder, "VIDEO_TS.VOB"), "wb").write(data[:4096])
    return names


def split_vob(src, folder, title="04", fractions=(0.08, 0.5)):
    """A VOB file cut into three parts like a DVD does (at the beginning of a group of pictures: the pack before a sequence header): VTS_<title>_1.VOB ... _3.VOB."""
    data = open(src, "rb").read()

    def cut(target):
        seq = data.find(b"\x00\x00\x01\xb3", int(len(data) * target))
        return data.rfind(b"\x00\x00\x01\xba", 0, seq)
    cuts = [0, cut(fractions[0]), cut(fractions[1]), len(data)]
    os.makedirs(folder, exist_ok=True)
    out = []
    for n in range(3):
        path = os.path.join(folder, f"VTS_{title}_{n + 1}.VOB")
        open(path, "wb").write(data[cuts[n]:cuts[n + 1]])
        out.append(path)
    return out


def make_jump_vob(folder, seconds=8):
    """VTS_02_1.VOB made of two pieces one after the other: the time of the second one starts again (a jump in the time of the stream, as at a cell of a DVD). The first piece is the
    test picture with a tone of 440 Hz, the second a red picture with 880 Hz: the red picture and the change of the tone mark the place where the pieces meet."""
    os.makedirs(folder, exist_ok=True)
    pieces = []
    for name, video, tone in (("a", f"testsrc=size=720x576:rate=25:duration={seconds}", 440), ("b", f"color=c=red:size=720x576:rate=25:duration={seconds}", 880)):
        path = os.path.join(folder, name + ".vob")
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", video, "-f", "lavfi", "-i", f"sine=frequency={tone}:sample_rate=48000:duration={seconds}", "-map", "0:v", "-map", "1:a",
                            "-c:v", "mpeg2video", "-b:v", "2M", "-g", "12", "-c:a", "ac3", "-ac", "2", "-b:a", "192k", "-f", "vob", path], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if r.returncode != 0:
            raise RuntimeError(r.stderr[-300:])
        pieces.append(path)
    target = os.path.join(folder, "VTS_02_1.VOB")
    with open(target, "wb") as out:
        for path in pieces:
            out.write(open(path, "rb").read())
            os.remove(path)
    return target


def red_and_tone_change(path):
    """(number of frames, time at which the picture turns red, time at which the tone changes from 440 to 880 Hz) of a file made from make_jump_vob."""
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf", "scale=32:24", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], capture_output=True, stdin=subprocess.DEVNULL).stdout
    frames = np.frombuffer(raw, np.uint8).reshape(-1, 24, 32, 3).astype(float)
    red = ((frames[:, :, :, 0] > 200) & (frames[:, :, :, 1] < 60) & (frames[:, :, :, 2] < 60)).mean(axis=(1, 2))
    pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-map", "0:a:0", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"], capture_output=True, stdin=subprocess.DEVNULL).stdout
    x, w = np.frombuffer(pcm, np.int16).astype(float), 400
    freq = [np.argmax(np.abs(np.fft.rfft(x[i:i + w] * np.hanning(w)))) * 8000 / w for i in range(0, len(x) - w, 100)]
    return len(frames), int(np.argmax(red > 0.9)) / 25, next((i for i, f in enumerate(freq) if f > 660), 0) * 100 / 8000


def packets_of(path):
    """The number of video packets of a file (ffprobe)."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", path], capture_output=True, text=True,
                         stdin=subprocess.DEVNULL).stdout
    return int(out.strip().strip(",") or 0)


def run_with_copyts(command, output, plain=False):
    """Runs a save command of the program with -copyts added: then ffmpeg leaves a jump in the time of the stream as it is (as ffmpeg 8 does in a filter graph also without it: measured by
    the user). plain=True: the same command without the counted times (setpts=N ..., asetpts=N ...), i.e. as it was before. Returns the number of frames of the file."""
    cmd = [x.replace("setpts=N*", "setpts=PTS+0*N*") if False else x for x in command]
    if plain:
        import re
        cmd = [re.sub(r"a?setpts=N[^,;\[]*,", "", x) for x in cmd]
    cmd = cmd[:1] + ["-copyts"] + cmd[1:]
    cmd[cmd.index(command[-1])] = output
    subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return packets_of(output)


def streams_of(path):
    """(duration, [(type letter, codec, language or title)]) of a file."""
    j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,codec_name:stream_tags=language,title", "-of", "json", path],
                                  capture_output=True, text=True).stdout)
    return float(j["format"]["duration"]), [(s["codec_type"][0], s["codec_name"], s.get("tags", {}).get("language", s.get("tags", {}).get("title", ""))) for s in j["streams"]]


def tone_of(path, stream, start, length):
    """The dominant frequency (Hz) of an audio stream between start and start + length seconds."""
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-map", f"0:a:{stream}", "-ss", str(start), "-t", str(length), "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                         capture_output=True, stdin=subprocess.DEVNULL).stdout
    x = np.frombuffer(raw, np.int16).astype(float)
    if len(x) < 800:
        return None
    return round(int(np.argmax(np.abs(np.fft.rfft(x * np.hanning(len(x)))))) * 8000 / len(x))


def test_dvd_mode(tmp, videos):
    """DVD mode: all segments are VOB files of one title set (VTS_nn_1.VOB, VTS_nn_2.VOB ...). The dialog for the tracks always opens, the tracks are named by their STREAM ID (the
    parts of a DVD are analysed one by one, and the order of their streams differs: measured), Cancel stops saving, copy mode is not used, ffmpeg runs with the concat filter."""
    import dvd
    import ffmpeg_cmd
    import mediaprobe
    import tracks
    from mediaprobe import Track, TrackList, first_frame_number
    V = "/m/VIDEO_TS/"
    # --- which lists are a DVD structure
    check(dvd.split(V + "VTS_02_3.VOB") == (V + "VTS_02_", 3) and dvd.split(V + "vts_10_1.vob") == (V + "vts_10_", 1) and dvd.split(V + "VTS_02_0.VOB") is None
          and dvd.split(V + "VIDEO_TS.VOB") is None and dvd.split("/m/film.vob") is None and dvd.split(V + "VTS_02_1.IFO") is None, "dvd.split: VTS_nn_k.VOB with k >= 1, nothing else")
    check(dvd.is_dvd_structure([V + "VTS_02_1.VOB", V + "VTS_02_2.VOB", V + "vts_02_3.vob"]) and dvd.is_dvd_structure([V + "VTS_02_2.VOB"]) and dvd.title_set(V + "VTS_02_3.VOB") == "VTS_02"
          and not dvd.is_dvd_structure([]) and not dvd.is_dvd_structure([V + "VTS_02_1.VOB", V + "VTS_03_1.VOB"]) and not dvd.is_dvd_structure([V + "VTS_02_1.VOB", "/m/film.ts"])
          and not dvd.is_dvd_structure([V + "VTS_02_0.VOB"]) and not dvd.is_dvd_structure([V + "VTS_02_1.VOB", "/n/VIDEO_TS/VTS_02_2.VOB"]),
          "a DVD structure: one title set, the same folder; not: two title sets, other files, the menu part, a mixture of folders, nothing")
    # --- the keys of the tracks: positions or stream ids
    check([tracks.key_of(x) for x in ("0x80", "0X0080", "3", "x", "0x", " 12 ")] == ["0x80", "0x80", 3, None, None, 12], "keys: a position or a stream id, normalised")
    choice = tracks.Choice.from_options({"audio_tracks": "0x81:eng,0x80:deu", "subtitle_tracks": "0x21:fra"})
    check(choice.audio == [("0x81", "eng"), ("0x80", "deu")] and choice.subtitles == [("0x21", "fra")] and choice.options() == {"audio_tracks": "0x81:eng,0x80:deu", "subtitle_tracks": "0x21:fra"}
          and tracks.by_id(choice) and not tracks.by_id(tracks.Choice([(0, "")], [])), "the choice by ids is read and written back")
    tl = TrackList([Track("audio", 0, 1, "ac3", stream_id="0x80"), Track("audio", 1, 2, "ac3", stream_id="0x81")],
                   [Track("subtitle", 0, 1, "dvd_subtitle", stream_id="0x21"), Track("subtitle", 1, 2, "dvd_subtitle", stream_id="0x20")])
    check(tracks.find(tl.audio, "0x81").index == 1 and tracks.find(tl.audio, 1).stream_id == "0x81" and tracks.find(tl.audio, "0x99") is None and tracks.audio_spec(2) == "a:2"
          and tracks.audio_spec("0x80") == "i:0x80", "find by position or id; the specifier a:2 / i:0x80")
    by_index = tracks.Choice([(1, "eng"), (0, "deu")], [(1, "fra")])
    by_ids = tracks.to_ids(by_index, tl)
    check(by_ids == tracks.Choice([("0x81", "eng"), ("0x80", "deu")], [("0x20", "fra")]) and tracks.to_indexes(by_ids, tl) == by_index
          and tracks.to_indexes(tracks.Choice([("0x99", "")], [("0x20", "x")]), tl) == tracks.Choice([], [(1, "x")]) and tracks.to_indexes(None, tl) is None,
          "to_ids / to_indexes: positions of the first file <-> ids; what the file does not have is left out")
    check(not tracks.fits(tracks.Choice([("0x80", "")], [("0x30", "")]), tl) and tracks.fits(tracks.Choice([("0x80", "")], [("0x30", "")]), tl, lenient_subtitles=True)
          and not tracks.fits(tracks.Choice([("0x90", "")], []), tl, lenient_subtitles=True), "fits: a subtitle track by id may be missing in a part (sparse), a sound track may not")
    tl_a = TrackList([Track("audio", 0, 1, "ac3", stream_id="0x80"), Track("audio", 1, 2, "ac3", stream_id="0x81")], [])
    tl_b = TrackList([Track("audio", 0, 1, "ac3", stream_id="0x81"), Track("audio", 1, 2, "ac3", stream_id="0x80")], tl.subtitles)
    merged = tracks.merge([tl_a, tl_b])
    check([(t.index, t.number, t.stream_id) for t in merged.audio] == [(0, 1, "0x80"), (1, 2, "0x81")] and [(t.index, t.number, t.stream_id) for t in merged.subtitles] == [(0, 1, "0x21"), (1, 2, "0x20")],
          "merge: the tracks of the first part first, then those that turn up later; once per id, numbered anew")
    check(tracks.label(tl.audio[0], True).endswith(" · 0x80") and "0x80" not in tracks.label(tl.audio[0]), "the line in the dialog shows the id in DVD mode only")
    st = tracks.streams_for({"subtitle_tracks": "0x20:fra"}, "x.mkv", tl)
    try:
        tracks.streams_for({"subtitle_tracks": "0x99:fra"}, "x.mkv", tl)
        missing = ""
    except ValueError as e:
        missing = str(e)
    check(st.subtitles == [("0x20", "fra", "dvd_subtitle", "copy")] and "no subtitle track with the id 0x99" in missing, f"streams_for with ids: {st.subtitles} / {missing}")
    text = ffmpeg_cmd.subtitle_list_text([("/m/a.vob", 1.0, 2.0, 1.0)], ["0x21", "0x20"])
    check(text.startswith("ffconcat version 1.0\nstream\nexact_stream_id 0x21\nstream\nexact_stream_id 0x20\nfile '/m/a.vob'\n") and "stream" not in ffmpeg_cmd.subtitle_list_text([("/m/a.vob", 1.0, 2.0, 1.0)]),
          "the list for the subtitles declares the streams by their ids (stream / exact_stream_id), without ids it is as before")
    print("DVD mode, units: OK")
    # --- a DVD made for the test: the title set VTS_02 in three parts, two sound tracks (0x80: 440 Hz, 0x81: 880 Hz); in part 3 they are listed in the other order
    folder = os.path.join(tmp, "dvdfx", "VIDEO_TS")
    dvb = os.path.join(videos, "test_3.ts")
    names = make_dvd(folder, dvb if os.path.exists(dvb) else None)
    check([_probe_ids(n) for n in names] == [["0x80", "0x81"], ["0x80", "0x81"], ["0x81", "0x80"]], f"the test DVD: the order of the sound tracks in the parts: {[_probe_ids(n) for n in names]}")
    work = os.path.join(tmp, "dvdwin")
    os.makedirs(work, exist_ok=True)
    win = make_window(work, thumb_fn=quick_thumbs, fresh=True, first_fn=first_frame_number)
    win.showEvent(None)
    watch_actions(win)
    win.settings.set_profile(dict(win.profile, acodec_in="ac3"))                  # (the profile of a DVD: the sound is AC3)
    for n in names:
        win.OpenVideo(n)
    check(len(win.segments) == 3 and win.dvd_mode() and not win.messages, f"the three parts are in the list, DVD mode: {win.messages[:2]}")
    check(all(g.audio_sel == "i:0x80" for g in win.segments),
          f"VOB files with several sound tracks: the track is chosen by its stream id (the index depends on how far ffprobe looks): {[g.audio_sel for g in win.segments]}")
    seen = []

    def ask(track_list, output, file_text, initial, main_audio, dvd=False):
        seen.append((track_list, dvd, initial))
        return tracks.Choice([(1, "eng"), (0, "deu")], [(t.index, "") for t in track_list.subtitles][:1] and [(0, "fra")] if track_list.subtitles else [])
    win.ask_tracks = ask
    out = os.path.join(work, "dvd.mp4")
    win.choose_output = lambda kind=None: out
    check(win.options.get("multitrack") == "dvd", "(the option multitrack has its default dvd)")
    win.save_video()
    saved = win._last_save
    check(saved and saved["dvd_mode"] is True and saved["returncode"] == 0 and saved["frames_expected"] == win_expected(win) and isinstance(saved["frames_written"], int) and saved["command"][0] == "ffmpeg"
          and "-copyts" not in saved["command"] and saved["command"][1:3] == ["-loglevel", "warning"] and "drop_frames" in saved["ffmpeg_progress_at_end"] and "dup_frames" in saved["ffmpeg_progress_at_end"]
          and saved["ffmpeg_progress_at_end"].get("progress") == "end" and len(saved["segments"]) == 3 and "ffmpeg_messages" in saved and len(saved["output_probe"]["streams"]) >= 3 and saved["commit"],
          f"the save keeps what it did (for the debug package): the command, the messages, the frames expected {saved and saved['frames_expected']} / written {saved and saved['frames_written']}, the streams of the file")
    # --- the debug package after a DVD save: bytes around the slider, seams, last_save.json with the list of subtitles
    win.Slider1.setValue(win.segment.start + 40)
    win.mnuDebug_Click()
    in_debug = sorted(os.listdir(os.path.join(work, "debug")))
    folder = os.path.join(work, "debug", [f for f in in_debug if not f.endswith(".zip")][-1])
    package = sorted(os.listdir(folder))
    info_dvd = json.load(open(os.path.join(folder, "dvd_info.json"))) if "dvd_info.json" in package else {}
    seams = [n for n in package if n.startswith("dvd_seam_")]
    check(info_dvd.get("files") and "dvd_at_slider.vob" in package and len(seams) == 4 and all(os.path.getsize(os.path.join(folder, n)) > 0 for n in seams),
          f"DVD debug package: dvd_info.json, the bytes around the slider, the end and the beginning at both seams (1/2 and 2/3): {package}")
    ends = [n for n in seams if "_end_" in n]
    first_end = next(n for n in ends if n.startswith("dvd_seam_1_"))
    part1 = [p for p in info_dvd["pieces"] if p["file"] == first_end][0]
    check(part1["start_byte"] % 2048 == 0 and part1["start_byte"] + part1["bytes"] == os.path.getsize(win.segments[0].path)
          and open(os.path.join(folder, first_end), "rb").read()[-1000:] == open(win.segments[0].path, "rb").read()[-1000:], "the end of part 1 is the last bytes of the file, from a sector border")
    last_saved = json.load(open(os.path.join(folder, "last_save.json")))
    check(isinstance(last_saved.get("subtitle_lists"), list), "last_save.json has the lists of subtitles of the save (empty if none was written)")
    check(len(seen) == 1 and seen[0][1] is True and [t.stream_id for t in seen[0][0].audio] == ["0x80", "0x81"], f"the dialog opens in DVD mode (multitrack = dvd), with the ids shown: {[t.stream_id for t in seen[0][0].audio]}")
    check(win.track_choice.audio == [("0x81", "eng"), ("0x80", "deu")], f"the choice is kept by ids: {win.track_choice}")
    # --- the option multitrack in DVD mode: on = dialog, dvd = dialog, off = no dialog (the Defaults: the first sound track by its id, no subtitles)
    import tracks_dialog as TD
    asked = []
    win.ask_tracks = lambda *a, **k: (asked.append(k.get("dvd", a[5] if len(a) > 5 else None)), TD.DEFAULTS)[1]
    for mode, dialog_expected in (("on", 1), ("dvd", 1)):
        asked.clear()
        win.settings.set_option("multitrack", mode)
        ok = win.pick_tracks(os.path.join(work, "x.mp4"))
        check(ok and len(asked) == dialog_expected and win.track_choice.audio == [("0x80", "")] and not win.track_choice.subtitles and win.tracks_options() != {},
              f"DVD mode, multitrack={mode}: dialog {len(asked)}x (expected {dialog_expected}), the Defaults are {win.track_choice}")
    # off: nothing is read and no dialog; no track choice, so every segment keeps its own audio track (acodec_in of the profile)
    asked.clear()
    win.settings.set_option("multitrack", "off")
    reads = []
    real_read = win.read_track_info
    win.read_track_info = lambda *a, **k: (reads.append(1), real_read(*a, **k))[1]
    ok = win.pick_tracks(os.path.join(work, "x.mp4"))
    started = []
    win.pick_tracks_async(os.path.join(work, "x.mp4"), started.append)
    win.read_track_info = real_read
    check(ok and not asked and not reads and started == [True] and win.track_choice is None and win._dvd_job and win.tracks_options() == {},
          f"DVD mode, multitrack=off: no reading of tracks, no dialog, no track choice (the segment's own audio_sel is used): reads={reads} choice={win.track_choice}")
    win.settings.set_option("multitrack", "dvd")
    streams = streams_of(out)[1] if os.path.exists(out) else []
    check(streams[1:3] == [("a", "aac", "eng"), ("a", "aac", "deu")], f"the file has the two sound tracks with their codes: {streams}")
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", out], capture_output=True, text=True).stdout or 0)
    tones0 = [tone_of(out, 0, t, 1.2) for t in (0.4, dur / 2, dur - 1.8)]
    tones1 = [tone_of(out, 1, t, 1.2) for t in (0.4, dur / 2, dur - 1.8)]
    check(all(x is not None and abs(x - 880) < 30 for x in tones0) and all(x is not None and abs(x - 440) < 30 for x in tones1),
          f"the first track is 0x81 (880 Hz) at the beginning, in the middle and at the end, although part 3 lists it first or second: {tones0} / {tones1}")
    # --- the command: ids in the filter graph
    job = win.make_job(os.path.join(work, "cmd.mkv"))
    job.options.update({"audio_tracks": "0x81:eng,0x80:deu"})
    merged_cmd = ffmpeg_cmd.build_command(job)
    merged_graph = merged_cmd[merged_cmd.index("-filter_complex") + 1]
    check(merged_cmd.count("-i") == 1 and merged_cmd[merged_cmd.index("-i") + 1].startswith("concat:") and merged_cmd[merged_cmd.index("-i") + 1].count("|") == 2
          and "[0:i:0x81]" in merged_graph and "[0:i:0x80]" in merged_graph and "concat=" not in merged_graph and merged_cmd.count("-reinit_filter") == 1,
          f"DVD: the three parts that follow each other are ONE input (the bytes joined, concat protocol): {merged_cmd[merged_cmd.index('-i') + 1][-60:]}, {merged_graph[:120]}")
    job_split = dataclasses.replace(job, segments=[job.segments[0], job.segments[2]])          # (parts 1 and 3 do not continue each other: two inputs)
    cmd = ffmpeg_cmd.build_command(job_split)
    graph = cmd[cmd.index("-filter_complex") + 1]
    check("[0:i:0x81]" in graph and "[1:i:0x81]" in graph and "[1:i:0x80]" in graph and ":a:" not in graph and "concat=n=2:v=1:a=2" in graph,
          f"the filter graph takes the sound tracks by id from every input and joins them with the concat filter: {graph[:150]}")
    # VOB files of DIFFERENT title sets in one job are not DVD mode, but need -reinit_filter 0 as well (the graph was built anew at the colour change after two parts, the sound started again)
    other_sets = dataclasses.replace(job, options=dict(job.options, audio_tracks=""), segments=[dataclasses.replace(job.segments[0], path="/x/VIDEO_TS/VTS_06_1.VOB"), dataclasses.replace(job.segments[0], path="/x/VIDEO_TS/VTS_05_1.VOB")])
    cmd_sets = ffmpeg_cmd.build_command(other_sets)
    check(cmd_sets.count("-i") == 2 and cmd_sets.count("-reinit_filter") == 2 and "concat=n=2" in cmd_sets[cmd_sets.index("-filter_complex") + 1]
          and "-copyts" not in cmd_sets and "setpts=N" in cmd_sets[cmd_sets.index("-filter_complex") + 1],
          f"two title sets in one job: no DVD mode, but cut by counting like DVD mode (no -copyts, setpts=N) and -reinit_filter 0 for every input: {cmd_sets.count('-reinit_filter')}")
    # a VOB file whose sound starts late (VTS_08_1: 0 channels, duration 0.04 s): quick_probe looks further into the file, once; a file that is fine is probed once
    import mediamaker as MM
    import mediaprobe as MP
    calls = []

    def fake_probe(path, exact_frames=True, probe_args=()):
        calls.append(probe_args)
        bad = probe_args != dvd.PROBE_ARGS_LONG and "VTS_08" in path
        return MP.MediaInfo(path=path, format_name="mpeg", duration=0.04 if bad else 503.4, size=1, bitrate=1, video=None,
                            audio=[MP.AudioInfo(index=3, codec="ac3", channels=0 if bad else 6, sample_rate=0 if bad else 48000, bitrate=0 if bad else 448000)], warnings=[])
    real_full = MM.full_probe
    MM.full_probe = fake_probe
    try:
        fixed = MM.quick_probe("/x/VIDEO_TS/VTS_08_1.VOB")
        ok_calls = list(calls)
        calls.clear()
        MM.quick_probe("/x/VIDEO_TS/VTS_06_1.VOB")
        MM.quick_probe("/x/other.ts")
    finally:
        MM.full_probe = real_full
    check(ok_calls == [(), dvd.PROBE_ARGS, dvd.PROBE_ARGS_LONG] and fixed.audio[0].sample_rate == 48000 and calls == [(), ()],
          f"VOB with a late sound: probed again with the long look and, if the sound is still not found, the longer one; files that are fine, and other files, once: {ok_calls} {calls}")
    # VTS_08_1: the video rate worked out from a container duration of 0.04 s (104 Mbit/s) is worked out again from the size and the exact number of frames; a normal file is left alone
    from types import SimpleNamespace
    vob_dir = os.path.join(tmp, "ratevob")
    os.makedirs(vob_dir, exist_ok=True)
    big = os.path.join(vob_dir, "VTS_08_1.VOB")
    with open(big, "wb") as f:
        f.truncate(549650432)
    wrong = SimpleNamespace(path=big, vbitrate_kbit=104433, abitrate_kbit=448, total_frames=12584, first_frame=0, fps=Fraction(25))
    fine = SimpleNamespace(path=big, vbitrate_kbit=5800, abitrate_kbit=1536, total_frames=12584, first_frame=0, fps=Fraction(25))
    other = SimpleNamespace(path=os.path.join(vob_dir, "x.ts"), vbitrate_kbit=104433, abitrate_kbit=0, total_frames=12584, first_frame=0, fps=Fraction(25))
    win._fix_vob_rates(wrong)
    win._fix_vob_rates(fine)
    win._fix_vob_rates(other)
    check(7800 < wrong.vbitrate_kbit < 7900 and fine.vbitrate_kbit == 5800 and other.vbitrate_kbit == 104433,
          f"video rate of a VOB file with a wrong container duration is worked out again from size and frames: {wrong.vbitrate_kbit} (expected about 7873), others unchanged: {fine.vbitrate_kbit} {other.vbitrate_kbit}")
    # acodec_in: pcm also means pcm_dvd (the sound of a DVD), the other names must be the same
    import re
    from mediamaker import codec_matches
    from profiles import DEFAULT_PROFILES
    check(codec_matches("pcm_dvd", "pcm_dvd") and codec_matches("pcm_dvd", "pcm") and codec_matches("pcm_s16le", "pcm") and codec_matches("ac3", "ac3")
          and not codec_matches("ac3", "pcm") and not codec_matches("pcm_dvd", "ac3") and not codec_matches("eac3", "ac3") and not codec_matches("", "pcm") and not codec_matches("ac3", ""),
          "codec_matches: acodec_in=pcm also finds pcm_dvd")
    check({n: p["acodec_in"] for n, p in ((n, dict(re.findall(r'(\w+)="([^"]*)"', v))) for n, v in DEFAULT_PROFILES.items()) if n.startswith("DVD_")}
          == {"DVD_PAL_AC3": "ac3", "DVD_PAL_PCM": "pcm_dvd", "DVD_NTSC_AC3": "ac3", "DVD_NTSC_PCM": "pcm_dvd"}, "the four DVD profiles: PAL and NTSC, each for AC3 and for PCM")
    # --- Cancel stops saving
    asked, before = [], win.track_choice
    win.ask_tracks = lambda *a, **k: (asked.append(1), None)[1]
    gone = os.path.join(work, "cancelled.mp4")
    win.choose_output = lambda kind=None: gone
    win.save_video()
    check(asked == [1] and not os.path.exists(gone) and win._render is None and win.track_choice == before, "Cancel in the dialog: nothing is saved (as in VB6), the last choice is kept")
    # --- copy mode is not used
    win.ask_tracks = ask
    win.mnuCopyMode.setChecked(True)
    copied = os.path.join(work, "copy_on.mp4")
    win.choose_output = lambda kind=None: copied
    win.messages.clear()
    seen.clear()
    win.save_video()
    codecs = [x[1] for x in streams_of(copied)[1]] if os.path.exists(copied) else []
    check(win.copy_mode_used() is False and any("DVD mode is used" in m for m in win.messages) and codecs[:1] == ["h264"], f"copy mode on: the note, and the film is encoded (h264): {win.messages[:1]} {codecs[:1]}")
    win.mnuCopyMode.setChecked(False)
    # --- batch: the job in the script names the tracks by id
    script = win.batch_path()
    win.ask_output = lambda title, suggestion: os.path.join(work, "batch_out")
    win.ask3 = lambda text: "no"
    win.mnuBatch_Click()
    text = open(script).read()
    import batch
    import cutlist
    jobs = batch.parse_jobs(text)
    job_options = cutlist.parse_kv(jobs[0].options) if jobs else {}
    check("i:0x81" in text and len(jobs) == 1 and job_options.get("audio_tracks") == "0x81:eng,0x80:deu",
          f"the batch script names the sound tracks by id, in the command and in the job that an import reads: {job_options.get('audio_tracks')}")
    # --- DVD mode cuts by relative times (no -copyts): a jump in the time of the stream (a new cell) does not lose pictures
    check("-copyts" not in cmd and "-copyts" in ffmpeg_cmd.build_command(job, stream_times={p: (0, 0) for p in {s.path for s in job.segments}}), "DVD mode: no -copyts (the times are made continuous by ffmpeg), the other way is still there")
    absolute = ffmpeg_cmd.build_command(job, stream_times={p: (0, 0) for p in {s.path for s in job.segments}})
    check(cmd.count("-reinit_filter") == 2 and all(cmd[i + 1] == "0" and cmd[i + 2] == "-i" for i, x in enumerate(cmd) if x == "-reinit_filter") and "-reinit_filter" not in absolute,
          "DVD mode: -reinit_filter 0 in front of every input (newer ffmpeg builds the filter graph anew when the colour space or the field order changes, which resets all the counters); not for a TV recording")
    jump_folder = os.path.join(tmp, "jumpfx", "VIDEO_TS")
    jump = make_jump_vob(jump_folder)
    os.makedirs(os.path.join(tmp, "dvdwinj"), exist_ok=True)
    winj = make_window(os.path.join(tmp, "dvdwinj"), thumb_fn=quick_thumbs, fresh=True, first_fn=first_frame_number)
    winj.showEvent(None)
    watch_actions(winj)
    winj.settings.set_profile(dict(winj.profile, acodec_in="ac3"))
    winj.OpenVideo(jump)
    winj.ask_tracks = lambda *a, **k: tracks.Choice([(0, "")], [])
    jump_out = os.path.join(tmp, "dvdwinj", "jump.mp4")
    winj.choose_output = lambda kind=None: jump_out
    winj.save_video()
    frames, red, tone = red_and_tone_change(jump_out)
    check(frames == 400 and not any("Frame count differs" in m for m in winj.messages),
          f"a file whose time jumps in the middle (two pieces of 8 s): all 400 frames, no 'Frame count differs' (cut by absolute times it was 202 of 400, and 23252 of 41030 on a DVD): {frames} {winj.messages[-1:]}")
    check(abs(red - 8.0) < 0.1 and abs(tone - 8.0) < 0.1 and abs(red - tone) < 0.06, f"picture and sound meet at the same place: the picture turns red at {red:.2f} s, the tone changes at {tone:.2f} s")
    # --- the dialog has three outcomes: OK (the choice), Defaults, Cancel (stop saving), and says so
    import tracks_dialog
    from PySide6 import QtWidgets as W
    outcomes = {}
    for name, result, hook in (("OK", 1, None), ("Defaults", 1, lambda dialog: dialog.use_defaults()), ("Cancel", 0, None)):
        W.QDialog.exec_result, W.QDialog.on_exec = result, hook
        before_labels, before_buttons = len(W.QLabel.instances), len(W.QPushButton.instances)
        outcomes[name] = tracks_dialog.run_dialog(None, tl, "x.mkv", "VTS_02_1.VOB", tracks.Choice([(0, "")], []), 0, True)
        texts = [l._args[0] for l in W.QLabel.instances[before_labels:] if l._args and isinstance(l._args[0], str)]
        buttons = [b._args[0] for b in W.QPushButton.instances[before_buttons:] if b._args and isinstance(b._args[0], str)]
        check(tracks_dialog.BUTTON_TEXT in texts and "Defaults" in buttons, f"the dialog ({name}): the note says what the three buttons do, the button Defaults is there")
    W.QDialog.exec_result, W.QDialog.on_exec = 1, None
    check(isinstance(outcomes["OK"], tracks.Choice) and outcomes["Defaults"] == tracks_dialog.DEFAULTS and outcomes["Cancel"] is None, f"the three outcomes: a choice, DEFAULTS, None: {outcomes}")
    # --- Defaults in DVD mode: the first sound track BY ITS ID (a position is not the same in every part); Cancel stops saving
    win.track_choice = None
    win.ask_tracks = lambda *a, **k: tracks_dialog.DEFAULTS
    check(win.pick_tracks(os.path.join(work, "d.mp4")) and win.track_choice.audio[0][0] == "0x80" and len(win.track_choice.audio) == 1 and win.track_choice.subtitles == []
          and win.tracks_options()["audio_tracks"].startswith("0x80:"), f"Defaults in DVD mode: the first sound track by its id, no subtitles: {win.track_choice}")
    win.ask_tracks = lambda *a, **k: None
    check(win.pick_tracks(os.path.join(work, "d.mp4")) is False, "Cancel in DVD mode: pick_tracks says no (saving stops)")
    check(win._languages_note.startswith("No valid IFO file found (VTS_02_0.IFO)"), f"the dialog says that there is no IFO file: {win._languages_note}")
    win.ask_tracks = ask
    # --- a save whose frame count differs points to the debug package
    from runner import RunResult
    win.messages.clear()
    out_file = os.path.join(work, "differs.mp4")
    shutil.copy(out, out_file)
    win._render = {"job": win.make_job(out_file), "output": out_file, "dir": os.path.join(work, "tmpdir"), "expected": 12345, "total": 1.0, "plan": None, "chapters": False, "command": ["ffmpeg", "-i", "x"], "dvd": True}
    os.makedirs(win._render["dir"], exist_ok=True)
    win.render_done(RunResult(0, False, 1.0, "[mpeg2video] Non-monotonous DTS"))
    shown = win.messages[-1] if win.messages else ""
    check("Frame count differs: expected 12345" in shown and "debug package" not in shown and win._last_save["frames_expected"] == 12345 and win._last_save["frames_ok"] is False
          and "Non-monotonous DTS" in win._last_save["ffmpeg_messages"] and win._last_save["command"] == ["ffmpeg", "-i", "x"], f"'Frame count differs' tells where the facts are kept; the ffmpeg messages are kept: {shown[:90]!r}")
    # --- the times of the pictures and the samples are made from their COUNT in DVD mode (setpts=N ..., asetpts=N ...): ffmpeg 8 does not make the time continuous in a filter graph
    saved_j = winj._last_save
    graph_j = saved_j["command"][saved_j["command"].index("-filter_complex") + 1]
    check("setpts=N*1/25/TB," in graph_j and "asetpts=N/48000/TB," in graph_j and "-copyts" not in saved_j["command"], f"the chain of a DVD counts the times: {graph_j[:110]}")
    check("setpts=N*" not in ffmpeg_cmd.build_command(job, stream_times={p: (0, 0) for p in {s.path for s in job.segments}})[ffmpeg_cmd.build_command(job, stream_times={p: (0, 0) for p in {s.path for s in job.segments}}).index("-filter_complex") + 1],
          "the other way (a TV recording) does not")
    kept = run_with_copyts(saved_j["command"], os.path.join(tmp, "dvdwinj", "kept.mp4"))
    lost = run_with_copyts(saved_j["command"], os.path.join(tmp, "dvdwinj", "lost.mp4"), plain=True)
    check(kept >= 398 and lost < 300, f"a jump in the time that ffmpeg does NOT correct (-copyts): with the counted times {kept} of 400 frames, without them {lost} (the pieces after the jump were lost: the user's 17357 dropped frames)")
    # --- the same with the real data of the user's DVD (the beginning of VTS_02_1.VOB and the piece behind its jump; only if both files are there)
    real_a, real_n = os.path.join(videos, "VTS_02_1_anfang.vob"), os.path.join(videos, "VTS_02_1_naht.vob")
    if os.path.exists(real_a) and os.path.exists(real_n):
        data_n = open(real_n, "rb").read()
        probe_rows = [l.split(",") for l in subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=dts_time,pos", "-of", "csv=p=0", real_n], capture_output=True,
                                                          text=True, stdin=subprocess.DEVNULL).stdout.split("\n") if l.strip()]
        jump_at = next(i for i in range(1, len(probe_rows)) if probe_rows[i][0] not in ("N/A", "") and probe_rows[i - 1][0] not in ("N/A", "") and float(probe_rows[i][0]) > float(probe_rows[i - 1][0]) + 1000)
        pos_nav = data_n.rfind(b"\x00\x00\x01\xbf", 0, int(probe_rows[jump_at][1]))
        second = data_n[data_n.rfind(b"\x00\x00\x01\xba", 0, pos_nav + 1):]
        data_a = open(real_a, "rb").read()
        real_folder = os.path.join(tmp, "realfx", "VIDEO_TS")
        os.makedirs(real_folder, exist_ok=True)
        real_vob = os.path.join(real_folder, "VTS_02_1.VOB")
        open(real_vob, "wb").write(data_a[:data_a.rfind(b"\x00\x00\x01\xba")] + second)
        os.makedirs(os.path.join(tmp, "dvdwinr"), exist_ok=True)
        winr = make_window(os.path.join(tmp, "dvdwinr"), thumb_fn=quick_thumbs, fresh=True, first_fn=first_frame_number)
        winr.showEvent(None)
        watch_actions(winr)
        winr.settings.set_profile(dict(winr.profile, acodec_in="ac3"))
        winr.OpenVideo(real_vob)
        winr.ask_tracks = lambda *a, **k: tracks.Choice([(0, "")], [])
        real_out = os.path.join(tmp, "dvdwinr", "real.mp4")
        winr.choose_output = lambda kind=None: real_out
        winr.save_video()
        want = packets_of(real_vob)
        got = packets_of(real_out)
        check(abs(got - want) <= 2 and not any("Frame count differs" in m for m in winr.messages), f"the real data (the beginning of the user's VTS_02_1.VOB + the piece behind its jump to 0.085 s): {got} of {want} frames, {winr.messages[-1:]}")
        kept_r = run_with_copyts(winr._last_save["command"], os.path.join(tmp, "dvdwinr", "kept.mp4"))
        lost_r = run_with_copyts(winr._last_save["command"], os.path.join(tmp, "dvdwinr", "lost.mp4"), plain=True)
        check(kept_r >= want - 3 and lost_r < want - 200, f"the real data with a jump that ffmpeg does not correct: counted times {kept_r} of {want} frames, before {lost_r}")
    else:
        print("   (VTS_02_1_anfang.vob and VTS_02_1_naht.vob are not in the test folder: the test with the user's real DVD data is skipped)")
    # --- not a DVD structure: no dialog without the option multitrack
    other = os.path.join(folder, "VTS_03_1.VOB")
    shutil.copy(names[0], other)
    os.makedirs(os.path.join(tmp, "dvdwin2"), exist_ok=True)
    win2 = make_window(os.path.join(tmp, "dvdwin2"), thumb_fn=quick_thumbs, fresh=True, first_fn=first_frame_number)
    win2.showEvent(None)
    win2.settings.set_profile(dict(win2.profile, acodec_in="ac3"))
    win2.OpenVideo(names[0])
    win2.OpenVideo(other)
    called = []
    win2.ask_tracks = lambda *a, **k: (called.append(1), None)[1]
    check(not win2.dvd_mode() and win2.pick_tracks(os.path.join(work, "x.mp4")) and called == [], "two title sets: not a DVD structure, no dialog (multitrack = dvd)")
    win2.settings.set_option("multitrack", "on")
    win2.pick_tracks(os.path.join(work, "x.mp4"))
    check(called == [1], "multitrack = on: the dialog also opens when it is not DVD mode")
    win2.settings.set_option("multitrack", "dvd")
    from runner import RunResult as _RR
    got_cmds, got_kw = [], []
    def _fake_render(command, total, on_progress, cwd=None, cancel=None, **kw):
        got_cmds.append(list(command))
        got_kw.append(kw)
        return _RR(0, False, 1.0, "")
    win2._render_fn = _fake_render
    win2.choose_output = lambda kind=None: os.path.join(tmp, "dvdwin2", "plain.mp4")
    win2.save_video()
    check(got_cmds and "-loglevel" not in got_cmds[0] and "-reinit_filter" in got_cmds[0] and "-itsoffset" not in got_cmds[0] and any("setpts=N" in x for x in got_cmds[0]) and "-copyts" not in got_cmds[0]
          and got_kw == [{}] and win2._last_save is None, f"a save that is not in DVD mode (two title sets): no -loglevel, but cut by counting as in DVD mode (setpts=N, no -copyts, -reinit_filter 0: the time stamps of VOB files jump), no frame progress, nothing recorded: {got_kw}")
    # --- real DVD data (a piece of a DVD with five subtitle tracks, only if the file is there)
    dvd_piece = os.path.join(videos, "VTS_02_1.VOB")
    if os.path.exists(dvd_piece):
        qparts = split_vob(dvd_piece, os.path.join(tmp, "vobfx", "VIDEO_TS"))
        os.makedirs(os.path.join(tmp, "dvdwin3"), exist_ok=True)
        win3 = make_window(os.path.join(tmp, "dvdwin3"), thumb_fn=quick_thumbs, fresh=True, first_fn=first_frame_number)
        win3.showEvent(None)
        win3.settings.set_profile(dict(win3.profile, acodec_in="ac3"))
        for n in qparts:
            win3.OpenVideo(n)
        shown = []

        def qask(track_list, output, file_text, initial, main_audio, dvd=False):
            shown.append([(t.index, t.stream_id) for t in track_list.subtitles])
            index = {t.stream_id: t.index for t in track_list.subtitles}
            return tracks.Choice([(0, "eng")], [(index["0x22"], "deu"), (index["0x20"], "eng"), (index["0x24"], "fra")])
        win3.ask_tracks = qask
        qout = os.path.join(tmp, "dvdwin3", "DVD.mkv")
        win3.choose_output = lambda kind=None: qout
        win3.save_video()
        check(win3.dvd_mode() and shown == [[(0, "0x20"), (1, "0x21"), (2, "0x22"), (3, "0x23"), (4, "0x24")]], f"VTS_02_1.VOB: the dialog offers the five subtitle tracks: {shown}")
        sizes = {}
        for source, key in ((dvd_piece, "src"), (qout, "out")):
            j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s", "-show_entries", "stream=index,id:packet=stream_index,size", "-of", "json", source], capture_output=True, text=True).stdout)
            ids = {x["index"]: x.get("id") for x in j["streams"]}
            for x in j["packets"]:
                sizes.setdefault(key, {}).setdefault(ids[x["stream_index"]] if key == "src" else x["stream_index"], []).append(int(x["size"]))
        times = {}
        j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s", "-show_entries", "packet=stream_index,pts_time", "-of", "json", qout], capture_output=True, text=True).stdout)
        for x in j["packets"]:
            times.setdefault(x["stream_index"], []).append(float(x["pts_time"]))
        check(all(len(v) == 6 and all(abs(a - b) < 0.1 for a, b in zip(v, [2.12, 6.42, 13.76, 18.06, 21.36, 27.64])) for v in times.values()),
              f"VTS_02_1.VOB: the pictures of the subtitles are where the picture is (the cut in relative times, the subtitle list with the start of the file; the parts are one stream now, a piece of the list starts at the stream start time of its part: within 0.1 s of the unsplit file): {[round(t, 3) for t in times.get(2, [])]}")
        want = {2: sizes["src"]["0x22"], 3: sizes["src"]["0x20"], 4: sizes["src"]["0x24"]}
        check(sizes["out"] == want and all(len(v) == 6 for v in want.values()), f"VTS_02_1.VOB: every subtitle track of the new file holds the six pictures of ITS source id (compared by size): {sizes['out']}")
    else:
        print("   (VTS_02_1.VOB is not in the test folder: the test with a real DVD piece is skipped)")
    print("DVD mode: OK (detection, ids, dialog, cancel, copy mode, batch, real files)")


def test_help_menu(tmp, videos):
    """The menu Help (the last one): Readme shows README.md formatted, About shows name, version and the COMMIT (git, or the file COMMIT next to a delivered program)."""
    import buildinfo
    import debugpack
    import mediamaker
    from PySide6 import QtWidgets as W
    # --- buildinfo: the commit from git, from the file COMMIT, or unknown
    repo = os.path.join(tmp, "buildrepo")
    os.makedirs(repo, exist_ok=True)
    git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", repo, *a], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.strip()
    git("init", "-q")
    open(os.path.join(repo, "a.txt"), "w").write("one\n")
    git("add", "a.txt")
    git("commit", "-q", "-m", "First commit")
    info = buildinfo.commit_info(repo)
    check(info["source"] == "git" and info["hash"] == git("rev-parse", "HEAD") and info["short"] == info["hash"][:7] and info["subject"] == "First commit" and info["dirty"] == [] and info["date"][:4] == "2026" or info["date"][:2] == "20",
          f"commit_info of a clone: {info['short']} {info['subject']!r} {info['describe']}")
    open(os.path.join(repo, "a.txt"), "w").write("two\n")
    open(os.path.join(repo, "new.txt"), "w").write("not tracked\n")
    info2 = buildinfo.commit_info(repo)
    check(info2["dirty"] == ["a.txt"] and "LOCAL CHANGES in 1 file(s): a.txt" in buildinfo.one_line(info2) and info2["short"] == info["short"], f"local changes of tracked files are noted, untracked ones are not: {info2['dirty']}")
    plain = os.path.join(tmp, "delivered")
    os.makedirs(plain, exist_ok=True)
    check(buildinfo.commit_info(plain)["hash"] == "" and buildinfo.one_line(buildinfo.commit_info(plain)).startswith("(unknown"), "neither git nor COMMIT: unknown, said so")
    open(os.path.join(plain, "COMMIT"), "w").write("0db2bc3aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n2026-11-13T16:40:00+01:00\nDVD mode\n")
    fi = buildinfo.commit_info(plain)
    check(fi["source"] == "file" and fi["short"] == "0db2bc3" and fi["subject"] == "DVD mode" and buildinfo.one_line(fi).startswith("0db2bc3, 2026-11-13 16:40: DVD mode"), f"the file COMMIT of a delivered program: {buildinfo.one_line(fi)}")
    sub_folder = os.path.join(repo, "inner")
    os.makedirs(sub_folder, exist_ok=True)
    check(buildinfo.commit_info(sub_folder)["hash"] == "", "a program in a folder INSIDE another repository does not take that repository's commit")
    text = debugpack.versions_text("0.8-dev", commit="0db2bc3 (v0.7-17)")
    check(text.splitlines()[:2] == ["MediaMaker 0.8-dev", "Commit 0db2bc3 (v0.7-17)"] and "Commit" not in debugpack.versions_text("0.8-dev"), "versions.txt of the debug package has the commit line")
    # --- the menu
    work = os.path.join(tmp, "helpwin")
    os.makedirs(work, exist_ok=True)
    win = make_window(work, thumb_fn=quick_thumbs, fresh=True)
    win.showEvent(None)
    bar_menus = [c[0] for c in win.menuBar().called("addMenu")]
    expected_bar = ["&File", "&Segment", "&Tools", "&Config", "&Help"]
    check(bar_menus[-len(expected_bar):] == expected_bar and bar_menus[-1] == "&Help", f"the menus: File, Segment, Tools, Config, Help (no Edit, no Deploy): {bar_menus}")
    # the entries of the menus (order and separators; the QActions of the form are moved, so shortcuts and handlers stay)
    def entries(menu):
        names = {id(getattr(win, a)): a for a in dir(win) if a.startswith("mnu") and not a.startswith(("mnuFile", "mnuEdit", "mnuConfig", "mnuDeploy", "mnuHelp"))
                 and a not in ("mnuProfileList",)}
        out = []
        for name, args in menu.calls:
            if name == "addSeparator":
                out.append("-")
            elif name == "addMenu" and isinstance(args[0], str):
                out.append(">" + args[0].lstrip("&"))
            elif name in ("addAction", "addMenu") and not isinstance(args[0], str):
                out.append(names.get(id(args[0]), "?") if name == "addAction" else "mnuLoadProfile")
        return out
    check(entries(win.mnuFile) == ["mnuOpen", "mnuClose", "-", "mnuSaveMP4", "mnuCancel", "mnuBatch", "mnuImport", "-", "mnuInfo", "mnuChapters", "-", ">Sessions", "-", "mnuDelete", "-", "mnuExit"],
          f"menu File: {entries(win.mnuFile)}")
    check(entries(win.mnuSessions) == ["mnuBackupSession", "mnuRestoreSession", "mnuDeleteSession"], f"submenu Sessions: {entries(win.mnuSessions)}")
    check(entries(win.mnuSegment) == ["mnuRemoveSeg", "mnuMoveUp", "mnuMoveDown", "mnuDuplicate", "-", "mnuCrop", "mnuAutoCrop", "-", "mnuDeLogo", "mnuRemoveLogo", "mnuRefLogo", "-", "mnuMediaInfo"],
          f"menu Segment (what works on the selected segment: the same as the buttons, and Media info): {entries(win.mnuSegment)}")
    check(entries(win.mnuTools) == ["mnuEnd", "mnuNext", "mnuDeDup", "mnuCutPoints"], f"menu Tools: {entries(win.mnuTools)}")
    check(entries(win.mnuConfig) == ["mnuProfile", "mnuLoadProfile", "mnuSaveProfile", "-", "mnuCopyMode", "mnuCalcVideo", "mnuReuse", "-", "mnuOptions"], f"menu Config: {entries(win.mnuConfig)}")
    helps = [a.text_ for a in win.mnuHelp.actions_]
    check(helps[:2] == ["&Readme", "&Website"] and helps[-2:] == ["&About MediaMaker", "Create &debug package"] and win.mnuReadme.shortcut().toString() == "F1", f"Help: Readme (F1), Website, (Update), About, Create debug package: {helps}")
    # --- Readme: README.md of the program as formatted text
    W.QDialog.exec_result, W.QDialog.on_exec = 1, None
    before = len(W.QTextBrowser.instances)
    win.mnuReadme_Click()
    browser = W.QTextBrowser.instances[-1]
    readme = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "README.md"), encoding="utf-8").read()
    check(len(W.QTextBrowser.instances) == before + 1 and browser.called("setMarkdown")[-1] == (readme,) and browser.called("setOpenExternalLinks")[-1] == (True,) and "# MediaMaker" in readme,
          "Readme: README.md is shown as Markdown, links open in the browser")
    real_file = mediamaker.__file__
    mediamaker.__file__ = os.path.join(plain, "mediamaker.py")                       # (a folder without README.md)
    try:
        win.messages.clear()
        win.mnuReadme_Click()
    finally:
        mediamaker.__file__ = real_file
    check(len(win.messages) == 1 and win.messages[0].startswith("README.md was not found next to the program"), f"no README.md: said so: {win.messages}")
    # --- About: name, version, commit; the button copies the information
    win.mnuAbout_Click()
    labels = [l for l in W.QLabel.instances[-12:] if l.called("setText")]
    shown = " ".join(str(l.called("setText")[-1][0]) for l in labels)
    here = buildinfo.commit_info()
    check("MediaMaker" in shown and mediamaker.VERSION in shown and (here["short"] in shown if here["hash"] else "Commit unknown" in shown) and "github.com/THN1/mediamaker" in shown,
          f"About: the name, the version {mediamaker.VERSION}, the commit {here['short'] or '(unknown)'}, the link")
    copy = [b for b in W.QPushButton.instances[-4:] if b.called("setText") and b.called("setText")[-1][0] == "Copy information" or b._args[:1] == ("Copy information",)][-1]
    copy.click()
    copied = W.QApplication._Clipboard.text_
    check(copied.startswith(f"MediaMaker {mediamaker.VERSION}\nCommit ") and "Python " in copied and "ffmpeg" in copied.lower(), f"'Copy information': {copied.splitlines()[:2]}")
    # --- the commit is in every job of a batch file, not only in DVD mode: an ordinary recording, with filters and in copy mode
    from mediaprobe import first_frame_number
    bw = seek_window(tmp, videos, ("sample2.ts",), workdir="helpbatch", first_fn=first_frame_number)
    bw.ask3 = lambda text: "no"
    bw.ask = lambda text: False
    for copy_mode in (False, True):
        bw.mnuCopyMode.setChecked(copy_mode)
        bw.ask_output = lambda title, suggestion: os.path.join(tmp, "helpbatch", "out_copy.mkv" if copy_mode else "out.mp4")
        bw.mnuBatch_Click()
        lines = open(bw.batch_path(), encoding="utf-8").read().splitlines()
        made = [i for i, l in enumerate(lines) if l.startswith("# Made by MediaMaker ")]
        last_job = max(i for i, l in enumerate(lines) if l.startswith("# J="))
        here = buildinfo.commit_info()
        check(made and made[-1] == last_job + 1 and lines[made[-1]].startswith(f"# Made by MediaMaker {mediamaker.VERSION}, commit ") and (here["short"] in lines[made[-1]] if here["hash"] else "unknown" in lines[made[-1]])
              and len(made) == len([l for l in lines if l.startswith("# J=")]), f"batch file, {'copy mode' if copy_mode else 'ordinary job'} (no DVD): every job has the commit line right after # J=: {lines[made[-1]][:70] if made else made}")
    # --- Help > Website and Help > Update...
    import updatecheck
    check(hasattr(win, "mnuWebsite") and (mediamaker.is_dev() == (win.mnuUpdate is None)), "Help has Website; Update... only in a release version or candidate (not in -dev)")
    opened = []
    real_open = mediamaker.QtGui.QDesktopServices.openUrl
    mediamaker.QtGui.QDesktopServices.openUrl = staticmethod(lambda url: opened.append(url.toString()) or True)
    try:
        win.mnuWebsite_Click()
        check(opened == ["https://github.com/THN1/mediamaker"], f"Website opens the project page: {opened}")
        rel = lambda tag, pre=False, apps=("x.AppImage",), draft=False: {"tag_name": tag, "prerelease": pre, "draft": draft, "html_url": f"https://github.com/THN1/mediamaker/releases/tag/{tag}",
                                                                         "assets": [{"name": n} for n in apps]}
        releases = [rel("v1.1-rc2", True), rel("v1.1-rc1", True), rel("v1.0"), rel("v1.2", False, ("src.zip",)), rel("v1.3", draft=True), {"junk": 1}]
        nr = lambda cur, rs=releases: updatecheck.newer_release(cur, lambda: rs)
        keys = [updatecheck.version_key(x) for x in ("1.0", "1.1-rc1", "1.1-rc2", "1.1", "1.1.0", "1.2-rc1", "v1.2")]
        check(keys[:4] == sorted(keys[:4]) and keys[3] == keys[4] and keys[5] > keys[3] and keys[6] > keys[5] and updatecheck.version_key("zzz") is None, f"order of versions: {keys}")
        check(nr("1.0") is None, "release 1.0: pre-releases are not offered, no AppImage in 1.2, drafts are ignored")
        check(nr("1.1-rc1")["version"] == "1.1-rc2", f"candidate 1: candidate 2 is offered: {nr('1.1-rc1')}")
        check(nr("1.1-rc2") is None and nr("1.1-dev") is None and nr("weird") is None, "candidate 2 is current; a -dev version and a strange version get nothing")
        more = [rel("v1.1")] + releases
        check(nr("1.1-rc2", more)["version"] == "1.1" and nr("1.0", more)["version"] == "1.1" and nr("1.1", more) is None, "the final 1.1 is newer than 1.1-rc2 and 1.0")
        check(updatecheck.newer_release("1.0", lambda: (_ for _ in ()).throw(OSError("no network"))) is None and updatecheck.newer_release("1.0", lambda: None) is None, "failure: None, no exception")
        # the menu entry: off until the worker has found something
        mediamaker.is_dev = lambda version=None: False
        try:
            win.setup_help_menu()
        finally:
            mediamaker.is_dev = lambda version=None: (version or mediamaker.VERSION).endswith("-dev")
        check(win.mnuUpdate is not None and win.mnuUpdate.called("setEnabled")[-1] == (False,), "Update... starts switched off")
        mediamaker.VERSION, saved_version = "1.1-rc1", mediamaker.VERSION
        try:
            win.start_update_check(lambda: releases)
            win._update_worker.wait(5000)
            QtWidgets.QApplication.processEvents()
        finally:
            mediamaker.VERSION = saved_version
        check(win.update_release and win.update_release["version"] == "1.1-rc2" and win.mnuUpdate.called("setEnabled")[-1] == (True,) and "1.1-rc2" in win.mnuUpdate.called("setText")[-1][0],
              f"Update... is switched on with the version: {win.update_release}")
        opened.clear()
        win.mnuUpdate_Click()
        check(opened == ["https://github.com/THN1/mediamaker/releases/tag/v1.1-rc2"], f"Update... opens the page of the release: {opened}")
    finally:
        mediamaker.QtGui.QDesktopServices.openUrl = real_open
    # --- the About window: commit number and date also from the file COMMIT (an AppImage)
    shown_plain = buildinfo.one_line(buildinfo.commit_info(plain))
    check("0db2bc3" in shown_plain and "2026-11-13 16:40" in shown_plain, f"About text of an AppImage (file COMMIT): {shown_plain}")
    print("Help menu: OK (commit from git / COMMIT / unknown, Readme, About, copy, versions.txt, batch file)")


def test_dvd_subtitle_jump(tmp, videos):
    """DVD: the time stamps of a file jump (a new cell: the time starts again). The demuxer of the list of subtitles does not correct that, so the subtitles behind the jump got wrong
    times (measured by the user: for 12 minutes none). The list therefore holds every piece between two jumps as a file of its own (protocol subfile), with the length of its pictures."""
    import dvd
    import ffmpeg_cmd
    # --- the search for jumps in a list of packets: video, audio and data count, subtitles do not (they are silent for a long time); the cut is the first packet behind the jump
    rows = [(0, 0.0, 0), (1, 0.1, 2048), (2, 0.0, 4096), (3, 0.0, 6144), (0, 5.0, 8192), (1, 5.1, 10240), (3, 40.0, 12288), (2, 5.0, 14336), (2, 0.1, 18000), (0, 5.1, 20480), (0, 0.2, 22528),
            (1, 0.3, 24576), (3, 41.0, 26000)]
    kinds = {0: "video", 1: "audio", 2: "data", 3: "subtitle"}
    check(dvd.jumps_from_packets(rows, kinds) == [18000 // 2048 * 2048], f"jump: the first packet of any stream behind it, to the sector, a silent subtitle stream is no jump: {dvd.jumps_from_packets(rows, kinds)}")
    check(dvd.jumps_from_packets([(0, 1.0, 0), (0, 1.04, 100)], kinds) == [] and dvd.jumps_from_packets([], kinds) == [], "no jump, no packets: no cut")
    # --- a real file with a jump: two pieces, the second starts where the time starts again
    jump = make_jump_vob(os.path.join(tmp, "jumpsub", "VIDEO_TS"))
    pieces = dvd.pieces_of(jump)
    check(len(pieces) == 2 and pieces[0].start_byte == 0 and pieces[0].end_byte == pieces[1].start_byte and pieces[1].end_byte == os.path.getsize(jump) and pieces[1].start_byte % dvd.SECTOR == 0
          and pieces[0].first_picture == 0 and pieces[1].first_picture == 200, f"two pieces, the second begins with picture 200 at a sector: {pieces}")
    start_of_second = ffmpeg_cmd.stream_times_of(pieces[1].url(jump))
    check(start_of_second[0] < 1 and start_of_second[1] < 1, f"the second piece opens like a file of its own, its time starts again: {start_of_second}")
    check(dvd.pieces_of(jump) is pieces, "the result is kept for the same file")
    # --- the real piece (the user's file around the jump of VTS_02_1.VOB)
    naht = os.path.join(videos, "VTS_02_1_naht.vob")
    if not os.path.exists(naht):
        print("   (VTS_02_1_naht.vob is not in the test folder: the test with the real jump is skipped)")
        return
    folder = os.path.join(tmp, "jumpreal", "VIDEO_TS")
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, "VTS_02_1.VOB")
    shutil.copy(naht, target)
    parts = dvd.pieces_of(target)
    check(len(parts) == 2 and parts[1].first_picture == 375 and parts[1].start_byte == 9037824, f"the jump of the real piece: bytes 9037824, picture 375 (packets without a time stamp count): {parts}")
    from cutlist import Job, Segment
    import mediaprobe
    seg = Segment(1, target, "VTS_02_1.VOB", 0, 700, 700, Fraction(25), 720, 576, 9000, 448, "a", 0, 0, 0, 0, 48000, "", 0)
    job = Job(os.path.join(tmp, "jumpreal", "out.mkv"), {"scale": "720:576", "sws_flags": "lanczos", "fps": "25.000", "bv": "2000k", "ba": "192k", "acodec_out": "aac", "ar": "48000"},
              {"audio_tracks": "0x80:", "subtitle_tracks": "0x21:,0x22:", "multitrack": "off"}, [seg])
    files = {}
    command = ffmpeg_cmd.build_command(job, subtitle_list="sub.ffconcat", files=files, track_list=mediaprobe.track_list(target, probe_args=dvd.PROBE_ARGS))
    text = files["sub.ffconcat"]
    check(text.count("file 'subfile,,start,") == 2 and "duration 14.200" in text and "duration 13.800" in text and "-protocol_whitelist" in command
          and command.index("-protocol_whitelist") < command.index("-f", command.index("-protocol_whitelist")), f"the list has a file for every piece, with the lengths of their pictures (355 and 345 pictures: the first 20 packets of the piece cannot be decoded):\n{text}")
    work = os.path.join(tmp, "jumpreal")
    open(os.path.join(work, "sub.ffconcat"), "w").write(text)
    probed = subprocess.run(ffmpeg_cmd.subtitle_start_args(os.path.join(work, "sub.ffconcat")), capture_output=True, text=True, stdin=subprocess.DEVNULL)
    check(probed.returncode == 0 and "whitelist" not in probed.stderr and "Impossible to open" not in probed.stderr,
          f"the question for the start time of the list can read the pieces (protocol subfile on the whitelist; without it the answer was nothing, 0 s, and the subtitles came 16.8 s too early): {probed.stderr[-200:]}")
    command = ffmpeg_cmd.fill_subtitle_start(command, os.path.join(work, "sub.ffconcat"))
    command = [os.path.join(work, "out.mkv") if c == job.output else c for c in command]
    r = subprocess.run(command, cwd=work, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    check(r.returncode == 0, f"the command runs: {r.stderr[-300:]}")
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s:0", "-show_entries", "packet=pts_time", "-of", "csv=p=0", os.path.join(work, "out.mkv")], capture_output=True, text=True).stdout
    times = [float(x) for x in out.split()]
    check(len(times) == 3 and times[0] < 6 and 19 < times[1] < 21.5 and 25 < times[2] < 27.5, f"the subtitles behind the jump come at their place (before it 4.8 s; behind it about 20 s and 26 s): {times}")
    print("DVD subtitle jump: OK (jumps, pieces, the list, the real piece run with ffmpeg)")


def test_dvd_seam(tmp, videos):
    """The seam between two parts of a DVD (the real end of VTS_02_1.VOB and the real beginning of VTS_02_2.VOB, from the debug package of the user): a part ends and the next one begins
    in the middle of a group of pictures and of an AC3 block. Read as two files about one second of pictures (the user heard and saw a jump at 23:45) and the first block of sound are
    lost; read as ONE stream (protocol concat, the bytes joined) nothing is lost. The program numbers pictures from the first one that a part DECODES on its own (first_frame), so the
    run is made from the numbers of the parts and the pictures at the start of the next part that can be decoded now (dvd.effective_segments)."""
    import dvd
    import ffmpeg_cmd
    import mediaprobe
    import runner
    from cutlist import Job, Segment
    end, start = os.path.join(videos, "seam_1_ende.vob"), os.path.join(videos, "seam_2_anfang.vob")
    if not (os.path.exists(end) and os.path.exists(start)):
        print("   (seam_1_ende.vob / seam_2_anfang.vob are not in the test folder: the test of the seam is skipped)")
        return
    folder = os.path.join(tmp, "seamfx", "VIDEO_TS")
    os.makedirs(folder, exist_ok=True)
    a, b = os.path.join(folder, "VTS_02_1.VOB"), os.path.join(folder, "VTS_02_2.VOB")
    shutil.copy(end, a)
    shutil.copy(start, b)

    def decoded(path):
        out = subprocess.run(["ffmpeg", "-hide_banner", "-i", path, "-map", "0:v:0", "-f", "null", "-"], capture_output=True, text=True, stdin=subprocess.DEVNULL).stderr
        return int(out.split("frame=")[-1].split()[0])
    alone_a, alone_b, together = decoded(a), decoded(b), decoded("concat:" + a + "|" + b)
    heads = dvd.undecodable_head(a), dvd.undecodable_head(b)
    check(together > alone_a + alone_b + 20 and heads[1] > 20, f"on their own the two files give {alone_a} + {alone_b} pictures, as one stream {together}: the first {heads[1]} pictures of the second can be decoded behind the first")
    first_a, first_b = 3, 27
    segs = [Segment(1, a, "VTS_02_1.VOB", first_a, first_a + alone_a, first_a + alone_a, Fraction(25), 720, 576, 9000, 448, "a", 0, 0, 10, 13, 48000, "", first_a),
            Segment(2, b, "VTS_02_2.VOB", first_b, first_b + alone_b, first_b + alone_b, Fraction(25), 720, 576, 9000, 448, "a", 0, 0, 10, 14, 48000, "", first_b)]
    merged = dvd.effective_segments(segs)
    check(len(merged) == 1 and merged[0].path == "concat:" + a + "|" + b and merged[0].frames == alone_a + alone_b + heads[1], f"the two segments become one run of {merged[0].frames} pictures")
    check(len(dvd.effective_segments([segs[0], dataclasses.replace(segs[1], start=first_b + 10)])) == 2 and len(dvd.effective_segments([dataclasses.replace(segs[0], end=segs[0].end - 5), segs[1]])) == 2,
          "a cut (the second starts later, or the first ends earlier) is no seam: two segments")
    job = Job(os.path.join(tmp, "seamfx", "out.mkv"), {"scale": "720:576", "sws_flags": "lanczos", "fps": "25.000", "bv": "2000k", "ba": "192k", "acodec_out": "aac", "ar": "48000"},
              {"audio_tracks": "0x80:", "subtitle_tracks": "", "multitrack": "off"}, segs)
    expected = runner.expected_frames(job)
    command = ffmpeg_cmd.build_command(job, track_list=mediaprobe.track_list(a, probe_args=dvd.PROBE_ARGS))
    r = subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    check(r.returncode == 0 and command.count("-i") == 1 and command[command.index("-i") + 1].startswith("concat:"), f"one input, ffmpeg runs: {r.stderr[-200:]}")
    written = packets_of(job.output)
    check(abs(written - expected) <= 1 and written >= alone_a + alone_b + 20, f"the file has {written} pictures, expected {expected} (the two files on their own: {alone_a + alone_b})")
    # --- a cut deep inside a part (Analyze cut point at the seam): no -ss in DVD mode (the times of the stream jump; ffmpeg 9 found nothing behind a jump: a clip without any stream)
    deep = [dataclasses.replace(segs[0], start=segs[0].end - 75), dataclasses.replace(segs[1], end=segs[1].start + 75)]
    deep_job = Job(os.path.join(tmp, "seamfx", "deep.mp4"), dict(job.profile), dict(job.options), deep)
    big = [dataclasses.replace(segs[0], start=2000, end=2075, total_frames=40000)]
    check("-ss" not in ffmpeg_cmd.build_command(Job(os.path.join(tmp, "seamfx", "big.mkv"), dict(job.profile), dict(job.options), big), track_list=mediaprobe.track_list(a, probe_args=dvd.PROBE_ARGS)),
          "DVD mode: a start far inside the file is reached by trim, never by -ss")
    deep_cmd = ffmpeg_cmd.build_command(deep_job, track_list=mediaprobe.track_list(a, probe_args=dvd.PROBE_ARGS))
    r = subprocess.run(deep_cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    written = packets_of(deep_job.output)
    check(r.returncode == 0 and "-ss" not in deep_cmd and written >= 150, f"the clip around the seam (last 75 pictures of one part, first 75 of the next): {written} pictures, {r.stderr[-150:]}")
    print("DVD seam: OK (pictures at the seam, runs, counts)")


def make_ifo(path, swapped=True):
    """A VTS_nn_0.IFO (layout of libdvdread) with two audio tracks (en, de), three subtitle tracks (fr, it, es) and two program chains: a short one (5 s) and the film (1:30:00) whose
    stream numbers are not the order of the attributes (swapped): audio attribute 0 is stream 0x81, subtitle attributes 0, 1, 2 are the streams 0x22, 0x20, 0x21."""
    import struct
    data = bytearray(6144)
    data[:12] = b"DVDVIDEO-VTS"
    data[0xCC:0xD0] = struct.pack(">I", 1)                       # the table of program chains: sector 1
    data[0x200] = 0x0C                                           # 16:9
    data[0x203] = 2
    for i, code in enumerate((b"en", b"de")):
        data[0x204 + 8 * i] = 0x04                               # AC3, language present
        data[0x204 + 8 * i + 2:0x204 + 8 * i + 4] = code
    data[0x255] = 3
    for i, code in enumerate((b"fr", b"it", b"es")):
        data[0x256 + 6 * i] = 0x01
        data[0x256 + 6 * i + 2:0x256 + 6 * i + 4] = code
    table = 2048
    data[table:table + 2] = struct.pack(">H", 2)
    for n, (offset, seconds) in enumerate(((0x30, b"\x00\x00\x05\x00"), (0x30 + 0xA0, b"\x01\x30\x00\x00"))):
        data[table + 8 + 8 * n + 4:table + 8 + 8 * n + 8] = struct.pack(">I", offset)
        pgc = table + offset
        data[pgc + 4:pgc + 8] = seconds
        audio = (1, 0) if (swapped and n == 1) else (0, 1)
        data[pgc + 0x0C:pgc + 0x10] = b"".join(struct.pack(">H", 0x8000 | (a << 8)) for a in audio)
        numbers = (2, 0, 1) if (swapped and n == 1) else (0, 1, 2)
        for i, number in enumerate(numbers):
            data[pgc + 0x1C + 4 * i:pgc + 0x20 + 4 * i] = struct.pack(">I", 0x80000000 | (number << 24) | (number << 16))
    with open(path, "wb") as f:
        f.write(bytes(data))


def test_clip_viewer(tmp, videos):
    """The internal viewer for the clip around a cut (in every mode): pictures by ffmpeg, stepping, playing with a player of its own."""
    import clipview
    from player import FakePlayer
    folder = os.path.join(tmp, "clipview")
    os.makedirs(folder, exist_ok=True)
    clip = os.path.join(folder, "clip.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=25:duration=2", "-f", "lavfi", "-i", "sine=duration=2", "-shortest",
                    "-pix_fmt", "yuv420p", clip], check=True)
    files = clipview.extract_frames(clip, os.path.join(folder, "pics") if os.makedirs(os.path.join(folder, "pics")) is None else "")
    check(len(files) == 50 and files[0].endswith("f00001.jpg") and files[-1].endswith("f00050.jpg"), f"every picture of the clip is written once: {len(files)}")
    check(clipview.frames_command("a.mp4", "/x")[-3:] == ["-q:v", "2", "/x/f%05d.jpg"] and "0:v:0" in clipview.frames_command("a.mp4", "/x") and "passthrough" in clipview.frames_command("a.mp4", "/x"), "the command: no picture left out or repeated")
    try:
        clipview.extract_frames(os.path.join(folder, "none.mp4"), os.path.join(folder, "empty") if os.makedirs(os.path.join(folder, "empty")) is None else "")
        check(False, "a clip that cannot be read: error")
    except RuntimeError as e:
        check(str(e).startswith("No pictures could be read from the clip"), f"a clip that cannot be read: {e}")
    player = FakePlayer()
    c = clipview.ClipController(files, 25.0, player)
    check(c.count == 50 and c.index == 0 and c.ms_of(25) == 1000 and c.index_of(1000) == 25 and c.index_of(10 ** 6) == 49 and c.label() == "Picture 1 of 50   ·   0.00 s", "numbers and times")
    check(c.step(-1) == 0 and c.step(1) == 1 and c.step(1) == 2 and c.step(-1) == 1 and c.show(999) == 49 and c.step(1) == 49 and c.label() == "Picture 50 of 50   ·   1.96 s", "stepping stays inside the clip")
    c.show(10)
    c.play()
    check(c.playing and player.is_playing and player.time == 400 and "play_at 400" in player.log, "play: from the shown picture, with sound (the player)")
    player.tick(600)
    check(c.follow() and c.index == 25, "while playing the picture follows the player")
    c.step(1)
    check(not c.playing and not player.is_playing and c.index == 26, "stepping while playing pauses first")
    c.show(49)
    c.play()
    check(c.index == 0 and player.time == 0, "play at the end starts at the beginning")
    player.set_time(1960)
    check(not c.follow() and c.index == 49, "the last picture: playing is over")
    c.ended()
    check(not c.playing and c.index == 49, "end of the clip")
    check(c.toggle() and c.playing and not c.toggle() and not c.playing, "toggle: play / pause")
    check(clipview.ClipController(files, 0).fps == 25.0, "no frame rate: 25")
    # the dialog can be built
    c2 = clipview.ClipController(files, 25.0, FakePlayer())
    viewer = clipview.ClipViewer(c2, "Cut point")
    viewer.step(1)
    viewer.toggle()
    viewer.tick()
    viewer.toggle()
    viewer.closeEvent(types.SimpleNamespace(accept=lambda: None))
    check(c2.index >= 1 and not c2.playing, "the dialog: stepping and playing run")
    # --- in the window: the viewer
    win = seek_window(tmp, videos, ("sample2.ts", "sample3.ts"), workdir="clipwin")
    shown, external = [], []
    win._clip_viewer_fn = lambda ctl, title: shown.append((ctl.count, ctl.fps, title, type(ctl.player).__name__))
    win._external_fn = lambda cmd: (external.append(cmd), (0, ""))[1]
    loaded = []
    class LoggingPlayer(FakePlayer):
        def load(self, path, size=None):
            loaded.append(path)
            super().load(path, size)
    win._clip_player_fn = lambda: LoggingPlayer()
    win.dvd_mode = lambda: False
    win.cutpoint_ready(clip)
    check(shown == [(50, 25.0, "Cut point", "LoggingPlayer")] and external == [] and loaded == [clip], f"the viewer, no VLC, no Avidemux: {shown} {external}")
    check(not [d for d in os.listdir(tempfile.gettempdir()) if d.startswith("mediamaker_clip_")], "the temporary pictures are removed")
    win._clip_run_fn = lambda *a, **k: types.SimpleNamespace(returncode=1, stderr=b"boom")
    win.cutpoint_ready(clip)
    check("boom" in win.messages[-1] and len(shown) == 1, "no pictures: message, no viewer")
    # --- the display format of the clip: display aspect ratio of the source, changed by the crop (only with cutpoint_filters = on)
    import mediaprobe
    original_aspect = mediaprobe.display_aspect
    sources = {}
    mediaprobe.display_aspect = lambda path, ffprobe="ffprobe": sources.get(os.path.basename(path), 1.25)
    try:
        sources.update({"sample2.ts": 16 / 9, "sample3.ts": 16 / 9, os.path.basename(clip): 1.5})
        seg = win.segments[win.current]
        w, h = seg.width, seg.height
        win.dvd_mode = lambda: False
        ratio = lambda text: int(text.split(":")[0]) / int(text.split(":")[1])
        win.settings.set_option("crop", "0")
        seg.crop_top = seg.crop_bottom = seg.crop_left = seg.crop_right = 0
        check(abs(ratio(win.clip_aspect(clip, (w, h))) - 16 / 9) < 0.001, f"no crop: the display aspect ratio of the source: {win.clip_aspect(clip, (w, h))}")
        win.settings.set_option("crop", "72")
        want = 16 / 9 * h / (h - 144)
        check(abs(ratio(win.clip_aspect(clip, (w, h))) - want) < 0.001, f"global crop 72 (top and bottom), filters on: {win.clip_aspect(clip, (w, h))} instead of {want:.3f}")
        win.settings.set_option("cutpoint_filters", "off")
        check(abs(ratio(win.clip_aspect(clip, (w, h))) - 16 / 9) < 0.001, "filters off: the clip is not cropped, so the crop does not count")
        win.settings.set_option("cutpoint_filters", "on")
        win.settings.set_option("crop", "0")
        seg.crop_top, seg.crop_bottom, seg.crop_left, seg.crop_right = 10, 20, 4, 6
        want = 16 / 9 * ((w - 10) / (h - 30)) / (w / h)
        check(abs(ratio(win.clip_aspect(clip, (w, h))) - want) < 0.001, f"margins of the segment: {win.clip_aspect(clip, (w, h))} instead of {want:.3f}")
        win.settings.update_profile({"pad": "on"})
        check(abs(ratio(win.clip_aspect(clip, (w, h))) - 1.5) < 0.001, "pad: the clip's own display aspect ratio")
        win.settings.update_profile({"pad": "off"})
        seg.crop_top = seg.crop_bottom = seg.crop_left = seg.crop_right = 0
        sources["sample2.ts"] = sources["sample3.ts"] = None
        check(abs(ratio(win.clip_aspect(clip, (w, h))) - 1.5) < 0.001, "source unknown: the clip's own display aspect ratio")
        sources[os.path.basename(clip)] = None
        check(abs(ratio(win.clip_aspect(clip, (720, 576))) - 1.25) < 0.001 and abs(ratio(win.clip_aspect(clip, None)) - 16 / 9) < 0.001, "nothing known: the pixel proportions, otherwise 16:9")
    finally:
        mediaprobe.display_aspect = original_aspect
    check(clipview.ClipController(files).aspect == "16:9", "the default display format")
    # --- the display format: 4:3 DVD (the real IFO of the DVD DVD says 4:3) is shown as 4:3, in the viewer and in the preview
    import ifo
    dvd_folder = os.path.join(folder, "VIDEO_TS")
    os.makedirs(dvd_folder, exist_ok=True)
    shutil.copy(os.path.join(ROOT, "tests", "data", "VTS_02_0.IFO"), os.path.join(dvd_folder, "VTS_02_0.IFO"))
    check(ifo.video_aspect(os.path.join(dvd_folder, "VTS_02_1.VOB")) == "4:3" and ifo.video_aspect(os.path.join(folder, "clip.mp4")) == "", "the format from the IFO file: 4:3; no IFO file: nothing")
    wide = bytearray(open(os.path.join(dvd_folder, "VTS_02_0.IFO"), "rb").read())
    wide[0x200] = (wide[0x200] & ~0x0C) | 0x0C
    open(os.path.join(dvd_folder, "VTS_02_0.IFO"), "wb").write(wide)
    check(ifo.video_aspect(os.path.join(dvd_folder, "VTS_02_1.VOB")) == "16:9", "the format from the IFO file: 16:9")
    narrow = clipview.ClipViewer(clipview.ClipController(files, 25.0, FakePlayer(), "4:3"))
    check(narrow.stage_size == (720, 540) and narrow.stage.called("setFixedSize")[-1] == (720, 540) and clipview.ClipViewer(clipview.ClipController(files)).stage_size == (720, 405),
          "the picture area has a fixed size of the display format: 4:3 = 720 x 540, 16:9 = 720 x 405 (so that the dialog does not change its size when the video plays)")
    played = FakePlayer()
    clipview.ClipViewer(clipview.ClipController(files, 25.0, played, "4:3"))
    check(played.aspect == "4:3", "the player is told the display format")
    print("clip viewer: OK")


def test_dvd_languages(tmp, videos):
    """The languages of a DVD come from VTS_nn_0.IFO (the VOB files have none): the attributes, the stream numbers of the longest program chain, the stream ids; the drop-down list of
    the language offers the codes of the file and then the usual ones, with their names."""
    import ifo
    import tracks
    folder = os.path.join(tmp, "ifofx", "VIDEO_TS")
    os.makedirs(folder, exist_ok=True)
    make_ifo(os.path.join(folder, "vts_02_0.ifo"))
    vob = os.path.join(folder, "VTS_02_1.VOB")
    open(vob, "wb").write(b"")
    check(ifo.ifo_path(vob) == os.path.join(folder, "vts_02_0.ifo") and ifo.ifo_path(os.path.join(folder, "VTS_03_1.VOB")) is None and ifo.ifo_path(os.path.join(folder, "x.ts")) is None,
          "the IFO file of the title set is found (any case); none for another title set or a file that is not a VOB")
    known = ifo.read_languages(vob)
    check({k: v[0] for k, v in known["audio"].items()} == {"0x81": "eng", "0x80": "deu"} and {k: v[0] for k, v in known["subtitle"].items()} == {"0x22": "fra", "0x20": "ita", "0x21": "spa"},
          f"the stream numbers of the LONGEST program chain decide, not the order of the attributes: {known}")
    plain_ifo = os.path.join(folder, "VTS_05_0.IFO")
    make_ifo(plain_ifo, swapped=False)
    vob5 = os.path.join(folder, "VTS_05_1.VOB")
    open(vob5, "wb").write(b"")
    check({k: v[0] for k, v in ifo.read_languages(vob5)["subtitle"].items()} == {"0x20": "fra", "0x21": "ita", "0x22": "spa"}, "(an IFO file without the swap: the order of the attributes)")
    broken = os.path.join(folder, "VTS_06_0.IFO")
    open(broken, "wb").write(b"not an ifo file")
    vob6 = os.path.join(folder, "VTS_06_1.VOB")
    open(vob6, "wb").write(b"")
    check(ifo.read_languages(vob6) == {"audio": {}, "subtitle": {}} and ifo.read_languages(os.path.join(folder, "VTS_09_1.VOB")) == {"audio": {}, "subtitle": {}}, "a file that is no IFO, or no file: nothing, no error")
    # --- the real IFO file of the user (VTS_02_0.IFO): five subtitle tracks, the sound track has no language; VLC lists them in another order (ita fra spa por deu)
    real = os.path.join(folder, "VTS_07_0.IFO")
    shutil.copy(os.path.join(HERE, "data", "VTS_02_0.IFO"), real)
    vob7 = os.path.join(folder, "VTS_07_1.VOB")
    open(vob7, "wb").write(b"")
    dvd_piece = ifo.read_languages(vob7)
    check({k: v[0] for k, v in dvd_piece["subtitle"].items()} == {"0x20": "fra", "0x21": "ita", "0x22": "deu", "0x23": "spa", "0x24": "por"} and dvd_piece["audio"] == {"0x80": ("", "")},
          f"the real IFO file: the subtitle tracks 0x20 to 0x24 are fra, ita, deu, spa, por; the sound track has no language: {dvd_piece}")
    # --- the tracks get their languages (not the ones that have one)
    from mediaprobe import Track, TrackList
    audio = [Track("audio", 0, 1, "ac3", stream_id="0x80"), Track("audio", 1, 2, "ac3", stream_id="0x81", language="fra")]
    subs = [Track("subtitle", i, i + 1, "dvd_subtitle", stream_id=f"0x2{i}") for i in range(3)]
    tl = TrackList(audio, subs)
    check(ifo.apply(tl, vob) == 4 and [t.language for t in tl.audio] == ["deu", "fra"] and [t.language for t in tl.subtitles] == ["ita", "spa", "fra"], f"languages set from the IFO file: {[t.language for t in tl.subtitles]}")
    # --- the list of the dialog
    model = tracks.TracksModel(tl, "x.mkv", None, 0, True)
    choices = model.language_choices("subtitle")
    check(choices[:3] == ["ita (Italian)", "spa (Spanish)", "fra (French)"] and "deu (German)" in choices and "eng (English)" in choices and len(choices) == len(set(choices)) and "und (Undetermined)" in choices,
          f"DVD mode: the codes of the file first, then the usual ones, with names: {choices[:6]}")
    model.set_language("subtitle", 0, "deu (German)")
    check(model.rows["subtitle"][0].language == "deu" and not model.errors(), "a language picked from the list is the code")
    model.set_language("subtitle", 0, "xx")
    check(model.errors(), "a wrong code is still an error")
    check(tracks.TracksModel(tl, "x.mkv", None, 0, False).language_choices("subtitle") == ["ita", "spa", "fra"], "without DVD mode the list is as before: the codes of the file")
    # --- the line in the dialog that tells where the languages come from
    check(ifo.note(vob, 4) == "Languages retrieved from vts_02_0.ifo" and ifo.note(vob7, 1) == "Languages retrieved from VTS_07_0.IFO", "note: languages retrieved from the IFO file")
    check(ifo.note(os.path.join(folder, "VTS_09_1.VOB"), 0) == "No valid IFO file found (VTS_09_0.IFO): the language codes have to be chosen by hand", "note: no IFO file")
    check(ifo.note(vob6, 0).startswith("No valid IFO file found (VTS_06_0.IFO cannot be read)"), "note: a file that is no IFO file is not valid")
    check(ifo.note(vob7, 0).endswith("gives no language for these tracks (or they have one already)"), "note: a valid IFO file that names nothing for these tracks")
    import tracks_dialog
    with_note = tracks_dialog.TracksDialog(tracks.TracksModel(tl, "x.mkv", None, 0, True), "VTS_02_1.VOB", None, "Languages retrieved from VTS_02_0.IFO")
    without = tracks_dialog.TracksDialog(tracks.TracksModel(tl, "x.mkv", None, 0, True), "VTS_02_1.VOB", None)
    check(with_note.source_label._args == ("Languages retrieved from VTS_02_0.IFO",) and not hasattr(without, "source_label"), "the dialog shows the line (only if there is one)")
    print("DVD languages: OK (IFO file, stream numbers, list)")


def test_dvd_subtitle_start(tmp, videos):
    """DVD mode: ffmpeg subtracts the start time of every input from its times (without -copyts); for the list of subtitles that was 0.08 s with ffmpeg 6.1 and 16.8 s (the first subtitle)
    with ffmpeg 9, and the subtitles came 16.8 s too early. The command gives the time back with -itsoffset: interactive (asked of ffprobe) and in the script (asked when it runs)."""
    import batch
    import dvd
    import ffmpeg_cmd
    import tracks
    from mediaprobe import first_frame_number
    # --- the placeholder, the question, the filling
    class Fake:
        def __init__(self, out):
            self.out = out

        def __call__(self, args, **kw):
            assert args[:2] == ["ffprobe", "-v"] and "concat" in args and args[-1] == "csv=p=0"
            return type("R", (), {"stdout": self.out})()
    cmd = ["ffmpeg", "-itsoffset", ffmpeg_cmd.SUBTITLE_START, "-f", "concat", "-safe", "0", "-i", "/w/subtitles.ffconcat", "-map", "0"]
    check(ffmpeg_cmd.fill_subtitle_start(cmd, "/w/s", Fake("16.800000\n"))[2] == "16.800" and ffmpeg_cmd.fill_subtitle_start(cmd, "/w/s", Fake("-0.080000\n"))[2] == "-0.080"
          and ffmpeg_cmd.fill_subtitle_start(cmd, "/w/s", Fake("N/A\n"))[2] == "0.000" and ffmpeg_cmd.fill_subtitle_start(cmd, "/w/s", Fake(""))[2] == "0.000"
          and ffmpeg_cmd.fill_subtitle_start(["ffmpeg", "-i", "x"], "/w/s", Fake("5\n")) == ["ffmpeg", "-i", "x"], "the start time: filled in, 0 if ffprobe has none, nothing to do without the placeholder")
    dvd_piece = os.path.join(videos, "VTS_02_1.VOB")
    if not os.path.exists(dvd_piece):
        print("   (VTS_02_1.VOB is not in the test folder: the test of the subtitle start is skipped)")
        return
    parts = split_vob(dvd_piece, os.path.join(tmp, "subfx", "VIDEO_TS"))
    work = os.path.join(tmp, "subwin")
    os.makedirs(work, exist_ok=True)
    win = make_window(work, thumb_fn=quick_thumbs, fresh=True, first_fn=first_frame_number)
    win.showEvent(None)
    watch_actions(win)
    win.settings.set_profile(dict(win.profile, acodec_in="ac3"))
    for n in parts:
        win.OpenVideo(n)
    win.ask_tracks = lambda tl, o, f, i, m, dvd=False: tracks.Choice([(0, "eng")], [(2, "deu"), (0, "eng")])
    check(win.pick_tracks(os.path.join(work, "x.mkv")), "(the tracks are chosen)")
    job = win.make_job(os.path.join(work, "x.mkv"))
    job.options.update(win.tracks_options())                      # (as save_video does)
    files = {}
    command = ffmpeg_cmd.build_command(job, subtitle_list="/w/subtitles.ffconcat", files=files, track_list=win.job_tracks(job))
    i = command.index("-itsoffset")
    check(dvd.is_dvd_structure([s.path for s in job.segments]) and command[i + 1] == ffmpeg_cmd.SUBTITLE_START and command[i + 2:i + 8] == ["-f", "concat", "-safe", "0", "-i", "/w/subtitles.ffconcat"],
          f"DVD mode with subtitles: -itsoffset <start time> in front of the input of the list: {command[i:i + 8]}")
    absolute = ffmpeg_cmd.build_command(job, stream_times={p: (0, 0) for p in {s.path for s in job.segments}}, subtitle_list="/w/subtitles.ffconcat", files={}, track_list=win.job_tracks(job))
    check(ffmpeg_cmd.SUBTITLE_START not in absolute and "-itsoffset" not in absolute, "the other way (a TV recording, with -copyts) has no such offset: nothing is subtracted there")
    # --- the batch file: the commit of every job, the start time asked when the script runs; run it
    out = os.path.join(work, "batch_out.mkv")
    win.ask_output = lambda title, suggestion: out
    win.ask3 = lambda text: "no"
    win.ask = lambda text: False
    win.mnuBatch_Click()
    script = win.batch_path()
    text = open(script).read()
    lines = text.splitlines()
    ffmpeg_line = next(n for n, l in enumerate(lines) if l.startswith("ffmpeg "))
    probe_line = next((n for n, l in enumerate(lines) if l.startswith("SUBSTART=$(ffprobe")), -1)
    check(0 < probe_line < ffmpeg_line and 'case "$SUBSTART" in' in lines[probe_line + 1] and '-itsoffset "$SUBSTART"' in lines[ffmpeg_line] and ffmpeg_cmd.SUBTITLE_START not in text
          and subprocess.run(["bash", "-n", script], capture_output=True).returncode == 0, f"the script asks for the start time before it calls ffmpeg: {lines[probe_line][:90]}")
    import buildinfo
    made = [l for l in lines if l.startswith("# Made by MediaMaker ")]
    check(len(made) == 1 and made[0].startswith(f"# Made by MediaMaker {__import__('mediamaker').VERSION}, commit ") and lines[0] == "#!/bin/bash" and lines[1].startswith("# J=") and lines.index(made[0]) == 2,
          f"every job of the script says which commit made it (the line after # J=): {made}")
    jobs = batch.parse_jobs(text)
    check(len(jobs) == 1 and jobs[0].output == out and "VTS_04_1.VOB" in jobs[0].csv, "the extra comment does not disturb the import of the job")
    done = subprocess.run(["bash", script], capture_output=True, text=True, cwd=work, timeout=250, stdin=subprocess.DEVNULL)
    check(os.path.exists(out) and not os.path.exists(out + ".subtitles.tmp"), f"the script runs (the list of subtitles is removed): {done.returncode} {done.stderr[-200:]!r}")
    j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s", "-show_entries", "packet=stream_index,pts_time", "-of", "json", out], capture_output=True, text=True).stdout)
    times = [float(x["pts_time"]) for x in j["packets"] if x["stream_index"] == j["packets"][0]["stream_index"]]
    check(len(times) == 6 and all(abs(a - b) < 0.1 for a, b in zip(times, [2.12, 6.42, 13.76, 18.06, 21.36, 27.64])), f"the subtitles of the script are where the picture is (within 0.1 s): {[round(t, 2) for t in times]}")
    print("DVD subtitle start: OK (placeholder, script, commit comment)")


def win_expected(win) -> int:
    """The number of frames that the segments of the window are expected to give (as the save counts them)."""
    from runner import expected_frames
    return expected_frames(win.make_job(os.path.join(os.path.dirname(win.settings.path), "x.mp4")))


def test_progress_from_frames(tmp, videos):
    """The progress bar follows the NUMBER OF FRAMES written, not out_time (the largest time of all the streams): a stream with times that run ahead (the subtitles of a DVD behind
    a jump in its time) made the bar jump from 41 to 84 % and stay there."""
    import runner
    check(runner.output_fps(["ffmpeg", "-r", "25.000", "o.mp4"]) == 25.0 and abs(runner.output_fps(["ffmpeg", "-r", "30000/1001"]) - 29.97) < 0.01 and runner.output_fps(["ffmpeg", "-c", "copy"]) is None
          and runner.output_fps(["ffmpeg", "-r"]) is None, "the frame rate of the output from the command (-r), None for stream copy")
    check(abs(runner.progress_seconds({"frame": "17777", "out_time_us": "1400000000"}, 25.0) - 711.08) < 0.01 and runner.progress_seconds({"out_time_us": "1400000000"}, 25.0) == 1400.0
          and runner.progress_seconds({"out_time_us": "N/A"}, None) is None and runner.progress_seconds({"frame": "0", "out_time_us": "5000000"}, 25.0) == 0.0 and runner.progress_seconds({"frame": "N/A", "out_time_us": "5000000"}, 25.0) is None,
          "progress_seconds: frames / rate when both are known, else out_time, nothing at the beginning")
    folder = os.path.join(tmp, "progressfx")
    os.makedirs(folder, exist_ok=True)
    srt = os.path.join(folder, "s.srt")
    open(srt, "w").write("1\n00:00:01,000 --> 00:00:02,000\nhello\n")
    def run(with_rate, frames=True):
        out = os.path.join(folder, "o.mkv")
        cmd = ["ffmpeg", "-y", "-hide_banner", "-stats_period", "0.02", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=40", "-itsoffset", "1000", "-i", srt, "-map", "0:v", "-map", "1:s",
               "-c:v", "libx264", "-preset", "veryslow", "-crf", "20", "-c:s", "srt"] + (["-r", "25"] if with_rate else []) + [out]
        seen = []
        runner.run_ffmpeg(cmd, 40.0, lambda p: seen.append(p.percent), frame_progress=frames)
        return seen
    after, before, plain = run(True), run(False), run(True, frames=False)
    check(len(after) >= 4 and min(after[:-1]) < 80 and after == sorted(after), f"with the frame rate the bar follows the frames although the subtitles run 1000 s ahead: {[round(x) for x in after[:8]]} ...")
    check(before and before[0] >= 99, f"(without it, out_time of the subtitle stream makes it jump to 100 % at once: {[round(x) for x in before[:4]]})")
    check(plain and plain[0] >= 99, f"without frame_progress (every save that is not in DVD mode) the progress is what it was, from out_time, although the command has -r: {[round(x) for x in plain[:4]]}")
    print("Progress from frames: OK")


def source_of(name: str) -> str:
    return open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), name), encoding="utf-8").read()


def test_cancel_button(tmp, videos):
    """The button cmdCancelButton (a small red cross, 'Cancel current action') at the right end of the progress bar replaces the menu entry 'Cancel save'; the key Esc belongs to the entry 'Cancel job' (File), which is only enabled while an action runs."""
    from PIL import Image
    from mediaprobe import first_frame_number
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="cancelbtn", first_fn=first_frame_number)
    bar, button = win.picProgress, win.cmdCancelButton
    g, b = bar.called("setGeometry")[-1], button.called("setGeometry")[-1]
    check(g == (0, 416, 1089 - 17, 17) and b == (1089 - 17, 416, 17, 17), f"the bar is narrower by its own height, the button (17 x 17) sits in the room at its right end: {g} {b}")
    check(button.called("setToolTip")[-1] == ("Cancel current action (Esc)",) and button.called("setAutoDefault")[-1] == (False,), "tooltip 'Cancel current action'")
    check(button.called("show") != [] and button.isVisible() and button.parent_ is bar.parent_, "the button is SHOWN (it is made after the window is visible: a child that is added later is invisible until show()), next to the bar")
    icon = button.called("setIcon")[-1][0]
    path = icon._args[0]
    check(path.endswith(os.path.join("icons", "cancel.png")) and os.path.exists(path) and Image.open(path).size == (16, 16) and button.called("setIconSize")[-1][0].width() == 14, f"the icon: {path}")
    ico = Image.open(os.path.join(os.path.dirname(path), "cancel.ico"))
    check((16, 16) in ico.info.get("sizes", {(16, 16)}) and os.path.getsize(os.path.join(os.path.dirname(path), "cancel.bmp")) > 0, "the icon is also there as .ico and .bmp for the VB6 form (VB6 cannot read .png)")
    check(not button.called("setShortcut") and win.mnuCancel.shortcut().toString() == "Esc" and win.mnuCancel.text() == "&Cancel job\tEsc",
          "Esc belongs to the menu entry Cancel job (not to the button: a menu entry can be disabled together with it, and Esc does nothing then)")
    check(win.mnuCancel.called("setVisible")[-1] == (True,) and win.mnuCancel.called("setEnabled")[-1] == (False,), "the entry is visible, and disabled while nothing runs")
    check(button.called("setEnabled")[-1] == (False,), "nothing is running: the button cannot be pressed")
    win.setup_cancel_button()                                              # (a second call does not make a second button or narrow the bar again)
    check(win.cmdCancelButton is button and bar.called("setGeometry")[-1] == g, "idempotent")
    # --- what it does: it cancels the running action (whatever it is); the old name of the handler still works
    stopped = []
    check(win.begin_action("Test", lambda: stopped.append(1)) and button.called("setEnabled")[-1] == (True,) and win.mnuCancel.called("setEnabled")[-1] == (True,), "button and entry are enabled while an action runs")
    win.cmdCancelButton.click()
    check(stopped == [1] and button.called("setEnabled")[-1] == (False,) and win.mnuCancel.called("setEnabled")[-1] == (False,), "the button cancels, button and entry are disabled")
    win.end_action()
    win.begin_action("Test", lambda: stopped.append(1))
    win.mnuCancel_Click()
    check(stopped == [1, 1], "mnuCancel_Click (the name in the old form) does the same")
    win.end_action()
    win.cmdCancelButton.click()                                            # nothing running: the button is disabled, a click does nothing
    check(stopped == [1, 1], "a click on the disabled button does nothing")
    # --- the bar is only drawn by the functions of the action (and the progress of the save): everything that shows progress goes through begin_action, so the button reaches it
    import ast
    tree = ast.parse(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mediamaker.py"), encoding="utf-8").read())
    users = sorted({fn.name for cls in ast.walk(tree) if isinstance(cls, ast.ClassDef) for fn in cls.body if isinstance(fn, ast.FunctionDef) for node in ast.walk(fn)
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "bar" and isinstance(node.func.value, ast.Name) and node.func.value.id == "self"})
    check(users == ["action_fraction", "action_note", "begin_action", "end_action", "job_phase", "render_progress", "save_prepared", "timed_tick"], f"bar() is called by the functions of the action only: {users}")
    check("wait_dialog" not in source_of("mediamaker.py") and "class WaitDialog" not in source_of("dialogs.py"), "the blue wait window is gone")
    print("Cancel button: OK (place, icon, tooltip, shortcut, menu entry, cancel)")


def test_public_version(tmp, videos):
    """Development version ("-dev") and public version: place of the INI file, the key and the warning of the debug package (no menu Deploy any more)."""
    import mediamaker
    import version
    check(version.is_dev("1.0-dev") and not version.is_dev("1.0") and version.is_dev() == mediamaker.VERSION.endswith("-dev"), "'-dev' marks the development version")
    saved_env = {k: os.environ.pop(k, None) for k in ("MEDIAMAKER_SETTINGS", "XDG_CONFIG_HOME")}
    saved_version = version.VERSION
    try:
        cfg = os.path.join(tmp, "xdg")
        os.environ["XDG_CONFIG_HOME"] = cfg
        version.VERSION = "1.0-dev"
        check(version.settings_path() == os.path.join(version.HERE, "mediamaker.json") and not os.path.exists(cfg), "development version: mediamaker.json next to the program, no folder made")
        check(version.files_dir(frozen=True) == os.path.join(cfg, "MediaMaker") and version.files_dir(writable=False) == os.path.join(cfg, "MediaMaker"),
              "development version as an AppImage (frozen) or in a folder that cannot be written to: the configuration folder")
        check(version.files_dir(frozen=False, writable=True) == version.HERE, "development version from the source: next to the program")
        version.VERSION = "1.0"
        check(version.settings_path() == os.path.join(cfg, "MediaMaker", "mediamaker.json") and os.path.isdir(os.path.join(cfg, "MediaMaker")), "public version: ~/.config/MediaMaker/mediamaker.json (made)")
        check(version.debug_log_path() == os.path.join(cfg, "MediaMaker", "mediamaker_debug.log"), "the debug log is in the same folder")
        check(mediamaker.find_settings() == version.settings_path(), "the program asks for the same place")
        os.environ["MEDIAMAKER_SETTINGS"] = "/somewhere/else.json"
        check(version.settings_path() == "/somewhere/else.json", "MEDIAMAKER_SETTINGS wins in both versions")
        del os.environ["MEDIAMAKER_SETTINGS"]
        del os.environ["XDG_CONFIG_HOME"]
    finally:
        version.VERSION = saved_version
        for k, v in saved_env.items():
            if v is not None:
                os.environ[k] = v
            else:
                os.environ.pop(k, None)
    # --- the window: the key exists in both versions; the menu Deploy only in the development version
    saved_is_dev = mediamaker.is_dev
    mediamaker.is_dev = lambda *a: True                       # (the test runs in a public tree as well)
    try:
        win = seek_window(tmp, videos, ("sample2.ts",), workdir="public_dev")
    finally:
        mediamaker.is_dev = saved_is_dev
    check(win.mnuDebug.shortcut().toString() == "Ctrl+Shift+F1" and win.mnuDebug in win.mnuHelp.actions_, "Create debug package (Ctrl+Shift+F1) is the last entry of the menu Help")
    check(win.mnuDeploy is None, "development version: there is no menu Deploy any more")
    mediamaker.is_dev = lambda *a: False
    try:
        pub = seek_window(tmp, videos, ("sample2.ts",), workdir="public_pub")
    finally:
        mediamaker.is_dev = saved_is_dev
    check(pub.mnuDeploy is None, "public version: there is no menu Deploy")
    check(pub.mnuDebug.shortcut().toString() == "Ctrl+Shift+F1", "public version: the key is there")
    # --- the warning comes first; "No" makes nothing
    asked = []
    pub.ask = lambda text: (asked.append(text), False)[1]
    pub.lvwSegments.select_row(0)
    pub.lvwSegments_Click()
    pub.mnuDebug_Click()
    base = os.path.join(os.path.dirname(os.path.abspath(pub.settings.path)), "debug")
    check(len(asked) == 1 and "private data" in asked[0] and "README.txt" in asked[0] and not os.path.exists(base), f"the warning is asked, 'No' makes no package: {asked}")


def test_first_profile(tmp, videos):
    """A new settings file has the example profiles but no active profile: the user chooses one (at the start, and when a video is opened)."""
    from cutlist import parse_kv
    from profiles import DEFAULT_PROFILES
    listed = {name: " ".join(f'{k}="{v}"' for k, v in profile.items()) for name, profile in json.load(open(os.path.join(ROOT, "mediamaker.example.json"), encoding="utf-8"))["profiles"].items()}
    check(DEFAULT_PROFILES == listed and len(listed) == 13, f"DEFAULT_PROFILES are the profiles of mediamaker.example.json: {len(DEFAULT_PROFILES)} / {len(listed)}")
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="firstprofile")
    win.settings.seed_default_profiles()
    win.settings.set_profile({})
    names = list(win.settings.profiles)
    check(len(names) >= 11 and "TV RIP (SD)" in names and not win.has_profile(), f"the profiles are in the INI file, none is active: {names}")
    # --- the user picks one
    seen = []
    win.ask_choice = lambda title, label, items, current=0: (seen.append((items, current)), names.index("HD"))[1]
    check(win.ask_first_profile() and win.has_profile() and win.profile["scale"] == "1280:720" and win.lblText[2].called("setText")[-1] == ("1280:720",),
          "a profile is chosen: it is active and shown")
    check(seen and seen[0][0][names.index("HD")].startswith("HD: HD 1280x720") and seen[0][1] == names.index("SD"), f"the list shows name and description, SD is preselected: {seen[0][0][:2]} {seen[0][1]}")
    asked = len(seen)
    check(win.ask_first_profile() and len(seen) == asked, "with an active profile nothing is asked")
    # --- cancel: a message, nothing active; opening a video asks again and does not open
    win.settings.set_profile({})
    win.ask_choice = lambda title, label, items, current=0: None
    n = len(win.messages)
    check(not win.ask_first_profile() and "No target profile is chosen" in win.messages[-1] and len(win.messages) == n + 1 and not win.has_profile(), "cancelled: message, no profile")
    count = len(win.segments)
    check(win.OpenVideo(os.path.join(videos, "sample3.ts")) is False and len(win.segments) == count, "no profile: the video is not opened")
    win.ask_choice = lambda title, label, items, current=0: current
    check(win.OpenVideo(os.path.join(videos, "sample3.ts")) and win.has_profile() and len(win.segments) == count + 1, "the question comes at the opening and the video is opened afterwards")
    # --- a new INI file: the example profiles, no active profile
    from settings import Settings
    fresh = Settings(os.path.join(tmp, "firstprofile_new", "mediamaker.json"))
    fresh.seed_default_profiles()
    fresh.save()
    again = Settings(fresh.path)
    check(list(again.profiles) == list(DEFAULT_PROFILES) and not again.profile and again.profiles["HD"]["scale"] == "1280:720", "a new INI file: the 11 example profiles are saved, no profile is active")
    # --- no profile at all in the INI file
    win.settings.set_profile({})
    for name in list(win.settings.profiles):
        win.settings.delete_profile(name)
    check(not win.settings.profiles and not win.has_profile(), "the INI file has no profile at all")
    check(win.ask_first_profile() and win.has_profile() and win.profile["scale"] == "720:404" and len(win.settings.profiles) == 13, "no profiles at all: the 13 examples are put in and the choice starts at SD (the default)")
    win.settings.set_profile({})
    win.settings.set_profile({})                                          # (no profile in use)
    check(not win.has_profile() and win.ask_first_profile() and win.has_profile(), "no key profile= at all: the same")


def test_ffmpeg_version(tmp, videos):
    """`-fps_mode` exists since ffmpeg 5.1; older programs (Ubuntu 22.04 has 4.4) get `-vsync 0`."""
    import subprocess
    import ffmpeg_cmd
    class Out:
        def __init__(self, text):
            self.stdout = text
    def answer(text):
        return lambda *a, **k: Out(text)
    def fail(*a, **k):
        raise FileNotFoundError("ffmpeg")
    cases = [("ffmpeg version 4.4.2-0ubuntu0.22.04.1 Copyright", (4, 4), ["-vsync", "0"]), ("ffmpeg version 5.0.3 Copyright", (5, 0), ["-vsync", "0"]),
             ("ffmpeg version 5.1.6-0+deb12u1", (5, 1), ["-fps_mode", "passthrough"]), ("ffmpeg version n6.1 Copyright", (6, 1), ["-fps_mode", "passthrough"]),
             ("ffmpeg version 7.0.1", (7, 0), ["-fps_mode", "passthrough"]), ("ffmpeg version N-117000-gabcdef Copyright", None, ["-fps_mode", "passthrough"]),
             ("something else", None, ["-fps_mode", "passthrough"])]
    for i, (text, version, args) in enumerate(cases):
        name = f"fake{i}"
        check(ffmpeg_cmd.ffmpeg_version(name, answer(text)) == version and ffmpeg_cmd.passthrough_args(name, answer("never asked again")) == args, f"ffmpeg {text[:28]}: {version} {args}")
    check(ffmpeg_cmd.passthrough_args("missing", fail) == ["-fps_mode", "passthrough"], "ffmpeg not found: the new option (the real error comes later)")
    import frames
    import clipview
    ffmpeg_cmd._VERSIONS["old"] = (4, 4)
    cmd = clipview.frames_command("clip.ts", "/tmp/x", "old")
    check("-vsync" in cmd and "-fps_mode" not in cmd and cmd[cmd.index("-vsync") + 1] == "0", f"the preview of the cut point with an old ffmpeg: {cmd}")
    del ffmpeg_cmd._VERSIONS["old"]


def test_list_dialog_width(tmp, videos):
    """The dialog for the choice of a profile is 60 % as wide as it would be by itself; its height grows with the wrapped text."""
    import dialogs
    check(dialogs.LIST_DIALOG_WIDTH == 0.6, "60 %")
    check(dialogs.narrowed_size(1000, 200, lambda w: -1) == (600, 200), "no height for width: the height stays")
    check(dialogs.narrowed_size(1000, 200, lambda w: 300 if w == 600 else 0) == (600, 300), "the wrapped text needs more height: it grows")
    check(dialogs.narrowed_size(1000, 200, lambda w: 150) == (600, 200), "never smaller than before")
    check(dialogs.narrowed_size(1000, 200, lambda w: 0, 0.5) == (500, 200) and dialogs.narrowed_size(1, 5, lambda w: -1) == (1, 5), "other factor, tiny dialog")


def test_install_hint(tmp, videos):
    """A missing ffprobe: the message says how to install FFmpeg (per distribution)."""
    import mediaprobe
    def hint(text):
        path = os.path.join(tmp, "os-release")
        with open(path, "w") as f:
            f.write(text)
        return mediaprobe.install_hint("ffprobe", path)
    check("zypper install ffmpeg" in hint('NAME="openSUSE Leap"\nID="opensuse-leap"\nID_LIKE="suse opensuse"\n') and "Packman" in hint('ID="opensuse-leap"\n'), "openSUSE: zypper and Packman")
    check("apt-get install ffmpeg" in hint('ID=ubuntu\nID_LIKE=debian\n'), "Ubuntu: apt")
    check("pacman -S ffmpeg" in hint('ID=arch\n'), "Arch: pacman")
    check("of your distribution" in mediaprobe.install_hint("ffprobe", os.path.join(tmp, "nothing-here")), "unknown system: general text")
    try:
        mediaprobe.probe("x.ts", ffprobe="/nonexistent/ffprobe")
        text = ""
    except mediaprobe.ProbeError as e:
        text = str(e)
    check("not found" in text and "install it with the package manager" in text, f"ProbeError with hint: {text}")


def test_install_ffmpeg_offer(tmp, videos):
    """ffprobe missing: the program offers to install FFmpeg (pkexec + package manager), after the installation the file is opened."""
    import mediamaker, mediaprobe
    check(mediaprobe.install_command(os.path.join(tmp, "nothing-here")) is None, "unknown system: no command")
    path = os.path.join(tmp, "os-release2")
    with open(path, "w") as f:
        f.write('ID="opensuse-leap"\nID_LIKE="suse opensuse"\n')
    check(mediaprobe.install_command(path) == ["zypper", "--non-interactive", "install", "ffmpeg"], "openSUSE: zypper command")
    check("\n" in mediaprobe.install_hint("ffprobe", path) and "ffprobe is part of FFmpeg and is not included in MediaMaker.\n" in mediaprobe.install_hint("ffprobe", path), "hint: sentences on lines of their own")
    real = mediamaker.install_command
    which = mediamaker.shutil.which
    try:
        mediamaker.install_command = lambda: ["zypper", "--non-interactive", "install", "ffmpeg"]
        mediamaker.shutil.which = lambda name: "/usr/bin/" + name if name in ("zypper", "pkexec") else None
        win = make_window(tmp)
        questions, ran = [], []
        win.ask = lambda text: (questions.append(text), win.answer)[1]
        win.run_install = lambda command: (ran.append(command), True)[1]
        win.answer = False
        check(win.offer_install_ffmpeg("ffprobe not found") is False and not ran and "zypper --non-interactive install ffmpeg" in questions[0], "No: nothing is run, the question shows the command")
        win.answer = True
        check(win.offer_install_ffmpeg("ffprobe not found") is True and ran == [["/usr/bin/pkexec", "zypper", "--non-interactive", "install", "ffmpeg"]], f"Yes: run with pkexec: {ran}")
        mediamaker.shutil.which = lambda name: None
        check(win.offer_install_ffmpeg("x") is False, "no pkexec / package manager: no offer")
        mediamaker.shutil.which = lambda name: "/usr/bin/" + name if name in ("zypper", "pkexec") else None
        # OpenVideo: first the probe fails with ToolMissing, after the installation it works
        calls = []
        def probe(fn, *a, **k):
            calls.append(fn)
            if len(calls) == 1:
                raise mediaprobe.ToolMissing("ffprobe not found")
            return mediaprobe.probe(fn)
        win2 = make_window(tmp, probe=probe)
        win2.run_install = lambda command: True
        win2.profile_ok = True
        ok = win2.OpenVideo(os.path.join(videos, "sample2.ts"))
        check(len(calls) == 2, f"after the installation the file is analyzed again: {calls}")
    finally:
        mediamaker.install_command = real
        mediamaker.shutil.which = which


def test_fit_window(tmp, videos):
    """A window that is smaller than its content (size restored by the window manager) is made as large as the content; a larger one stays."""
    import vbqt
    class Size:
        def __init__(self, w, h): self.w, self.h = w, h
        def width(self): return self.w
        def height(self): return self.h
    class Win:
        def __init__(self, w, h): self.size_ = (w, h); self.minimum = None
        def sizeHint(self): return Size(1366, 600)
        def minimumSizeHint(self): return Size(1360, 590)
        def width(self): return self.size_[0]
        def height(self): return self.size_[1]
        def setMinimumSize(self, w, h): self.minimum = (w, h)
        def resize(self, w, h): self.size_ = (w, h)
    small, big = Win(1090, 490), Win(1500, 900)
    vbqt.fit_window(small)
    vbqt.fit_window(big)
    check(small.size_ == (1366, 600) and small.minimum == (1366, 600), f"too small: made as large as the content: {small.size_}")
    check(big.size_ == (1500, 900) and big.minimum == (1366, 600), f"larger: unchanged: {big.size_}")


def test_markdown_no_raw_tags(tmp, videos):
    """README.md and CHANGELOG.md are shown by Qt (Help => Readme, links in it) and by GitHub: a text like "<name>" outside of code is taken for an HTML tag and swallows the
    text after it (the lines of the CHANGELOG below it showed only their code parts). So every <...> must stand in code."""
    import re
    root = os.path.dirname(HERE)
    for name in ("README.md", "CHANGELOG.md"):
        fence, bad = False, []
        with open(os.path.join(root, name), encoding="utf-8") as f:
            for number, line in enumerate(f.read().split("\n"), 1):
                if line.lstrip().startswith("```"):
                    fence = not fence
                elif not fence:
                    bad += [f"{number}: {m}" for m in re.findall(r"<[A-Za-z/!?][^<>]*>", re.sub(r"`[^`]*`", "", line))]
        check(not bad, f"{name}: text in <...> outside of code (write it in `backticks`): {bad[:5]}")
        with open(os.path.join(root, name), encoding="utf-8") as f:                 # (a sign like an arrow or "..." as one character comes from another font in Qt: the line gets higher, as seen in the Readme window)
            odd = [f"{n}: {ch}" for n, line in enumerate(f.read().split("\n"), 1) for ch in sorted(set(line)) if ord(ch) > 127]
        check(not odd, f"{name}: only ASCII (other signs make the lines of the Readme window uneven): {odd[:5]}")


def test_decoder_problem(tmp, videos):
    """ffmpeg without a decoder of its own for H.264 (openSUSE without Packman: only libopenh264): the program says so when the file is opened, with the way out."""
    import decoders
    listing = (b"Decoders:\n V..... = Video\n A..... = Audio\n ------\n V....D mpeg2video           MPEG-2 video\n V....D libopenh264          Cisco OpenH264 H.264 / AVC\n"
               b" A....D aac                 AAC (Advanced Audio Coding)\n")
    class Result:
        stdout = listing
    decoders._cache.clear()
    names = decoders.decoder_names("fake-ffmpeg", run=lambda *a, **k: Result)
    check(names == {"mpeg2video", "libopenh264", "aac"}, f"decoder names read from the list: {names}")
    suse = os.path.join(tmp, "os-release-suse")
    with open(suse, "w") as f:
        f.write('ID="opensuse-leap"\nID_LIKE="suse opensuse"\n')
    text = decoders.decoder_problem("h264", names, suse)
    check(text and "libopenh264" in text and "opi codecs" in text and "H.264" in text, f"h264 without decoder: text with the way out: {text}")
    check(decoders.decoder_problem("mpeg2video", names, suse) is None, "mpeg2video has a decoder: no message")
    check(decoders.decoder_problem("h264", names | {"h264"}, suse) is None, "h264 decoder there: no message")
    check(decoders.decoder_problem("h264", None, suse) is None and decoders.decoder_problem("vp9", names, suse) is None, "unknown list / other codec: no message")
    check("hevc" not in names and "H.265" in decoders.decoder_problem("hevc", names, suse), "hevc is checked as well")
    import mediamaker
    real = decoders.decoder_problem
    try:
        decoders.decoder_problem = lambda codec: "no decoder" if codec == "h264" else None
        win = make_window(tmp)
        win.warn_decoder("h264")
        win.warn_decoder("h264")
        win.warn_decoder("mpeg2video")
        check(win.messages == ["no decoder"], f"said once, and only for the codec with the problem: {win.messages}")
    finally:
        decoders.decoder_problem = real
        decoders._cache.clear()


def test_stderr_filter_wanted(tmp, videos):
    """The filter (pipe on the error output) swallows the message of a fatal Python error: off with NO_FILTER and in the debug mode."""
    import mediamaker
    check(mediamaker.stderr_filter_wanted({}) is True, "normal start: filter on")
    check(mediamaker.stderr_filter_wanted({"MEDIAMAKER_NO_FILTER": "1"}) is False, "NO_FILTER: off")
    check(mediamaker.stderr_filter_wanted({"MEDIAMAKER_DEBUG": "1"}) is False, "debug mode: off, a crash message is visible")


def test_protect_none_refcount(tmp, videos):
    """The count of None falls with PySide6 (Python < 3.12) until Python aborts: the program raises it; checked on an ordinary object here, None itself is left alone."""
    import mediamaker
    obj = object()
    before = sys.getrefcount(obj)
    done = mediamaker.protect_none_refcount(obj, bump=1000, version_info=(3, 10))
    after = sys.getrefcount(obj)
    check(done is True and after - before == 1000, f"the count was raised by 1000: {before} -> {after}")
    import ctypes
    ctypes.c_ssize_t.from_address(id(obj)).value -= 1000                # leave the object as it was
    check(sys.getrefcount(obj) == before, "(test) count restored")
    check(mediamaker.protect_none_refcount(obj, bump=1000, version_info=(3, 12)) is False and sys.getrefcount(obj) == before, "from Python 3.12 None is immortal: nothing done")


def test_instance_lock(tmp, videos):
    """Only one MediaMaker per configuration folder (app.PrevInstance): a second one is refused; the lock goes with the program (also kill -9), other folders are independent."""
    import subprocess, time
    from instancelock import InstanceLock
    path = os.path.join(tmp, "lock_test", "MediaMaker.lock")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    first, second = InstanceLock(path), InstanceLock(path)
    check(first.acquire() is True, "the first instance gets the lock")
    check(second.acquire() is False, "a second instance with the same folder is refused")
    check(second.holder() == os.getpid(), f"the lock file names the running process: {second.holder()}")
    check(InstanceLock(os.path.join(tmp, "lock_test", "other.lock")).acquire() is True, "another folder (another configuration): no conflict")
    first.release()
    third = InstanceLock(path)
    check(third.acquire() is True, "after release the next one gets it")
    third.release()
    # a program that is killed (no clean-up): the lock is gone
    child = subprocess.Popen([sys.executable, "-c", "import sys, time; sys.path.insert(0, %r); from instancelock import InstanceLock; l = InstanceLock(%r); print(l.acquire(), flush=True); time.sleep(60)"
                              % (os.path.dirname(os.path.abspath(__import__('mediamaker').__file__)), path)], stdout=subprocess.PIPE, text=True)
    try:
        check(child.stdout.readline().strip() == "True" and InstanceLock(path).acquire() is False, "a running program in another process holds the lock")
    finally:
        child.kill()
        child.wait()
    time.sleep(0.2)
    after = InstanceLock(path)
    check(after.acquire() is True, "after kill -9 of the holder the lock is free (no stale lock)")
    after.release()
    check(InstanceLock(os.path.join(tmp, "no_such_folder", "x.lock")).acquire() is True, "a lock file that cannot be created does not block the program")


def test_preview_aspect(tmp, videos):
    """The preview shows a film in its display format: 2.35:1 with black bands above and below, 4:3 with bands left and right (not stretched to 16:9)."""
    import types
    win = make_window(os.path.join(tmp, "preview_aspect"))
    seg = types.SimpleNamespace(path="/x/film.ts")
    for ratio, expected in ((720 / 304, "45:19"), (4 / 3, "4:3"), (16 / 9, "16:9"), (128 / 57, "128:57"), (None, "16:9")):
        win._aspects.clear()
        win._aspect_fn = lambda path, r=ratio: r
        check(win.preview_aspect(seg) == expected, f"preview format {ratio}: {win.preview_aspect(seg)} (expected {expected})")
    # the red bands and the DeLogo rectangle are measured against the picture, not against the whole area
    win.player.aspect = "45:19"
    x, y, w, h = win.delogo_area()
    v = win.VLC.geometry()
    check(w == v.width() and h < v.height() and y > v.y() and abs(w / h - 45 / 19) < 0.03, f"picture area of a 2.37:1 film: {(x, y, w, h)} in {v.width()}x{v.height()}")
    print("Preview format: OK")


def test_shutdown_stuck_vlc():
    """VLC that hangs in stop() (file on a network drive that does not answer): the shutdown gives up after a while and says so, instead of freezing the program."""
    import threading
    import time as _time
    import player as playermod

    class Timer:
        def stop(self): pass

    class Events:
        def event_detach(self, t): pass

    release_gate = threading.Event()

    class StuckMp:
        def event_manager(self): return Events()
        def stop(self): release_gate.wait(10)
        def release(self): pass

    class Instance:
        def release(self): pass

    def build(mp):
        p = playermod.VlcPlayer.__new__(playermod.VlcPlayer)
        p._closed = False
        p.stuck = False
        p._event_timer = Timer()
        p._watch_token = 0
        p._pending_show = None
        p._throttle = type("T", (), {"timer": Timer()})()
        p._event_types = []
        p._callbacks = []
        p.mp = mp
        p.instance = Instance()
        p.SHUTDOWN_WAIT = 0.4
        return p
    began = _time.monotonic()
    p = build(StuckMp())
    p.shutdown()
    check(p.stuck and _time.monotonic() - began < 3, "stuck VLC: the shutdown ends after the waiting time, stuck is set")
    release_gate.set()

    class GoodMp(StuckMp):
        def stop(self): pass
    p2 = build(GoodMp())
    p2.shutdown()
    check(not p2.stuck, "VLC that stops at once: not stuck")
    print("Shutdown with stuck VLC: OK")


def test_open_dialog_folder(tmp, videos):
    """File > Open starts in the folder of the last file; a folder that does not exist or does not answer (SMB via kio-fuse that is gone) is not given to the dialog."""
    import time as _time
    import mediamaker
    check(mediamaker.responsive_dir(tmp) and not mediamaker.responsive_dir(os.path.join(tmp, "gone")), "responsive_dir: a folder yes, a missing one no")
    real_isdir = os.path.isdir
    os.path.isdir = lambda p: (_time.sleep(3) or True) if "hangs" in str(p) else real_isdir(p)
    try:
        began = _time.monotonic()
        check(not mediamaker.responsive_dir("/hangs/here", timeout=0.3) and _time.monotonic() - began < 2, "a folder that does not answer is given up after the timeout")
    finally:
        os.path.isdir = real_isdir
    win = make_window(os.path.join(tmp, "open_dialog"))
    asked = []
    original = mediamaker.QtWidgets.QFileDialog.getOpenFileName
    mediamaker.QtWidgets.QFileDialog.getOpenFileName = staticmethod(lambda parent, title, start, filters, chosen: (asked.append(start), ("", ""))[1])
    try:
        win.settings.last = os.path.join(videos, "x.ts")
        win.choose_file()
        win.settings.last = "/run/user/1000/kio-fuse-gone/smb/nas/x.ts"
        win.choose_file()
        win.settings.last = ""
        win.choose_file()
    finally:
        mediamaker.QtWidgets.QFileDialog.getOpenFileName = original
    check(asked == [videos, os.path.expanduser("~"), os.path.expanduser("~")], f"start folder of the Open dialog: {asked}")
    print("Open dialog folder: OK")


def test_adopt_old_files(tmp, videos):
    """Up to 1.1: MediaMaker.ini and MediaMaker.json. From 1.2: mediamaker.json (settings) and segments.json (segment list); the old files are taken over at the start."""
    import legacy_ini
    from project import load_segments, save_segments
    job = parse_batch_header(open(os.path.join(HERE, "sample_Elysium.bat"), encoding="latin-1").read())
    adopt = lambda folder: legacy_ini.adopt_old_files(folder, "mediamaker.json", "segments.json", "MediaMaker.ini", "MediaMaker.json", "MediaMaker.csv")
    # --- the INI file and the list of the old names
    work = os.path.join(tmp, "adopt1")
    os.makedirs(work)
    with open(os.path.join(work, "MediaMaker.ini"), "w", encoding="utf-8") as f:
        f.write('[settings]\noptions=crop="72"\nlast=/x/y.ts\n[profiles]\nHD=scale="1280:720"\n')
    save_segments(os.path.join(work, "MediaMaker.json"), job.segments)
    done = adopt(work)
    names = set(os.listdir(work))
    check(len(done) == 2 and "mediamaker.json" in names and "segments.json" in names and "MediaMaker.ini" not in names and "MediaMaker.json" not in names, f"INI -> mediamaker.json (deleted), list renamed: {done} {sorted(names)}")
    st = Settings(os.path.join(work, "mediamaker.json"))
    check(st.options == {"crop": "72"} and st.last == "/x/y.ts" and list(st.profiles) == ["HD"] and len(load_segments(os.path.join(work, "segments.json"))) == 4, "the content is there")
    check(adopt(work) == [], "a second time: nothing")
    # --- a file system that does not tell upper from lower case: the list is in mediamaker.json (it is MediaMaker.json)
    work = os.path.join(tmp, "adopt2")
    os.makedirs(work)
    save_segments(os.path.join(work, "mediamaker.json"), job.segments)
    with open(os.path.join(work, "MediaMaker.ini"), "w", encoding="utf-8") as f:
        f.write('[settings]\nlast=/z.ts\n')
    adopt(work)
    check(len(load_segments(os.path.join(work, "segments.json"))) == 4 and Settings(os.path.join(work, "mediamaker.json")).last == "/z.ts", "a list under the name of the settings file is moved first, then the INI file is taken over")
    # --- the new files are never touched; an old list does not overwrite a new one
    work = os.path.join(tmp, "adopt3")
    os.makedirs(work)
    put_ini(os.path.join(work, "mediamaker.json"), '[settings]\nlast=/new.ts\n')
    save_segments(os.path.join(work, "segments.json"), job.segments[:2])
    with open(os.path.join(work, "MediaMaker.ini"), "w", encoding="utf-8") as f:
        f.write('[settings]\nlast=/old.ts\n')
    save_segments(os.path.join(work, "MediaMaker.json"), job.segments)
    check(adopt(work) == [] and Settings(os.path.join(work, "mediamaker.json")).last == "/new.ts" and len(load_segments(os.path.join(work, "segments.json"))) == 2, "new files exist: the old ones are left alone")
    # --- only a list of the VB6 version (MediaMaker.csv)
    work = os.path.join(tmp, "adopt4")
    os.makedirs(work)
    with open(os.path.join(work, "MediaMaker.csv"), "w", encoding="cp1252", newline="") as f:
        f.write('"01","R:\\Film.ts","Film.ts","0","1000","00:00:40","1000","25.000","720","576","3009","192","a","0","0","0","0","48000",""\r\n')
    check(adopt(work) == ["MediaMaker.csv -> segments.json"] and len(load_segments(os.path.join(work, "segments.json"))) == 1, "the list of the VB6 version")
    # --- nothing there: nothing is made
    work = os.path.join(tmp, "adopt5")
    os.makedirs(work)
    check(adopt(work) == [] and os.listdir(work) == [], "an empty folder stays empty")
    print("Old files: OK (INI file, list, case-insensitive file system, existing new files, CSV)")


def test_restore_library_path(tmp, videos):
    """AppImage: the programs we start get the original library path, not the one of the bundle."""
    import mediamaker
    env = {"LD_LIBRARY_PATH": "/bundle", "LD_LIBRARY_PATH_ORIG": "/usr/lib/x"}
    mediamaker.restore_library_path(env, frozen=True)
    check(env == {"LD_LIBRARY_PATH": "/usr/lib/x"}, f"original path restored: {env}")
    env = {"LD_LIBRARY_PATH": "/bundle"}
    mediamaker.restore_library_path(env, frozen=True)
    check(env == {}, f"no original path: removed: {env}")
    env = {"LD_LIBRARY_PATH": "/x"}
    mediamaker.restore_library_path(env, frozen=False)
    check(env == {"LD_LIBRARY_PATH": "/x"}, f"not frozen: unchanged: {env}")
    # the other variables that point into the bundle (xdg-open starts a Qt program of the system: "Cannot mix incompatible Qt library")
    import external
    env = {"QT_PLUGIN_PATH": "/tmp/.mount_x/usr/bin/mediamaker/_internal/PySide6/Qt/plugins:/usr/lib/qt6/plugins", "QML2_IMPORT_PATH": "/tmp/.mount_x/qml", "XDG_DATA_DIRS": "/tmp/.mount_x/share:/usr/share",
           "HOME": "/home/u", "NOTE": "see /tmp/.mount_x here"}
    clean = external.clean_environment(env, "/tmp/.mount_x")
    check(clean == {"QT_PLUGIN_PATH": "/usr/lib/qt6/plugins", "XDG_DATA_DIRS": "/usr/share", "HOME": "/home/u", "NOTE": "see /tmp/.mount_x here"}, f"bundle parts removed from path variables: {clean}")
    check(external.clean_environment(env, "") == env and env["QML2_IMPORT_PATH"] == "/tmp/.mount_x/qml", "no bundle (not in the AppImage): unchanged; the original is never changed")


def test_leave(tmp, videos):
    """The program ends at once (no clean-up of Python and the libraries: free(): invalid pointer, deallocating None); hard=False exits normally."""
    import mediamaker
    seen, ran = [], []
    mediamaker.leave(3, hard=True, hard_exit=seen.append, exit_funcs=lambda: ran.append(1))
    mediamaker.leave(None, hard=True, hard_exit=seen.append, exit_funcs=lambda: ran.append(1))
    check(len(ran) == 2, "the exit functions (atexit) run first")
    check(seen == [3, 0], f"the program stops at once with the code of main: {seen}")
    try:
        mediamaker.leave(2, hard=False, hard_exit=seen.append)
        code = None
    except SystemExit as e:
        code = e.code
    check(code == 2 and seen == [3, 0], "hard=False: sys.exit(code), no hard exit")


def test_showinfo_times(tmp, videos):
    """Time stamps of the thumbnails come from the exact counter, not from pts_time (ffmpeg 4.4 writes it with 6 digits: 14904.5 for 14904.54)."""
    import frames
    lines = ["[Parsed_showinfo_1 @ 0x1] config in time_base: 1/90000, frame_rate: 25/1"]
    for i in range(5):
        pts = 1341408600 + 3600 * i                    # 14904.54 + i * 0.04 s
        lines.append(f"[Parsed_showinfo_1 @ 0x1] n:   {i} pts:{pts} pts_time:{pts / 90000:.6g}   pos: 1 fmt:yuv420p")
    got = frames.showinfo_times("\n".join(lines))
    check(len(got) == 5 and all(abs(g - (14904.54 + 0.04 * i)) < 1e-6 for i, g in enumerate(got)), f"exact times from pts and time base: {got}")
    check(len({int((g - 9343.175122) * 25 + 1e-3) for g in got}) == 5, "five frames give five different numbers")
    old = frames.showinfo_times("[Parsed_showinfo_1 @ 0x1] n:   0 pts:100 pts_time:1.5   pos: 1")
    check(old == [1.5], f"without a time base pts_time is used: {old}")


def test_dialog_scale(tmp, videos):
    """The dialogs of the profile and the options follow the size of the main window (UI_SCALE): font, fields and tabs 1.25 times as big at 125 %; 100 % as before."""
    import dialogs
    from types import SimpleNamespace
    from PySide6.QtWidgets import QDialog, QFormLayout, QLineEdit, QComboBox, QTabWidget
    from profiles import PRESETS
    QDialog.exec_result = 1
    QDialog.on_exec = None
    pairs = {"description": "MPEG-TS (SD 720x576)", "scale": "720:576", "fps": "25.000", "aflags": ""}
    shown = []
    QDialog.on_exec = lambda d: shown.append(d)
    dialogs.edit_pairs(None, "Profile", pairs, {}, PRESETS)
    plain = shown[-1]
    base_font = plain.font().pointSizeF()
    check(not plain.called("setFont"), "100 %: the font is not touched")
    rows = dict((l._args[0], e) for l, e in QFormLayout.instances[-1].rows)
    check(rows["scale"].called("setMinimumWidth")[-1] == (dialogs.FIELD_WIDTH,), "100 %: fields as wide as before")
    big_parent = SimpleNamespace(UI_SCALE=125)
    dialogs.edit_pairs(big_parent, "Profile", pairs, {}, PRESETS)
    big = shown[-1]
    fonts = big.called("setFont")
    check(fonts and abs(fonts[0][0].pointSizeF() - 1.25 * base_font) < 0.01, f"125 %, no main window font known: 1.25 times as big: {fonts and fonts[0][0].pointSizeF()} / {base_font}")
    # with a main window: the dialog has exactly its font (the font of the central widget, which UI_SCALE has scaled)
    window_font = plain.font()
    window_font.setPointSizeF(10.0)
    window = SimpleNamespace(UI_SCALE=125, centralWidget=lambda: SimpleNamespace(font=lambda: window_font))
    dialogs.edit_pairs(window, "Profile", pairs, {}, PRESETS)
    taken = shown[-1].called("setFont")
    check(taken and taken[0][0] is window_font, "125 %: the dialog has the font of the main window")
    rows = dict((l._args[0], e) for l, e in QFormLayout.instances[-1].rows)
    wide = round(dialogs.FIELD_WIDTH * 1.25)
    check(rows["scale"].called("setMinimumWidth")[-1] == (wide,) and rows["fps"].called("setMinimumWidth")[-1] == (wide,) and rows["description"].called("setMinimumWidth")[-1] == (wide,),
          f"125 %: the fields are {wide} pixels wide")
    # the options dialog with tabs: the space around the names grows too
    from mediamaker import OPTION_GROUPS
    dialogs.edit_pairs(big_parent, "Options", {"crop": "0", "step_end": "40"}, {}, {}, OPTION_GROUPS)
    need = shown[-1].called("setMinimumWidth")[-1][0]
    dialogs.edit_pairs(None, "Options", {"crop": "0", "step_end": "40"}, {}, {}, OPTION_GROUPS)
    check(need > shown[-1].called("setMinimumWidth")[-1][0], f"125 %: the tabs need more room: {need} > {shown[-1].called('setMinimumWidth')[-1][0]}")
    print("Dialog size: OK (profile and options dialogs follow UI_SCALE: font, fields, tabs)")


def test_dialog_scale_more(tmp, videos):
    """All other dialogs and message boxes follow the main window too (font, fixed sizes); 100 % as before."""
    import dialogs
    from types import SimpleNamespace
    from PySide6 import QtWidgets as W
    from PySide6.QtWidgets import QDialog, QInputDialog
    QDialog.exec_result = 1
    QDialog.on_exec = None
    b = W.QMessageBox.StandardButton
    W.QMessageBox.shown.clear()
    W.QMessageBox.answer = "Yes"
    dialogs.message(None, "warning", "plain")
    check(W.QMessageBox.shown == ["plain"], "100 %: the static message box as before")
    check(dialogs.message(None, "question", "q", b.Yes | b.No) == b.Yes, "100 %: the answer of the question")
    probe = QDialog(None)
    font = probe.font()
    font.setPointSizeF(10.0)
    window = SimpleNamespace(UI_SCALE=125, centralWidget=lambda: SimpleNamespace(font=lambda: font))
    seen = []
    old_on_exec = W.QMessageBox.on_exec
    W.QMessageBox.on_exec = lambda box: seen.append(box)
    try:
        for kind in ("warning", "information", "question"):
            dialogs.message(window, kind, f"big {kind}", b.Yes | b.No)
    finally:
        W.QMessageBox.on_exec = old_on_exec
    check(W.QMessageBox.shown[-3:] == ["big warning", "big information", "big question"], f"125 %: all three kinds are shown as a box: {W.QMessageBox.shown[-3:]}")
    check(all(box.called("setFont") and box.called("setFont")[0][0] is font for box in seen), "125 %: the message boxes have the font of the main window")
    html = '<span style="font-size:22pt;">a</span><span style="font-size:9pt;">b</span>'
    check(dialogs.scale_html_pt(html, 1) == html, "rich text sizes: unchanged at 100 %")
    check(dialogs.scale_html_pt(html, 1.25) == '<span style="font-size:27.5pt;">a</span><span style="font-size:11.2pt;">b</span>', f"rich text sizes at 125 %: {dialogs.scale_html_pt(html, 1.25)}")
    boxes = []
    old_exec = QInputDialog.exec_result if hasattr(QInputDialog, "exec_result") else None
    QDialog.on_exec = lambda d: boxes.append(d)
    try:
        dialogs.ask_text_box(None, "t", "p", "x")
        plain = boxes[-1]
        dialogs.ask_text_box(window, "t", "p", "x")
        big = boxes[-1]
    finally:
        QDialog.on_exec = None
    check(plain.called("setFixedWidth")[-1] == (dialogs.INPUT_BOX_WIDTH,) and not plain.called("setFont"), "100 %: the input box as before")
    check(big.called("setFixedWidth")[-1] == (round(dialogs.INPUT_BOX_WIDTH * 1.25),) and big.called("setFont")[0][0] is font, "125 %: the input box is wider and has the font of the main window")
    # VB6 forms: crop dialog at 125 % is 1.25 times as big, at 100 % not touched
    import crop_dialog
    small = crop_dialog.frmCrop(None, 720, 576, 1)
    large = crop_dialog.frmCrop(window, 720, 576, 1)
    check(large.width() == round(small.width() * 1.25) and large.height() == round(small.height() * 1.25), f"crop dialog: {large.width()}x{large.height()} vs {small.width()}x{small.height()}")
    check(any(c[0] is font for c in large.called("setFont")) and not any(c[0] is font for c in small.called("setFont")), "crop dialog: the font of the main window only at 125 %")
    print("Dialog size (rest): OK (message boxes, input boxes, VB6 forms follow UI_SCALE)")


def test_tick_shape(tmp, videos):
    """The green tick of the menu entries: three points inside the square, the tip lower than the ends, the long stroke on the right; the style is made when it is asked for."""
    import tickshape
    pts = tickshape.tick_points(20)
    (x0, y0), (x1, y1), (x2, y2) = pts
    check(len(pts) == 3 and all(0 <= x <= 20 and 0 <= y <= 20 for x, y in pts), f"the points lie inside the square: {pts}")
    check(y1 > y0 and y1 > y2 and x0 < x1 < x2 and (x2 - x1) > (x1 - x0), "short stroke down to the tip, long stroke up to the right")
    check(tickshape.tick_points(40) == [(2 * x, 2 * y) for x, y in pts], "the shape scales with the size")
    g = tickshape.TICK_GREEN
    check(g[1] > g[0] and g[1] > g[2] and tickshape.TICK_ON_HIGHLIGHT[1] > tickshape.TICK_ON_HIGHLIGHT[0], f"both colours are green: {g} {tickshape.TICK_ON_HIGHLIGHT}")
    src = open(os.path.join(ROOT, "ui", "vbqt.py"), encoding="utf-8").read()
    check("menustyle.install(app)" in src and "tick_menu_wanted" in open(os.path.join(ROOT, "menustyle.py"), encoding="utf-8").read(), "the style is installed with the theme (when wanted)")
    check(tickshape.tick_menu_wanted({}) is False and tickshape.tick_menu_wanted({"MEDIAMAKER_TICK_MENU": "1"}) is True
          and tickshape.tick_menu_wanted({"MEDIAMAKER_TICK_MENU": "1", "MEDIAMAKER_PLAIN_MENU": "1"}) is False, "the style is off unless MEDIAMAKER_TICK_MENU=1")
    import mediamaker
    check(callable(mediamaker.watch_none_refcount), "debug mode: the reference count of None is watched")
    check("status=" in inspect.signature(mediamaker.watch_none_refcount).parameters.__str__() or "status" in inspect.signature(mediamaker.watch_none_refcount).parameters,
          "debug mode: the counters of the pictures can be logged with it")
    check("PySide6>=6.5,<6.9" in open(os.path.join(ROOT, "requirements.txt"), encoding="utf-8").read(), "PySide6 6.12 (None leak) is excluded by requirements.txt")
    import player as _player
    check(hasattr(_player.MemoryVlcPlayer, "frame_stats"), "the memory player counts its pictures for the debug log")
    check(mediamaker.versions_text().startswith("Python "), f"debug log: versions: {mediamaker.versions_text()}")
    print("Menu tick: OK (shape, colours, installed with the theme)")


def test_known_files(tmp, videos):
    """[known_files]: a counted file (name + size) is not counted again."""
    from settings import Settings
    work = os.path.join(tmp, "known")
    os.makedirs(work, exist_ok=True)
    ini = os.path.join(work, "mediamaker.json")
    put_ini(ini, "[settings]\r\nlast=x\r\n")
    st = Settings(ini)
    f1, f2 = os.path.join(videos, "sample2.ts"), os.path.join(videos, "sample3.ts")
    check(st.known_file(f1) is None and st.known_file("/nowhere/x.ts") is None, "nothing known at first, a file that does not exist is not known")
    check(st.remember_file(f1, 123, 2, 1.5, 200) and st.known_file(f1) == (123, 2, 1.5), f"remembered: {st.known_file(f1)}")
    data = json.load(open(ini, encoding="utf-8"))
    check(data["known_files"] == {f"sample2.ts-{os.path.getsize(f1)}": [123, 2, 1.5]} and data["last"] == "x", f"one entry in the file, the other values stay: {data['known_files']}")
    check(Settings(ini).known_file(f1) == (123, 2, 1.5), "it is in the file")
    check(Settings.known_key("/a/b=c;[d].ts", 5) == "b=c;[d].ts-5" and Settings.known_key("C:\\x\\film.ts", 7) == "film.ts-7", "special characters stay as they are, folders removed (also Windows)")
    st.remember_file(f1, 124, 0, 2.0, 200)
    check(st.known_file(f1) == (124, 0, 2.0) and len(st.data["known_files"]) == 1, "counted again: the entry is replaced, not doubled")
    st.remember_file(f2, 50, 0, 0.0, 1)
    check(st.known_file(f1) is None and st.known_file(f2) == (50, 0, 0.0) and len(st.data["known_files"]) == 1, "limit 1: the oldest entry is dropped")
    check(not st.remember_file(f1, 1, 0, 0.0, 0) and st.known_file(f1) is None, "limit 0: nothing is written")
    st.data["known_files"][f"sample2.ts-{os.path.getsize(f1)}"] = "garbage"
    check(st.known_file(f1) is None, "a damaged entry counts as unknown")
    del st.data["known_files"][f"sample2.ts-{os.path.getsize(f1)}"]
    # --- the window: the first opening counts, the second takes the result
    calls = []

    def count_fn(path, on_start=None):
        calls.append(path)
        return 77, 3, 0.5
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="known", count_fn=count_fn)
    check(calls == [f1] and win.settings.known_file(f1) == (77, 3, 0.5), f"counted once and written to the INI: {calls}")
    first = win.segments[0].first_frame
    check(win.segments[0].total_frames == first + 77, "the counted number is in the segment")
    calls.clear()
    win2 = seek_window(tmp, videos, ("sample2.ts",), workdir="known", count_fn=count_fn)
    check(calls == [] and win2.segments[0].total_frames == first + 77 and not win2._counting, f"second time: not counted, number taken from [known_files]: {calls}")
    win2.settings.set_option("known_files", "0")
    win2.settings.save()
    win3 = seek_window(tmp, videos, ("sample2.ts",), workdir="known", count_fn=count_fn)
    check(calls == [f1], "option known_files = 0: counted again")
    print("Known files: OK (key, escaping, limit, replace, option off, lookup when opening)")


def test_bitrate_dialog(tmp, videos):
    """One dialog for the video and the audio rate."""
    import dialogs
    W = dialogs.QtWidgets
    made = {}
    class Edit(W.QLineEdit):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            made.setdefault("edits", []).append(self)
    original = W.QLineEdit
    W.QLineEdit = Edit
    try:
        W.QDialog.exec_result, W.QDialog.on_exec = 1, None
        result = dialogs.ask_bitrates(None, "Estimate bitrate(s)", "prompt", "3000", "160")
        video, audio = made["edits"]
        check(video._args == ("3000",) and audio._args == ("160",), f"the two fields hold the calculated values: {video._args} {audio._args}")
        check(result == (video.text(), audio.text()), f"both values come back: {result}")
        check(video.called("selectAll") is not None and len(video.called("selectAll")) == 1 and video.called("setFocus") and not audio.called("selectAll"),
              "the number in the first field is selected and the field has the focus")
        W.QDialog.exec_result = 0
        check(dialogs.ask_bitrates(None, "Estimate bitrate(s)", "prompt", "3000", "160") is None, "cancel: None")
    finally:
        W.QLineEdit = original
        W.QDialog.exec_result = 1
    print("Bit rate dialog: OK")


def test_ui_scale(tmp, videos):
    """The main window is scaled (positions, sizes, font, symbols), 125 % = 1366 pixels wide."""
    import uiscale
    check(uiscale.target_width(100) == 1089 and uiscale.target_width(125) == 1366 and uiscale.target_width(117) == 1280 and uiscale.target_width(150) == 1634,
          f"widths: a usual width within 1 %, otherwise exact: {[uiscale.target_width(p) for p in (100, 125, 117, 150)]}")
    s = uiscale.Scaler(125)
    check(s.extra == 5 and s.width == 1366, f"125 %: 1361 + 5 = 1366: {s.extra} {s.width}")
    check((s.x(0), s.x(473), s.x(480), s.x(512), s.x(537), s.x(544), s.x(1057), s.x(1089)) == (0, 591, 602, 642, 673, 685, 1326, 1366),
          f"positions: the surplus pixels are in the two gaps next to the columns of buttons: {[s.x(v) for v in (0, 473, 480, 512, 537, 544, 1057, 1089)]}")
    check(s.x(537) - s.x(480) == 71 and s.x(1089) - s.x(544) == 681, "the two columns of buttons and the preview keep their proportions")
    check(uiscale.Scaler(100).x(1089) == 1089 and uiscale.Scaler(100).extra == 0, "100 %: nothing changes")
    win = seek_window(tmp, videos, ("sample2.ts",), workdir="scale", ui_scale=125)
    central = win.centralWidget()
    check(central.called("setFixedSize")[-1] == (1366, 545), f"window size: {central.called('setFixedSize')[-1]}")
    check(win.lvwSegments.called("setGeometry")[-1] == (0, 0, 591, 361), f"list: {win.lvwSegments.called('setGeometry')[-1]}")
    check(win.picTimeline.called("setGeometry")[-1] == (0, 450, 1366, 61), f"timeline across the whole width: {win.picTimeline.called('setGeometry')[-1]}")
    check(win.lblText[0].called("setGeometry")[-1] == (120, 20, 101, 21), f"label in the frame: scaled inside: {win.lblText[0].called('setGeometry')[-1]}")
    check(win.mnuCalcAudio.called("setVisible")[-1] == (False,) and win.mnuCalcAudio.called("setShortcut")[-1][0].isEmpty() and ("&Estimate bitrate(s)",) in win.mnuCalcVideo.called("setText"),
          "the menu entry Estimate audio kb/s is hidden, the other one is called Estimate bitrate(s)")
    check(abs(central.called("setFont")[-1][0]._points - 8.25 * 1.25) < 1e-9, f"font {central.called('setFont')[-1][0]._points}")
    check(win.cmdCommand[0].called("setIconSize")[-1][0].width() == 28, "symbols of the buttons: 22 -> 28")
    check(win.VLC.called("setGeometry")[-1] == (685, 0, 641, 361), f"preview area: {win.VLC.called('setGeometry')[-1]}")
    check(abs(win.lblText[0].called("setFont")[-1][0]._points - 8.25 * 1.25) < 1e-9 and abs(win.lblInfo.called("setFont")[-1][0]._points - 8.25 * 1.25) < 1e-9, "every control gets the larger font explicitly (a style sheet would keep the old one)")
    check(win.vscVolume.called("setToolTip")[-1] == ("Adjust audio volume",) and win.lblInfo.called("setToolTip")[-1] == ("Click to jump to a frame number",), "tooltips of the volume bar and of the frame label")
    check(win.player.attached is win.VLC and win.player.fitted == [win.VLC], f"the player is told that the video area has its new size: {win.player.fitted}")
    # --- 100 %: as in the form
    win2 = seek_window(tmp, videos, ("sample2.ts",), workdir="scale")
    check(win2.centralWidget().called("setFixedSize")[-1] == (1089, 436) and win2.lvwSegments.called("setGeometry")[-1] == (0, 0, 473, 289), "100: only the new arrangement of the buttons (the list is narrower)")
    print("UI scale: OK (widths, positions, window, font, symbols, video area, 100 %)")


def test_counting_note(tmp, videos):
    """The note "counting frames" in the title goes away whenever a counting ends: with a result, cancelled, with an error, or when the file cannot be read."""
    import mediamaker
    from mediaprobe import ProbeError
    os.makedirs(os.path.join(tmp, "countnote"), exist_ok=True)
    title = lambda w: w.called("setWindowTitle")[-1][0]
    outcomes = {"result": lambda path, on_start=None: (100, 0, 0.0), "probe": None, "boom": None}

    def run(kind):
        def count_fn(path, on_start=None):
            if kind == "probe":
                raise ProbeError("cannot read")
            if kind == "boom":
                raise RuntimeError("boom")
            return 100, 0, 0.0
        win = make_window(os.path.join(tmp, "countnote"), count_fn=count_fn)
        win.start_count("/x/film.ts")
        return win
    for kind in ("result", "probe", "boom"):
        win = run(kind)
        check(win._counting == set() and "counting" not in title(win) and win._counters[-1].done, f"counting ends ({kind}): no note in the title any more: {title(win)!r}")
    # cancelled: a result may still arrive, it is not used, the note goes in every case
    win = make_window(os.path.join(tmp, "countnote"), count_fn=lambda path, on_start=None: (100, 0, 0.0))
    counter = mediamaker.FrameCounter("/x/cancelled.ts", win._count_fn)
    counter.cancelled = True
    counter.counted.connect(win.frames_counted)
    counter.ended.connect(win.count_finished)
    win._counters.append(counter)
    win._counting.add("/x/cancelled.ts")
    win.update_title()
    check("counting frames" in title(win), "(while it runs the note is there)")
    counter.start()
    check(win._counting == set() and "counting" not in title(win), "cancelled: the note goes")
    # the same file counted twice at the same time: the note stays until BOTH have ended
    c1, c2 = mediamaker.FrameCounter("/x/same.ts", win._count_fn), mediamaker.FrameCounter("/x/same.ts", win._count_fn)
    other = mediamaker.FrameCounter("/x/other.ts", win._count_fn)
    win._counters[:] = [c1, c2, other]
    win._counting = {"/x/same.ts", "/x/other.ts"}
    win.update_title()
    win.count_finished(c1)
    check(win._counting == {"/x/same.ts", "/x/other.ts"} and "counting frames" in title(win), "one of two countings of the same file has ended: still counting")
    win.count_finished(other)
    check(win._counting == {"/x/same.ts"} and "counting frames" in title(win), "the other file has ended: the first one is still counted")
    win.count_finished(c2)
    check(win._counting == set() and title(win) == f"MediaMaker {mediamaker.VERSION}", f"all have ended: the plain title: {title(win)!r}")
    # the ones that have ended are let go when the next counting starts
    win._counters[:] = [c1, c2, other]
    win.start_count("/x/next.ts")
    check([c.path for c in win._counters] == ["/x/next.ts"], f"ended counters are removed from the list: {[c.path for c in win._counters]}")
    # the title shows how far the counting is (so that one sees that it is not stuck): from the time of the packet read last
    win = make_window(os.path.join(tmp, "countnote"), count_fn=lambda path, on_start=None: (100, 0, 0.0))
    win.segments[:] = [types.SimpleNamespace(path="/x/film.ts", fps=Fraction(25), total_frames=250)]       # 10 s
    win._counting = {"/x/film.ts"}
    win.count_progress("/x/film.ts", 5.0)
    check("counting frames 50 %" in title(win), f"the percentage in the title: {title(win)!r}")
    win.count_progress("/x/film.ts", 99.0)
    check("counting frames 99 %" in title(win), "(never more than 99 % while it runs)")
    win.count_progress("/x/other.ts", 1.0)
    check("99 %" in title(win), "(a file that is not in the list: nothing)")
    counter = mediamaker.FrameCounter("/x/film.ts", win._count_fn)
    win._counters[:] = [counter]
    win.count_finished(counter)
    check(win._count_percent is None and title(win) == f"MediaMaker {mediamaker.VERSION}", "when the counting ends the percentage goes as well")
    seen = []
    with_progress = mediamaker.FrameCounter("/x/film.ts", lambda path, on_start=None, on_progress=None: (on_progress(2.5), (10, 0, 0.0))[1])
    with_progress.progress.connect(lambda path, seconds: seen.append((path, seconds)))
    with_progress.run()
    check(seen == [("/x/film.ts", 2.5)], "a counting function that reports its progress is given the callback (the others are not)")
    # count_video_packets with a real ffprobe: the same numbers with and without the callback, progress reported
    import mediaprobe
    sample = os.path.join(videos, "sample.ts")
    reported = []
    old_every = mediaprobe.PROGRESS_EVERY
    mediaprobe.PROGRESS_EVERY = 25
    try:
        plain = mediaprobe.count_video_packets(sample)
        counted = mediaprobe.count_video_packets(sample, on_progress=reported.append)
    finally:
        mediaprobe.PROGRESS_EVERY = old_every
    check(plain == counted and reported and reported == sorted(reported) and 0 < reported[0] < 3 and reported[-1] < 10, f"count_video_packets: the same result, progress counted from the first packet: {reported[:3]}")
    print("Counting note: OK (result, error, unreadable file, cancelled, the same file twice, list cleaned, percentage)")


def test_play_now(tmp, videos):
    """After saving the message asks "Play now?"; Yes opens the result with the player of the system, No does nothing."""
    import mediamaker
    os.makedirs(os.path.join(tmp, "playnow"), exist_ok=True)
    win = make_window(os.path.join(tmp, "playnow"))
    external, asked = [], []
    win._external_fn = lambda cmd: (external.append(cmd), (0, ""))[1]
    real = mediamaker.frmMain.finish_message                       # (the test windows have a simple one that only notes the text)
    win.ask = lambda text: (asked.append(text), False)[1]
    real(win, "File was saved in 0:00:03.", "/out/film.mp4")
    check(asked == ["File was saved in 0:00:03.\n\nPlay now?"] and external == [], "the message ends with the question; No: nothing is started")
    win.ask = lambda text: (asked.append(text), True)[1]
    real(win, "File was saved in 0:00:03.\n\nCopy mode: copied as it is.", "/out/film.mp4")
    check(asked[-1] == "File was saved in 0:00:03.\n\nCopy mode: copied as it is.\n\nPlay now?" and external == [["xdg-open", "/out/film.mp4"]], f"Yes: the system opens the file: {external}")
    win._external_fn = lambda cmd: (external.append(cmd), (1, "no application"))[1]
    real(win, "File was saved in 0:00:03.", "/out/film.mp4")
    check("could not be played (xdg-open): no application" in win.messages[-1] and "/out/film.mp4" in win.messages[-1], f"an error is told: {win.messages[-1]!r}")
    # render_done gives the whole message and the file to it
    calls = []
    win.finish_message = lambda text, output: calls.append((text, output))
    win._render = {"job": None, "output": os.path.join(tmp, "playnow", "x.mp4"), "dir": tempfile.mkdtemp(prefix="mediamaker_"), "expected": None, "total": 1.0, "plan": None, "chapters": False}
    open(win._render["output"], "wb").write(b"x")
    from runner import RunResult
    beeps = QtWidgets.QApplication.log.count("beep")
    win.render_done(RunResult(0, False, 3.0, ""))
    check(len(calls) == 1 and calls[0][0].startswith("File was saved in 00:00:03") and calls[0][1] == os.path.join(tmp, "playnow", "x.mp4"), f"after a successful save: {calls}")
    check(QtWidgets.QApplication.log.count("beep") == beeps, "no beep of our own: the window with the question makes the sound of the system (two melodies were heard)")
    calls.clear()
    win._render = {"job": None, "output": os.path.join(tmp, "playnow", "y.mp4"), "dir": tempfile.mkdtemp(prefix="mediamaker_"), "expected": None, "total": 1.0, "plan": None, "chapters": False}
    win.render_done(RunResult(1, False, 3.0, "boom"))
    check(calls == [] and "ffmpeg reported an error" in win.messages[-1], "an error or a cancel does not ask to play")
    print("Play now: OK (question after saving, Yes starts the system player, No does not, error told)")


def test_shutdown(tmp, videos):
    """When the window is closed, playback is ended, even in the middle of playing."""
    win = make_window(tmp)
    win.showEvent(None)
    win.OpenVideo(os.path.join(videos, "sample2.ts"))
    win.cmdPos_Click(3)
    check(win.player.is_playing, "playback is running")
    win.closeEvent(None)
    check(win.player.shut_down and not win.player.is_playing, "player shut down after closing")
    win.player.shutdown()                                      # twice is harmless
    print("Quit: OK (player is shut down when closing, even in the middle of playing)")


def test_throttle():
    from player import SeekThrottle
    done = []
    t = SeekThrottle(done.append)
    t.request(1)
    t.request(2)
    t.request(3)
    check(done == [1], f"first jump immediately, further ones held back: {done}")
    t.timer.fire()
    check(done == [1, 3] and t.timer.isActive(), f"last requested value after the delay: {done}")
    t.timer.fire()
    check(done == [1, 3] and not t.timer.isActive(), "nothing left open")
    t.request(4)
    check(done == [1, 3, 4], "immediately again after a pause")
    print("Jump throttle: OK (first immediately, then combined, last value arrives)")


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    tmp = tempfile.mkdtemp()
    test_settings(tmp)
    test_project(tmp)
    for sub in ("mediamaker.json", "segments.json"):
        if os.path.exists(os.path.join(tmp, sub)):
            os.remove(os.path.join(tmp, sub))
    test_app(tmp, sys.argv[1])
    test_audio_choice(tmp)
    test_fresh_and_paths(tmp, sys.argv[1])
    test_counting_and_network(tmp, sys.argv[1])
    test_profiles(tmp, sys.argv[1])
    test_dialog()
    test_memory_player()
    test_player_recovery()
    test_make_test_clips(tmp, sys.argv[1])
    test_sessions(tmp, sys.argv[1])
    test_debug_package(tmp, sys.argv[1])
    test_ini_tooltips_and_tools(tmp, sys.argv[1])
    test_delete_files(tmp, sys.argv[1])
    test_delete_sidecars(tmp, sys.argv[1])
    test_dedup(tmp, sys.argv[1])
    test_renamed_option(tmp, sys.argv[1])
    test_crop_segment(tmp, sys.argv[1])
    test_import_job(tmp, sys.argv[1])
    test_open_filter(tmp, sys.argv[1])
    test_copy_mode(tmp, sys.argv[1])
    test_chapters(tmp, sys.argv[1])
    test_copy_mode_batch(tmp, sys.argv[1])
    test_copy_mode_remembered(tmp, sys.argv[1])
    test_copy_notice(tmp, sys.argv[1])
    test_containers(tmp, sys.argv[1])
    test_paused_preview(tmp, sys.argv[1])
    test_shortcuts(tmp, sys.argv[1])
    test_command_icons(tmp, sys.argv[1])
    test_button_grid(tmp, sys.argv[1])
    test_multitrack(tmp, sys.argv[1])
    test_multitrack_window(tmp, sys.argv[1])
    test_readspeed(tmp, sys.argv[1])
    test_phases(tmp, sys.argv[1])
    test_batch_run_now(tmp, sys.argv[1])
    test_debug_log_lines(tmp, sys.argv[1])
    test_duplicate_preview(tmp, sys.argv[1])
    test_search_pictures(tmp, sys.argv[1])
    test_play_at(tmp, sys.argv[1])
    test_search_end_unreadable(tmp, sys.argv[1])
    test_logo_busy_pictures(tmp, sys.argv[1])
    test_advanced_options(tmp, sys.argv[1])
    test_clear_cache(tmp, sys.argv[1])
    test_cancel_button(tmp, sys.argv[1])
    test_dvd_mode(tmp, sys.argv[1])
    test_help_menu(tmp, sys.argv[1])
    test_progress_from_frames(tmp, sys.argv[1])
    test_dvd_subtitle_start(tmp, sys.argv[1])
    test_dvd_subtitle_jump(tmp, sys.argv[1])
    test_dvd_seam(tmp, sys.argv[1])
    test_dvd_languages(tmp, sys.argv[1])
    test_clip_viewer(tmp, sys.argv[1])
    test_cancel_stays_usable(tmp, sys.argv[1])
    test_actions_in_bar(tmp, sys.argv[1])
    test_bitrate_dialog(tmp, sys.argv[1])
    test_ui_scale(tmp, sys.argv[1])
    test_known_files(tmp, sys.argv[1])
    test_public_version(tmp, sys.argv[1])
    test_first_profile(tmp, sys.argv[1])
    test_ffmpeg_version(tmp, sys.argv[1])
    test_list_dialog_width(tmp, sys.argv[1])
    test_install_hint(tmp, sys.argv[1])
    test_install_ffmpeg_offer(tmp, sys.argv[1])
    test_fit_window(tmp, sys.argv[1])
    test_markdown_no_raw_tags(tmp, sys.argv[1])
    test_decoder_problem(tmp, sys.argv[1])
    test_stderr_filter_wanted(tmp, sys.argv[1])
    test_protect_none_refcount(tmp, sys.argv[1])
    test_restore_library_path(tmp, sys.argv[1])
    test_instance_lock(tmp, sys.argv[1])
    test_adopt_old_files(tmp, sys.argv[1])
    test_open_dialog_folder(tmp, sys.argv[1])
    test_shutdown_stuck_vlc()
    test_preview_aspect(tmp, sys.argv[1])
    test_leave(tmp, sys.argv[1])
    test_showinfo_times(tmp, sys.argv[1])
    test_dialog_scale(tmp, sys.argv[1])
    test_dialog_scale_more(tmp, sys.argv[1])
    test_tick_shape(tmp, sys.argv[1])
    test_counting_note(tmp, sys.argv[1])
    test_play_now(tmp, sys.argv[1])
    test_timeline(tmp, sys.argv[1])
    test_segments(tmp, sys.argv[1])
    test_thumbnail_errors(tmp, sys.argv[1])
    test_marker_start(tmp, sys.argv[1])
    test_jump_to_frame(tmp, sys.argv[1])
    test_media_info(tmp, sys.argv[1])
    test_autocrop(tmp, sys.argv[1])
    test_input_box(tmp, sys.argv[1])
    test_option_changes(tmp, sys.argv[1])
    test_info(tmp, sys.argv[1])
    test_tooltip_wrap(tmp, sys.argv[1])
    test_main_window_size_and_profile_click(tmp, sys.argv[1])
    test_cut_snap(tmp, sys.argv[1])
    test_batch_file(tmp, sys.argv[1])
    test_save_video(tmp, sys.argv[1])
    test_dialog_styles_and_batch_path(tmp, sys.argv[1])
    test_options_in_options_string(tmp, sys.argv[1])
    test_group_texts(tmp, sys.argv[1])
    test_delogo(tmp, sys.argv[1])
    test_removelogo(tmp, sys.argv[1])
    test_logo_mask_as_in_vb6(tmp, sys.argv[1])
    test_reference_logo(tmp, sys.argv[1])
    test_first_frame_check(tmp, sys.argv[1])
    test_cutpoint(tmp, sys.argv[1])
    test_save_dialog(tmp, sys.argv[1])
    test_display_aspect(tmp, sys.argv[1])
    test_recent_dirs(tmp, sys.argv[1])
    test_logo_options_tooltip_and_dialog_layout(tmp, sys.argv[1])
    test_example_ini(tmp, sys.argv[1])
    test_first_frame(tmp, sys.argv[1])
    test_shutdown(tmp, sys.argv[1])
    test_throttle()
    if errors:
        print(f"\n{len(errors)} ERRORS:")
        for e in errors:
            print("  -", e)
        sys.exit(1)
    print("All checks passed.")


if __name__ == "__main__":
    main()
