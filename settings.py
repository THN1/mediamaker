"""Settings: reads and writes the settings file of MediaMaker (mediamaker.json; up to version 1.1 it was MediaMaker.ini, see legacy_ini.py).

One JSON file holds everything that is kept between two runs of the program, except the segment list (segments.json) and the chapters:

  "options"      the options (Config => Options) as strings: crop, floor, blackness, ...
  "profile"      the target profile in use (scale, fps, bv, ar, ba, ...)
  "profiles"     the named profiles (the example profiles are put in when the file is made)
  "last"         the last opened file
  "copy_mode"    copy mode as it was when the program ended
  "recent_dirs"  folders of target files used recently, newest first
  "known_files"  files whose frames have been counted: "name-size": [frames, dropped, key_pts], the oldest first

The file can be edited by hand (the program is not running then); a damaged file is renamed to mediamaker.json.bad and the program starts with empty settings.
The explanations of the options and profile parameters (tool tips) are in the program (DEFAULT_TOOLTIPS), not in the file.
"""
from __future__ import annotations

import json
import os
import shutil
from typing import Optional

from cutlist import parse_kv

FORMAT = "mediamaker-settings"


def format_kv(values: dict) -> str:
    """{'crop': '72', 'floor': '2'} -> 'crop="72" floor="2"' (the form of the lines in a batch file)"""
    return " ".join(f'{k}="{v}"' for k, v in values.items())


