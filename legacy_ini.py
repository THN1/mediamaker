"""Taking over the files of the versions up to 1.1: MediaMaker.ini (settings, options, profiles) and MediaMaker.json (the segment list).

From 1.2 the settings are in `mediamaker.json` and the segment list in `segments.json`. At the first start the old files are taken over and the INI file is
deleted (the segment list is only renamed). A session of the old kind (zip with MediaMaker.ini) is converted the same way when it is restored.
Qt is not used here.
"""
from __future__ import annotations

import json
import os
from typing import Optional

from cutlist import parse_kv


def decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")                # the INI file of the VB6 version is ANSI


def parse_ini(text: str) -> dict:
    """INI text -> {section (lower case): {key: value}}; comments (;) and lines without = are ignored. The keys keep their case (names of profiles)."""
    sections: dict = {}
    current = None
    for line in text.replace("\r\n", "\n").split("\n"):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            current = sections.setdefault(s[1:-1].strip().lower(), {})
        elif current is not None and s and not s.startswith(";") and "=" in s:
            key, _, value = s.partition("=")
            current[key.strip()] = value.strip()
    return sections


# settings that used to be keys of their own in [settings]; they are options now
SEPARATE_OPTIONS = ("batch", "player", "dialog_style", "vlc_args", "hide_messages")


def to_data(text: str) -> dict:
    """The content of an INI file as the data of the new settings file (see settings.Settings.empty_data)."""
    ini = parse_ini(text)
    main = {k.lower(): v for k, v in ini.get("settings", {}).items()}
    options = parse_kv(main.get("options", ""))
    for key in SEPARATE_OPTIONS:                                      # (1.0 and earlier: keys of their own, the value in options= wins)
        if key in main and key not in options:
            options[key] = main[key].strip()
    for section in ("tools.linux", "tools.windows", "tools"):          # [tools.linux] vlc=: an option now; avidemux= is dropped
        value = {k.lower(): v for k, v in ini.get(section, {}).items()}.get("vlc", "").split("|")[0].strip()
        if value and not options.get("vlc"):
            options["vlc"] = value
    known = {}
    for key, value in ini.get("known_files", {}).items():              # name-size = frames,dropped,key_pts (the characters %xx of the name are written as they are)
        try:
            frames, dropped, key_pts = value.split(",")
            known[_unquote(key)] = [int(frames), int(dropped), float(key_pts)]
        except ValueError:
            continue
    return {"format": "mediamaker-settings", "version": 1, "options": options, "profile": parse_kv(main.get("profile", "")),
            "profiles": {name: parse_kv(value) for name, value in ini.get("profiles", {}).items()},
            "last": main.get("last", ""), "copy_mode": main.get("copy_mode", "off").strip().lower() == "on",
            "recent_dirs": [d for d in main.get("recent_dirs", "").split("|") if d.strip()], "known_files": known}


def _unquote(name: str) -> str:
    out, i = [], 0
    while i < len(name):
        if name[i] == "%" and i + 2 < len(name) + 0 and all(c in "0123456789abcdefABCDEF" for c in name[i + 1:i + 3]):
            out.append(chr(int(name[i + 1:i + 3], 16)))
            i += 3
        else:
            out.append(name[i])
            i += 1
    return "".join(out)


def ini_to_json_text(raw: bytes) -> bytes:
    """An INI file (bytes) as the text of a settings file (bytes), for a session of the old kind."""
    return (json.dumps(to_data(decode(raw)), indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def is_segment_list(path: str) -> bool:
    """Is the file a segment list (MediaMaker.json of the versions up to 1.1, or segments.json)?"""
    try:
        with open(path, "rb") as f:
            return json.loads(decode(f.read())).get("format") == "mediamaker-segments"
    except (OSError, ValueError, AttributeError):
        return False


def adopt_old_files(folder: str, settings_name: str, segments_name: str, old_ini: str, old_list: str, old_csv: str = "") -> list[str]:
    """Takes over the files of the versions up to 1.1 in `folder`; returns what was done (for the log). Only when there is no new file yet:
      1. a segment list that has the name of the settings file (old MediaMaker.json on a file system that does not tell upper from lower case) or the old name
         is renamed to segments.json,
      2. MediaMaker.ini becomes mediamaker.json (and is deleted),
      3. the list of the VB6 version (MediaMaker.csv) becomes segments.json if there is no list."""
    import project
    from settings import Settings
    done: list[str] = []
    settings_file = os.path.join(folder, settings_name)
    segments_file = os.path.join(folder, segments_name)
    if not os.path.exists(segments_file):
        for candidate in (settings_file, os.path.join(folder, old_list)):
            if os.path.exists(candidate) and is_segment_list(candidate):
                os.replace(candidate, segments_file)
                done.append(f"{os.path.basename(candidate)} -> {segments_name}")
                break
    ini = os.path.join(folder, old_ini)
    if not os.path.exists(settings_file) and os.path.exists(ini):
        try:
            with open(ini, "rb") as f:
                data = to_data(decode(f.read()))
        except OSError:
            data = None
        if data is not None:
            settings = Settings(settings_file)
            settings.data = data
            settings.save()
            os.remove(ini)
            done.append(f"{old_ini} -> {settings_name}")
    csv = os.path.join(folder, old_csv) if old_csv else ""
    if csv and os.path.exists(csv) and not os.path.exists(segments_file):
        project.save_segments(segments_file, project.load_segments(csv))
        done.append(f"{old_csv} -> {segments_name}")
    return done
