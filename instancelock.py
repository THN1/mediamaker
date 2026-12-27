"""Only one running MediaMaker per configuration folder (like app.PrevInstance in VB6): the segment list, the chapters, the options and the profile exist once
and must not be changed by two programs at the same time. The lock is a file next to the settings file; the system releases it when the program ends, also after
a crash or kill -9 (no stale lock to clean up). The dev version and the public version (--try-release) have their own folders and may run side by side."""
from __future__ import annotations

import os
from typing import Optional

try:
    import fcntl
except ImportError:                                               # (Windows: msvcrt, see below)
    fcntl = None
    import msvcrt


class InstanceLock:
    def __init__(self, path: str):
        self.path = path
        self._file = None

    def acquire(self) -> bool:
        """True if this is the only instance now (the lock is held until the program ends or release()). False if another program holds it.
        If the lock file cannot be used at all (read-only folder, ...) the program is not blocked: True."""
        try:
            self._file = open(self.path, "a+")
        except OSError:
            return True
        try:
            if fcntl is not None:
                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            self._file.close()
            self._file = None
            return False
        try:
            self._file.seek(0)
            self._file.truncate()
            self._file.write(f"{os.getpid()}\n")
            self._file.flush()
        except OSError:
            pass
        return True

    def holder(self) -> Optional[int]:
        """Process id of the running instance (from the lock file), None if unknown."""
        try:
            with open(self.path) as f:
                return int(f.read().strip())
        except (OSError, ValueError):
            return None

    def release(self) -> None:
        if self._file is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
                self._file.close()
            except OSError:
                pass
            self._file = None
