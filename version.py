"""The version of the program and what depends on it.

A version that ends in "-dev" is a development version: it keeps its files (mediamaker.json, segments.json, the debug log) next to the program. A
version without "-dev" is a public one: its files are in the configuration folder of the user (~/.config/MediaMaker, or $XDG_CONFIG_HOME/MediaMaker),
because the folder of an installed program (a package, an AppImage) cannot be written to. (An AppImage of a development version has the same problem: its files are in
the configuration folder as well, see files_dir.) The environment variable MEDIAMAKER_SETTINGS overrides the
place of the settings file (mediamaker.json) in both; the other files lie next to it.
"""
from __future__ import annotations

import os
import sys

VERSION = "1.2"
HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_NAME = "mediamaker.json"                                   # settings, options, profiles (until 1.1: MediaMaker.ini)
SEGMENTS_NAME = "segments.json"                                     # the segment list (until 1.1: MediaMaker.json)
CHAPTERS_NAME = "MediaMaker.chapters"
BATCH_NAME = "MediaMaker.sh"
LOCK_NAME = "mediamaker.lock"
OLD_INI_NAME = "MediaMaker.ini"
OLD_LIST_NAME = "MediaMaker.json"
OLD_CSV_NAME = "MediaMaker.csv"                                     # the list of the VB6 version


def is_dev(version: str = None) -> bool:
    return (version or VERSION).endswith("-dev")


def config_dir() -> str:
    """The folder of the files of the user in a public version (made if it does not exist)."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    path = os.path.join(base, "MediaMaker")
    os.makedirs(path, exist_ok=True)
    return path


def files_dir(frozen: bool = None, writable=None) -> str:
    """The folder of the settings file and debug log: next to the program in a development version that runs from the source (and whose folder can be written to), otherwise
    the configuration folder (public version, AppImage and other packages of a development version: their folder is read-only)."""
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    writable = os.access(HERE, os.W_OK) if writable is None else writable
    return HERE if is_dev() and not frozen and writable else config_dir()


def settings_path() -> str:
    """MEDIAMAKER_SETTINGS, otherwise mediamaker.json next to the program (development version) or in the configuration folder (public version)."""
    return os.environ.get("MEDIAMAKER_SETTINGS") or os.path.join(files_dir(), SETTINGS_NAME)


def folder_of_files() -> str:
    """The folder of settings, segment list, chapters, lock, sessions and debug packages: where the settings file is."""
    return os.path.dirname(os.path.abspath(settings_path()))


def segments_path() -> str:
    return os.path.join(folder_of_files(), SEGMENTS_NAME)


def debug_log_path() -> str:
    """mediamaker_debug.log (with MEDIAMAKER_DEBUG=1): next to the program or in the configuration folder, like the settings file."""
    return os.path.join(files_dir(), "mediamaker_debug.log")
