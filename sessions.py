"""Sessions: a snapshot of the work (the segment list and the settings) that can be restored later.

VB6 copied the files into a folder named with the time and pushed it into a 7-Zip archive. Here every session is a small zip file of its own
(standard library, no extra program) in the folder `sessions` next to the settings file:

    2026.10.25_14-03-12.zip
        settings.json       the settings (profiles, options, tool paths ...), the file mediamaker.json
        segments.json       the segment list (the masks of the logo filters are part of it), the file segments.json
        MediaMaker.chapters the chapters for ffmpeg, if there were any (only valid for this segment list)
        session.json        what the session is: time, note, number of segments, their titles, program version, whether copy mode was on

One file per session means: nothing is rewritten when a session is added, deleting a session is deleting a file, a session can be copied or sent
by mail, any archive program opens it, and a damaged session does not harm the others. The name is the time (as in VB6), so the list is sorted by time.

Sessions of the versions up to 1.1 (MediaMaker.ini and MediaMaker.json in the zip) can still be restored: the INI file is converted (legacy_ini.py).
"""
from __future__ import annotations

import datetime
import json
import os
import zipfile
from dataclasses import dataclass, field
from typing import Optional

FORMAT = "mediamaker-session"
EXTENSION = ".zip"
MANIFEST = "session.json"
SETTINGS_NAME = "settings.json"
LIST_NAME = "segments.json"
CHAPTERS_NAME = "MediaMaker.chapters"
OLD_INI_NAME = "MediaMaker.ini"                  # sessions of the versions up to 1.1
OLD_LIST_NAME = "MediaMaker.json"
PARTS = {"settings": SETTINGS_NAME, "list": LIST_NAME, "chapters": CHAPTERS_NAME}


class SessionError(Exception):
    """A session cannot be read or restored."""


@dataclass
class SessionInfo:
    stamp: str                       # the name without extension: yyyy.mm.dd_hh-mm-ss
    path: str
    created: str = ""                # ISO time from the manifest (else from the stamp)
    note: str = ""
    segments: int = 0
    titles: list = field(default_factory=list)
    program: str = ""
    size: int = 0
    has_settings: bool = False
    has_list: bool = False
    has_chapters: bool = False
    copy_mode: bool = False          # copy mode was switched on when the session was saved
    tracks: dict = field(default_factory=dict)   # the choice of the multitrack dialog (options audio_tracks / subtitle_tracks of tracks.py), empty: none
    ok: bool = True                  # False: the file is not a readable session

    def describe(self) -> str:
        """One line for the list of sessions."""
        when = self.created.replace("T", " ")[:19] if self.created else self.stamp
        if not self.ok:
            return f"{when}  (damaged: {os.path.basename(self.path)})"
        what = f"{self.segments} segment{'s' if self.segments != 1 else ''}"
        if self.titles:
            what += f": {self.titles[0]}" + (f" (+{len(self.titles) - 1})" if len(self.titles) > 1 else "")
        return f"{when}  {what}" + ("  [copy mode]" if self.copy_mode else "") + (f"  - {self.note}" if self.note else "")


def default_directory(settings_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(settings_path)), "sessions")


def new_stamp(now: Optional[datetime.datetime] = None) -> str:
    return (now or datetime.datetime.now()).strftime("%Y.%m.%d_%H-%M-%S")


def _stamp_to_iso(stamp: str) -> str:
    try:
        return datetime.datetime.strptime(stamp[:19], "%Y.%m.%d_%H-%M-%S").isoformat(timespec="seconds")
    except ValueError:
        return ""


def read_info(path: str) -> SessionInfo:
    """Information about a session file; `ok` is False if it is no readable session."""
    stamp = os.path.splitext(os.path.basename(path))[0]
    info = SessionInfo(stamp=stamp, path=path, created=_stamp_to_iso(stamp), size=os.path.getsize(path) if os.path.exists(path) else 0)
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            info.has_settings = SETTINGS_NAME in names or OLD_INI_NAME in names
            info.has_list = LIST_NAME in names or OLD_LIST_NAME in names
            info.has_chapters = CHAPTERS_NAME in names
            if MANIFEST in names:
                data = json.loads(z.read(MANIFEST).decode("utf-8"))
                if data.get("format") != FORMAT:
                    raise SessionError("not a MediaMaker session")
                info.created = data.get("created", info.created)
                info.note = data.get("note", "")
                info.segments = int(data.get("segments", 0))
                info.titles = list(data.get("titles", []))
                info.program = data.get("program", "")
                info.copy_mode = bool(data.get("copy_mode", False))
                info.tracks = {k: str(v) for k, v in dict(data.get("tracks") or {}).items()}
            elif not (info.has_settings or info.has_list):
                raise SessionError("no files of a session")
    except (zipfile.BadZipFile, OSError, ValueError, SessionError):
        info.ok = False
    return info


