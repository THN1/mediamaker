"""Is there a newer AppImage on the website? (Help > Update...)

The releases of the project are asked at GitHub (the list of releases, one request). A release counts if it has an AppImage among its files. A release version
(1.0, 1.1) only looks for releases; a release candidate (1.1-rc2) also looks for candidates. The order is 1.0 < 1.1-rc1 < 1.1-rc2 < 1.1 < 1.2-rc1.
Nothing here uses Qt: the request is a parameter (`fetch`), so that tests need no network. Every failure (no network, no answer, odd data) gives None: the menu
entry then simply stays switched off.
"""
from __future__ import annotations

import json
import re
import urllib.request
from typing import Callable, Optional

WEBSITE = "https://github.com/THN1/mediamaker"
API_URL = "https://api.github.com/repos/THN1/mediamaker/releases?per_page=30"
TIMEOUT = 8


def version_key(text: str) -> Optional[tuple]:
    """A version as something comparable: '1.1-rc2' -> ((1, 1), 0, 2), '1.1' -> ((1, 1), 1, 0), 'v1.0' -> ((1, 0), 1, 0). None if it is no version.
    A development version ('1.1-dev') counts as a candidate before all (rc0): it is never offered anything by 'release' rules (see is_candidate)."""
    m = re.match(r"^\s*v?(\d+(?:\.\d+)*)(?:-(rc|dev)(\d*))?\s*$", text or "", re.IGNORECASE)
    if not m:
        return None
    numbers = tuple(int(x) for x in m.group(1).split("."))
    while len(numbers) > 2 and numbers[-1] == 0:                  # 1.1.0 = 1.1
        numbers = numbers[:-1]
    if m.group(2) is None:
        return (numbers, 1, 0)
    return (numbers, 0, int(m.group(3) or 0) if m.group(2).lower() == "rc" else 0)


def is_candidate(version: str) -> bool:
    key = version_key(version)
    return bool(key) and key[1] == 0


def default_fetch(url: str = API_URL) -> list:
    """The list of releases from GitHub (a list of dicts), [] on any problem."""
    try:
        request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "MediaMaker-update-check"})
        with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
            data = json.loads(answer.read().decode("utf-8", "replace"))
        return data if isinstance(data, list) else []
    except Exception:                                             # (no network, a proxy, JSON that is not JSON: all the same here)
        return []


def newer_release(current: str, fetch: Callable[[], list] = default_fetch) -> Optional[dict]:
    """The newest release that has an AppImage and is newer than `current`: {"version", "url" (page of the release), "name"}; None if there is none (or on any problem).
    A development version is never offered anything (it is built from the source)."""
    own = version_key(current)
    if own is None or str(current).lower().endswith("-dev"):
        return None
    allow_candidates = own[1] == 0
    best, best_key = None, own
    try:
        releases = fetch() or []
        for release in releases:
            if not isinstance(release, dict) or release.get("draft"):
                continue
            tag = str(release.get("tag_name") or release.get("name") or "")
            key = version_key(tag)
            if key is None:
                continue
            if (release.get("prerelease") or key[1] == 0) and not allow_candidates:
                continue
            assets = [str(a.get("name", "")) for a in release.get("assets") or [] if isinstance(a, dict)]
            if not any(name.lower().endswith(".appimage") for name in assets):
                continue
            if key > best_key:
                url = str(release.get("html_url") or "")
                if not url.startswith("https://"):
                    url = f"{WEBSITE}/releases"
                best, best_key = {"version": tag.lstrip("vV"), "url": url, "name": str(release.get("name") or tag)}, key
    except Exception:
        return None
    return best