class Settings:
    def __init__(self, path: str):
        self.path = path
        self.load_error = ""                       # not empty: the file was damaged (renamed to .bad), the text says what was wrong
        self.data = self.empty_data()
        self.load()

    @staticmethod
    def empty_data() -> dict:
        return {"format": FORMAT, "version": 1, "options": {}, "profile": {}, "profiles": {}, "last": "", "copy_mode": False, "recent_dirs": [], "known_files": {}}

    # ------------------------------------------------------------------ File
    def load(self) -> None:
        self.data = self.empty_data()
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "rb") as f:
                raw = f.read()
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("cp1252", errors="replace")
            loaded = json.loads(text)
            if not isinstance(loaded, dict) or loaded.get("format") != FORMAT:
                raise ValueError("this is not a MediaMaker settings file")
            for key, default in self.data.items():
                value = loaded.get(key, default)
                if type(value) is not type(default) and key != "version":
                    raise ValueError(f'"{key}" has the wrong type')
                self.data[key] = value
        except (OSError, ValueError) as e:
            self.load_error = f"{e}"
            self.data = self.empty_data()
            try:
                os.replace(self.path, self.path + ".bad")
            except OSError:
                pass

    def save(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)       # (the folder of a MEDIAMAKER_SETTINGS that does not exist yet)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(self.data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, self.path)                                  # either completely new or unchanged

    # ------------------------------------------------------------------ Settings of MediaMaker
    @property
    def options(self) -> dict:
        return {str(k): str(v) for k, v in self.data["options"].items()}

    def set_option(self, key: str, value) -> None:
        self.data["options"][key] = str(value)

    def set_options(self, options: dict) -> None:
        self.data["options"] = {str(k): str(v) for k, v in options.items()}

    @property
    def profile(self) -> dict:
        return {str(k): str(v) for k, v in self.data["profile"].items()}

    def set_profile(self, profile: dict) -> None:
        self.data["profile"] = {str(k): str(v) for k, v in profile.items()}

    def update_profile(self, updates: dict) -> None:
        """Changes individual values of the current profile (VB6: uky "profile", key, value)."""
        profile = self.profile
        profile.update(updates)
        self.set_profile(profile)

    def save_profile(self, name: str, profile: dict) -> None:
        """Stores the profile under a name among the named profiles (overwrites one with the same name)."""
        self.data["profiles"][name] = {str(k): str(v) for k, v in profile.items()}

    def delete_profile(self, name: str) -> bool:
        return self.data["profiles"].pop(name, None) is not None

    def seed_default_profiles(self) -> None:
        """A new settings file starts with the example profiles (profiles.DEFAULT_PROFILES); no profile is active yet (see ask_first_profile)."""
        from profiles import DEFAULT_PROFILES
        for name, value in DEFAULT_PROFILES.items():
            self.save_profile(name, parse_kv(value))

    @property
    def profiles(self) -> dict:
        return {name: {str(k): str(v) for k, v in profile.items()} for name, profile in self.data["profiles"].items()}

    @property
    def last(self) -> str:
        return self.data["last"] or ""

    @last.setter
    def last(self, path: str) -> None:
        self.data["last"] = path
        self.save()

    RECENT_LIMIT = 10                    # number of folders that are remembered

    @property
    def copy_mode(self) -> bool:
        """Copy mode as it was when the program ended. It is not an option (not in the options dialog): it is the state of the menu entry Config => Copy mode,
        which is put back at the next start."""
        return bool(self.data["copy_mode"])

    def set_copy_mode(self, on: bool) -> bool:
        """Remembers the state. The file is only written if that changes something. True if the file was written."""
        if bool(on) == self.copy_mode:
            return False
        self.data["copy_mode"] = bool(on)
        self.save()
        return True

    @property
    def recent_dirs(self) -> list:
        """Folders of target files used recently, newest first."""
        return [str(d) for d in self.data["recent_dirs"] if str(d).strip()]

    def add_recent_dir(self, directory: str) -> None:
        """Puts a folder at the top of the list of recently used folders (without duplicates, at most RECENT_LIMIT)."""
        directory = os.path.normpath(directory.strip()) if directory and directory.strip() else ""
        if not directory or directory == ".":
            return
        folders = [directory] + [d for d in self.recent_dirs if d != directory]
        self.data["recent_dirs"] = folders[:self.RECENT_LIMIT]

    # ------------------------------------------------------------------ Files whose frames have been counted ("known_files")
    @staticmethod
    def known_key(path: str, size: int) -> str:
        """Name of the entry: file name without folder, minus the size in bytes."""
        return f"{os.path.basename(path.replace(chr(92), '/'))}-{size}"

    def known_file(self, path: str) -> Optional[tuple]:
        """(frames, dropped, key_pts) of a counted file with the same name and size, or None (also if the file cannot be read or the entry is damaged)."""
        try:
            value = self.data["known_files"].get(self.known_key(path, os.path.getsize(path)))
            if value is None:
                return None
            frames, dropped, key_pts = value
            return int(frames), int(dropped), float(key_pts)
        except (OSError, ValueError, TypeError):
            return None

    def remember_file(self, path: str, frames: int, dropped: int, key_pts: float, limit: int) -> bool:
        """Writes the result of a counting (it is the newest entry; entries beyond `limit` are dropped, the oldest first). limit 0: nothing is written."""
        if limit <= 0:
            return False
        try:
            key = self.known_key(path, os.path.getsize(path))
        except OSError:
            return False
        known = self.data["known_files"]
        known.pop(key, None)
        known[key] = [int(frames), int(dropped), float(key_pts)]
        while len(known) > limit:
            del known[next(iter(known))]
        self.save()
        return True

    def known_count(self) -> int:
        return len(self.data["known_files"])

    def clear_known_files(self) -> None:
        """Forgets all counted files (they are counted again when they are opened with the Open dialog)."""
        self.data["known_files"].clear()
        self.save()

    def tooltip(self, key: str) -> str:
        return DEFAULT_TOOLTIPS.get(key, "")

    def tool(self, name: str) -> Optional[str]:
        """Path of a helper program (vlc): the option of that name (group Tools), otherwise the PATH."""
        value = (self.options.get(name) or "").strip()
        if value:
            return os.path.expanduser(value)
        return shutil.which(name)


def default_options() -> dict:
    """Defaults in case the settings file contains no options yet (as in VB6). The step widths of the search are given in seconds
        (40 s = 1000 frames and 240 s = 6000 frames at 25 FPS, the values from VB6)."""
    return {"crop": "0", "floor": "2", "blackness": "12", "allowance": "1000", "dedup": "400", "audio": "1",
            "pause": "160", "detect": "0", "aflags": "", "multitrack": "dvd",
            "step_end": "40", "step_next": "240", "tolerance": "3", "cut_window": "5",
            "logo_edge": "18", "logo_conf": "0.2", "logo_extra": "1.0", "cut_diff": "30", "path_map": "",
            "batch": "", "player": "memory", "dialog_style": "tabs", "vlc_args": "", "hide_messages": "", "overlay_opacity": "35", "file_dialog": "qt", "sessions_dir": "", "vlc": "", "terminal": "", "cutpoint_filters": "on", "restore_backup": "on", "copy_mode_notice": "on", "update_check": "on", "paused_preview": "vlc", "search_pictures": "on", "known_files": "200", "cutpoint_length": "6"}


