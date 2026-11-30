"""Helper programs outside of MediaMaker (VLC, xdg-open, a terminal): started in the background, the main window stays usable."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from typing import Callable, Optional

from PySide6 import QtCore


def clean_environment(environ=None, bundle: Optional[str] = None) -> dict:
    """The environment for the programs we start. In the AppImage (PyInstaller) some variables point into the bundle (QT_PLUGIN_PATH, QML2_IMPORT_PATH, XDG_DATA_DIRS, ...):
    a program of the system that is started through xdg-open (the media player: a Qt program of another version) would load the Qt plugins of the bundle and stop
    with "Cannot mix incompatible Qt library". So every part of a path variable that lies inside the bundle is removed (the variable too, if nothing is left).
    Outside of the AppImage (no bundle) the environment is returned as it is."""
    environ = dict(os.environ if environ is None else environ)
    if bundle is None:
        found = [getattr(sys, "_MEIPASS", ""), environ.get("APPDIR", "")] if getattr(sys, "frozen", False) else []    # (APPDIR: where the AppImage is mounted)
    else:
        found = [bundle]
    for root in [x.rstrip("/") for x in found if x and x.rstrip("/")]:
        for name, value in list(environ.items()):
            if root not in value:
                continue
            old = [x for x in value.split(os.pathsep) if x]
            parts = [x for x in old if x.rstrip("/") != root and not x.startswith(root + "/")]
            if len(parts) == len(old):
                continue                                          # (the bundle is only part of a longer text, not of a path: leave it)
            if parts:
                environ[name] = os.pathsep.join(parts)
            else:
                del environ[name]
    return environ


def run_external(cmd: list) -> tuple:
    """Runs the program and waits for it to end. Returns (return code, error text); the error text is empty on success. A program that
    does not exist or cannot be started gives return code -1 and the reason."""
    try:
        res = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=clean_environment())
    except OSError as e:
        return -1, str(e)
    return res.returncode, res.stderr.decode(errors="replace")[-300:] if res.returncode else ""


class ExternalWorker(QtCore.QThread):
    """Runs a program in a thread; `completed(return code, error text)` arrives in the Qt thread when the program has ended."""

    completed = QtCore.Signal(int, str)

    def __init__(self, cmd: list, run_fn: Callable[[list], tuple] = run_external):
        super().__init__()
        self.cmd, self.run_fn = cmd, run_fn

    def run(self) -> None:
        self.completed.emit(*self.run_fn(self.cmd))


TERMINALS = (("konsole", ["-e"]), ("gnome-terminal", ["--"]), ("xfce4-terminal", ["-x"]), ("mate-terminal", ["-x"]), ("lxterminal", ["-e"]),
             ("kitty", []), ("alacritty", ["-e"]), ("xterm", ["-e"]))


def terminal_command(script: str, custom: str = "", which: Callable = shutil.which) -> Optional[list]:
    """The command that runs a shell script in a window of its own (a terminal program): the first one of TERMINALS that is installed, or the command of the option
    `terminal` (e.g. "konsole --separate -e"; the script is appended). The window stays open after the script has ended until Enter is pressed, so the result can be read.
    None if there is no terminal program."""
    wrapper = f"bash {shlex.quote(script)}; echo; read -r -p 'Finished. Press Enter to close this window. ' _"
    if custom.strip():
        return shlex.split(custom) + ["bash", "-c", wrapper]
    for name, args in TERMINALS:
        if which(name):
            return [name, *args, "bash", "-c", wrapper]
    return None