def list_sessions(directory: str) -> list[SessionInfo]:
    """All sessions in the folder, the newest first. Other files are ignored."""
    if not os.path.isdir(directory):
        return []
    files = [f for f in os.listdir(directory) if f.lower().endswith(EXTENSION)]
    return [read_info(os.path.join(directory, f)) for f in sorted(files, reverse=True)]


def create_session(directory: str, settings_path: str, list_path: str, segments: list, note: str = "", program: str = "",
                   now: Optional[datetime.datetime] = None, chapters_path: str = "", copy_mode: bool = False, tracks: Optional[dict] = None) -> SessionInfo:
    """Writes a new session file (first under a temporary name, so that a failure leaves no half file) and returns its information."""
    os.makedirs(directory, exist_ok=True)
    stamp = new_stamp(now)
    name, n = stamp, 1
    while os.path.exists(os.path.join(directory, name + EXTENSION)):
        n += 1                                       # a second session within the same second
        name = f"{stamp}_{n}"
    path = os.path.join(directory, name + EXTENSION)
    manifest = {"format": FORMAT, "version": 1, "created": (now or datetime.datetime.now()).isoformat(timespec="seconds"),
                "note": " ".join(note.split()), "program": program, "segments": len(segments),
                "titles": [s.name for s in segments], "copy_mode": bool(copy_mode), "tracks": dict(tracks or {}),
                "files": [n for n, p in ((SETTINGS_NAME, settings_path), (LIST_NAME, list_path), (CHAPTERS_NAME, chapters_path)) if p and os.path.exists(p)]}
    part = path + ".part"
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
            for arcname, source in ((SETTINGS_NAME, settings_path), (LIST_NAME, list_path), (CHAPTERS_NAME, chapters_path)):
                if source and os.path.exists(source):
                    z.write(source, arcname)
            z.writestr(MANIFEST, json.dumps(manifest, indent=2, ensure_ascii=False))
        os.replace(part, path)
    finally:
        if os.path.exists(part):
            os.remove(part)
    return read_info(path)


def restore_session(info: SessionInfo, settings_path: str, list_path: str, parts: tuple = ("settings", "list"), chapters_path: str = "") -> list[str]:
    """Puts the files of the session back (each one replaced in one step). Returns the names of the restored files. The part "chapters" is
    restored if the session has chapters (it is no error if it has none). A session of the versions up to 1.1 has MediaMaker.ini (converted into the
    new settings file) and MediaMaker.json (the segment list).

    Everything is read and checked first (zip intact, the list is a MediaMaker list), only then something is written."""
    wanted = [p for p in parts if p != "chapters" or (info.has_chapters and chapters_path)]
    targets = {"settings": settings_path, "list": list_path, "chapters": chapters_path}
    try:
        with zipfile.ZipFile(info.path) as z:
            bad = z.testzip()
            if bad:
                raise SessionError(f"The session is damaged ({bad}).")
            names = z.namelist()
            data = {}
            for part in wanted:
                if part == "settings":
                    name = SETTINGS_NAME if SETTINGS_NAME in names else OLD_INI_NAME
                elif part == "list":
                    name = LIST_NAME if LIST_NAME in names else OLD_LIST_NAME
                else:
                    name = CHAPTERS_NAME
                if name not in names:
                    raise SessionError(f"The session has no {PARTS[part]}.")
                content = z.read(name)
                if part == "settings" and name == OLD_INI_NAME:
                    import legacy_ini
                    content = legacy_ini.ini_to_json_text(content)
                data[part] = content
    except (zipfile.BadZipFile, OSError) as e:
        raise SessionError(f"The session cannot be read: {e}") from e
    if "list" in data:
        try:
            if json.loads(data["list"].decode("utf-8")).get("format") != "mediamaker-segments":
                raise ValueError
        except ValueError as e:
            raise SessionError("The segment list in the session is not a MediaMaker list.") from e
    if "settings" in data:
        try:
            if json.loads(data["settings"].decode("utf-8")).get("format") != "mediamaker-settings":
                raise ValueError
        except ValueError as e:
            raise SessionError("The settings in the session are not MediaMaker settings.") from e
    for part, content in data.items():
        target = targets[part]
        tmp = target + ".part"
        with open(tmp, "wb") as f:
            f.write(content)
        os.replace(tmp, target)
    return [PARTS[p] for p in data]


def delete_session(info: SessionInfo) -> None:
    os.remove(info.path)