# explanations of the options and profile parameters (the tool tips of the dialogs)
DEFAULT_TOOLTIPS = {
    # profile parameters
    'description': 'Description of settings in this profile',
    'scale': 'Target video screen size in format width:height',
    'sws_flags': 'Use this ffmpeg scaling algorithm; see https://ffmpeg.org/ffmpeg-scaler.html#Scaler-Options',
    'fps': 'Target frame rate (frames per second); format must be exactly ##.###',
    'bv': 'Target video bitrate (quality); don\'t forget the "k" suffix!',
    'acodec_in': 'Name of audio codec to be used when extracting the audio track from the source file(s); pcm also matches pcm_dvd (the LPCM sound of a DVD)',
    'acodec_out': 'Name of audio codec to be used in the target output file',
    'ar': 'Target audio resampling rate (usually 44100 or 48000)',
    'ba': 'Target audio bitrate (quality); don\'t forget the "k" suffix!',
    # options from VB6
    'crop': 'Remove this many pixels at top and bottom of source video frame; usually in the range of 60 to 74',
    'floor': 'Seek next earlier keyframe in this many seconds; should be 1 (or maybe 2)',
    'blackness': 'RGB-related value below which non-black pixels will be considered black (RGB=0) during auto-cropping',
    'allowance': 'During auto-cropping, max. number of non-black pixels allowed in one scanline to be still considered black',
    'dedup': 'Max. number of frames examined during duplicate scene removal search (menu Tools => Dedup scene)',
    'audio': 'Use nth detected audio stream (language) as the main track; should be 1 unless (optionally) for a multilanguage DVD',
    'pause': 'Min. length (in seconds) of pause caused by commercials in between movie segments (for TV recordings)',
    'detect': 'Detect audio streams after moving n milliseconds into the source file; useful for streamed recordings (.ts)',
    'aflags': 'Flags for ffmpeg when extracting audio (like +igndts+genpts); useful when audio is broken',
    'multitrack': 'Multitrack selection dialog (choose and configure the audio and subtitle tracks of the new file; Defaults = only the main audio track, no subtitles). It opens '
                  'after the name of the file has been chosen, and only if the source has more than one audio track or any subtitle track. on = always; off = never (a DVD is '
                  'saved with its first audio track); dvd = only if the segments are the video files of a DVD (DVD mode)',
    # options added in the Python version
    "cutpoint_length": "Analyze cut point: length of the clip in seconds (2 to 120); it is made of the last half of the selected segment and the first half of the next one: 6 = 3 seconds each; applies at once",
    "known_files": "Frame counting: how many files whose frames have been counted are remembered in \"known_files\" of the settings file (name of the file without the folder and its size in bytes = frames, frames before the first keyframe that cannot be shown, time of the first keyframe), so that the long counting of a big file on a network drive is not repeated; the oldest entries are dropped; 0 = remember nothing; applies at once. The button \"Clear cache (n)\" beside the field forgets all n of them at once (independent of OK or Cancel).",
    "search_pictures": "Seeking: on = while a search (end of commercial, next commercial) runs, the preview shows the picture of every frame that the search reads, like a film "
                       "that runs by (these pictures are read anyway, the search is not slower; player = memory only); off = the preview stays as it is until the search is over; "
                       "applies at once",
    "paused_preview": "Preview while the film is stopped (player = memory only): vlc = VLC jumps to the slider position (it can get stuck after about ten jumps); ffmpeg = the pictures are "
                      "read by ffmpeg (frame exact, with the same frame numbers as the thumbnails; a little slower, a picture follows the slider with a short delay); Play then jumps VLC to "
                      "the shown position; applies at once",
    "copy_mode_notice": "Copy mode: on = the warning that copy mode has been switched on again (at the start of the program, when a session is restored and when a job is imported "
                        "from the batch file) is shown, with the check box \"Show this warning next time\"; off = it is not shown any more (the check box switches this off); applies at once",
    "update_check": "Update check: on = at the start of a release version or candidate the website is asked (one request to github.com) whether a newer AppImage exists; Help > Update... is then switched on; off = no request is made; applies at the next start",
    "restore_backup": "Restore session: on = the check box \"Save the current state as a session first\" is ticked when the window opens; the program remembers "
                      "your last choice here (the other two check boxes are ticked every time); applies at once",
    "cutpoint_filters": "Analyze cut point: on = the clip is made with all the filters that Save As applies (cropping, scaling, DeLogo, RemoveLogo); "
                        "off = without cropping and logo filters (only scaled to the profile), with a note in the picture; applies at once",
    "terminal": "Tools: command that opens a terminal window for Run now? of the batch script (the script is appended), e.g. konsole --separate -e; empty: konsole, gnome-terminal, "
                "xfce4-terminal, mate-terminal, lxterminal, kitty, alacritty or xterm is used, whichever is installed; applies at once",
    "vlc": "Tools: path of the VLC program that plays the clip of Tools => Analyze cut point; empty: searched in the PATH, then the standard player of the desktop; applies at once",
    "pad": "on = source videos are padded with (minimal) black border(s) to fit the target scale; off = they are stretched to the target scale",
    "step_end": "Seeking the end of a commercial: initial step width in seconds (refined by factor 10 down to single frames)",
    "step_next": "Seeking the next commercial: initial step width in seconds (refined by factor 10 down to single frames); "
                 "limited to the value of 'pause' so that no commercial break can be skipped",
    "tolerance": "Seeking with the black border: tolerance in scanlines when comparing the detected border with the crop value",
    "cut_window": "Seeking with the black border: after the border has been found, look this many frames back for a hard cut and move "
                  "the result onto it (0 = off). The border changes a little later than the picture.",
    "path_map": "Batch file: replaces the beginning of the source paths in the ffmpeg call, \"source=target;source=target\". "
                "A * in a source stands for any characters except /, e.g. /run/user/*/kio-fuse-*/smb/root@nas/Harddisk=/mnt/nas/Harddisk",
    "overlay_opacity": "Station logo: how strongly the red areas show, in percent: the rectangle of the DeLogo filter over the preview "
                       "and the band in the RemoveLogo dialog (0 = only the edge, 100 = solid red); applies at once",
    "file_dialog": "File dialog of Save as MP4/AVI: qt = Qt's own dialog (a double click on an existing file saves it; the folders used "
                   "recently are among its places), native = the dialog of your desktop (in some KDE setups a double click on an existing "
                   "file did nothing there); applies at once",
    "sessions_dir": "Sessions (File => Backup session): folder with the saved sessions; a leading ~ is your home folder (empty: the folder "
                    "'sessions' next to the settings file); applies at once",
    "batch": "Batch: file the batch script is written to; a leading ~ is your home folder (empty: MediaMaker.sh in your home folder); applies at once",
    "player": "Preview: memory = VLC decodes into memory and Qt draws the pictures (runs natively under Wayland), "
              "embed = VLC draws into its own X11 window (XWayland); takes effect at the next start",
    "vlc_args": "Preview: additional arguments for libvlc, separated by spaces, e.g. --vout=xcb_x11; takes effect at the next start",
    "hide_messages": "Console: messages containing one of these texts are not shown, separated by | (the harmless messages of VDPAU, Wayland "
                     "and the KDE file dialog are always hidden); takes effect at the next start",
    "dialog_style": "Dialogs with several pages (options, Media info): tabs = tabs along the top, list = list of the pages on the left; "
                    "applies at once",
    "cut_diff": "Seeking with the black border (advanced): min. mean difference (0 to 255) between two frames to count as a hard cut",
    "logo_edge": "Logo detection (advanced): min. grey level difference of neighbouring pixels that counts as an edge",
    "logo_conf": "Logo detection (advanced): min. confidence (0 to 1) for the logo to count as present: the share of the reference edges that is found, minus logo_extra times the density of other edges",
    "logo_extra": "Logo detection (advanced): weight (0 to 5) of the edges in the logo rectangle that are NOT in the reference logo; 1.0 = a picture with many edges (fine stripes, textures) does not count as the logo any more; 0 = only the share of the reference edges that is found, as before (then a picture with many edges can reach a confidence of 0.7 without the logo)",
}
