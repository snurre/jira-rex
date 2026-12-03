"""Files in the cache folder: saved boards, tickets, views, the board lock and pruning."""

import contextlib
import hashlib
import json
import os
import re
import shutil
import threading
import time
import traceback
from collections.abc import Callable
from typing import Any, TextIO

from . import adf, conf, jira, reads, system

_lock: list[TextIO] = []  # the open board.lock while this process holds it


def take_board_lock(identify: Callable[[], str] = lambda: "", rex_bin: str = "") -> tuple[bool, str]:
    """Makes this process the only board, with a lock on board.lock in the cache. Returns (True, "") when it got the lock,
    else (False, what `identify` said when the board that holds it took it, such as its Rex session, or ""). Two boards
    would overwrite each other's views. The lock file also tells the Rex plugin the board's process id and the path of the
    `rex` command, which the plugin's own environment does not have."""
    path = os.path.join(cache_dir(), "board.lock")
    try:
        private_dir()
        os.chmod(cache_dir(), 0o700)  # ticket text is private: no other user may read the cache
        handle = open(path, "a+")  # noqa: SIM115 (the open handle holds the lock)
    except OSError:
        return True, ""  # no cache folder to lock in: run anyway
    try:
        system.lock(handle)
    except OSError:
        handle.seek(0)
        try:
            session = json.loads(handle.read() or "{}").get("session", "")
        except ValueError:
            session = ""
        handle.close()
        return False, session
    session = identify()
    handle.seek(0)
    handle.truncate()
    handle.write(json.dumps({"pid": os.getpid(), "session": session, "rex": rex_bin}))
    handle.flush()
    _lock.append(handle)
    return True, ""


CACHE_DAYS = 30  # days a saved ticket, avatar, board file, view or board setting stays in the cache without use
SHORTER_LIFE = ((10_000_000, 1), (1_000_000, 7))  # (size in bytes, days): a file this big or bigger stays at most that long
MAX_CACHE_BYTES = 100_000_000  # the most that the saved tickets, avatars, board files, attachments and previews hold together
PRUNE_EVERY = 86400  # seconds between prunes, which `prune_daily` keeps even across restarts


def lifetime_days(size: int, days: int = CACHE_DAYS) -> int:
    """How many days a file of `size` bytes stays in the cache without use: `days`, or fewer for a big file."""
    return min([days, *(shorter for big, shorter in SHORTER_LIFE if size >= big)])


def prune_cache(
    now: float | None = None,
    days: int = CACHE_DAYS,
    tickets: int = 500,
    avatars: int = 500,
    attachments: int = 50,
    previews: int = 200,
    max_bytes: int = MAX_CACHE_BYTES,
) -> int:
    """Removes what the cache no longer needs: saved tickets, avatars, attachments, web previews and board files not used
    for `days` (fewer for a big file, see `lifetime_days`), the oldest tickets, avatars, attachments and previews beyond their
    counts, the oldest of them again while they hold more than `max_bytes` together, and the temporary files of writes
    that a crash cut short.
    Only inside cache_dir(). Returns how many files it removed. The JSON files prune their own entries when they are
    written (save_view, cached_board_settings), so this thread never writes a file that the board writes too."""
    now = time.time() if now is None else now
    removed = 0

    def files(folder: str, pattern: str) -> list[tuple[float, int, str]]:
        """The (last use, size, path) of the files of `folder` whose names match `pattern`, the oldest first."""
        found = []
        for name in os.listdir(folder) if os.path.isdir(folder) else []:
            if re.fullmatch(pattern, name):
                with contextlib.suppress(OSError):
                    info = os.stat(os.path.join(folder, name))
                    found.append((info.st_mtime, info.st_size, os.path.join(folder, name)))
        return sorted(found)

    # (files, how many to keep): the oldest beyond that go. A board file has no limit of its own.
    kinds = [
        (files(os.path.join(cache_dir(), "tickets"), r"[A-Z][A-Z0-9_]+-\d+\.json"), tickets),
        (files(os.path.join(cache_dir(), "avatars"), r"[0-9a-f]{16}\.png"), avatars),
        (files(cache_dir(), r"[0-9a-f]{12}\.json"), 10**9),
        (files(os.path.join(cache_dir(), "attachments"), r"\d+\.(bin|png)"), attachments),
        (files(os.path.join(cache_dir(), "previews"), r"[0-9a-f]{16}\.json"), previews),
    ]
    gone: list[str] = []
    kept: list[tuple[float, int, str]] = []
    for saved, most in kinds:
        stale = {path for at, size, path in saved if at < now - lifetime_days(size, days) * 86400}
        fresh = [entry for entry in saved if entry[2] not in stale]
        gone += [*stale, *(path for _, _, path in fresh[: max(len(fresh) - most, 0)])]
        kept += fresh[max(len(fresh) - most, 0) :]
    total = sum(size for _, size, _ in kept)
    for _, size, path in sorted(kept):  # over the size limit: the oldest of all go first
        if total <= max_bytes:
            break
        gone.append(path)
        total -= size
    for folder in [cache_dir(), *(os.path.join(cache_dir(), name) for name in ("tickets", "avatars", "attachments", "previews"))]:
        # A write in progress has a fresh temporary file, so only day-old ones are left over from a crash.
        gone += [path for at, _, path in files(folder, r".+\.(tmp|part|bmp)") if at < now - 86400]
    for path in dict.fromkeys(gone):
        try:
            os.remove(path)
            removed += 1
        except OSError:
            pass
    return removed


def prune_daily(now: float | None = None) -> int:
    """Runs `prune_cache` when the last prune is more than `PRUNE_EVERY` seconds old, which the `pruned` file in the cache
    tells, so a board that restarts often does not prune each time. Says nothing and does nothing when it cannot write that
    file. Returns how many files it removed."""
    now = time.time() if now is None else now
    stamp = os.path.join(cache_dir(), "pruned")
    try:
        if now - os.path.getmtime(stamp) < PRUNE_EVERY:
            return 0
    except OSError:
        pass
    try:
        private_dir()
        with open(stamp, "w"):
            pass
        os.utime(stamp, (now, now))
    except OSError:
        return 0
    return prune_cache(now)


def crash_log() -> str:
    """Writes the current exception to error.log in the cache folder, with the time, and returns its path. Keeps the
    last 50 KB, so the file cannot grow without end."""
    path = os.path.join(cache_dir(), "error.log")
    try:
        private_dir()
        old = ""
        if os.path.exists(path):
            with open(path) as f:
                old = f.read()
        with open(path, "w") as f:
            f.write((old + f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')}\n{traceback.format_exc()}")[-50_000:])
    except OSError:
        pass
    return path


def cache_dir() -> str:
    return os.path.join(system.cache_base(), "jira-rex")


def temp_path(path: str) -> str:
    """A temporary file name for writing `path` before `os.replace`. It differs for each process and thread, so two threads
    that save the same file at once never write into one temporary file. `prune_cache` removes old ones by their `.tmp` end."""
    return f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"


def private_dir(path: str | None = None) -> None:
    """Makes `path`, a folder in the cache (the cache folder itself by default), readable only by the user, because the
    cache holds ticket text. Raises OSError when it cannot."""
    os.makedirs(cache_dir(), mode=0o700, exist_ok=True)
    if path and path != cache_dir():
        os.makedirs(path, mode=0o700, exist_ok=True)


def cache_path(query: str | None = None) -> str:
    """One cache file per site and query, so projects and boards with different settings do not share state."""
    return os.path.join(
        cache_dir(),
        hashlib.sha1((conf.env("SITE") + (conf.jql() if query is None else query)).encode(), usedforsecurity=False).hexdigest()[:12]
        + ".json",
    )


def read_settings() -> dict[str, Any]:
    """The board's own saved choices, such as the agent used last (settings.json in the cache)."""
    try:
        with open(os.path.join(cache_dir(), "settings.json")) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_settings(**changes: object) -> None:
    path = os.path.join(cache_dir(), "settings.json")
    try:
        private_dir()
        temp = temp_path(path)
        with open(temp, "w") as f:
            json.dump({**read_settings(), **changes}, f)
        os.replace(temp, path)
    except OSError:
        pass


TRANSITIONS_HOURS = 24  # how long the moves that a workflow allows stay in the cache
TransitionGroup = tuple[str, str, str]  # (project key, issue type, status): the tickets that one workflow treats alike


def saved_transitions(now: float) -> dict[TransitionGroup, tuple[set[str], float]]:
    """The fresh entries of transitions.json as {group: ({status names}, when Jira said so)}."""
    try:
        with open(os.path.join(cache_dir(), "transitions.json")) as f:
            rows = json.load(f)
        return {
            (project, kind, status): (set(moves), at) for project, kind, status, moves, at in rows if at >= now - TRANSITIONS_HOURS * 3600
        }
    except (OSError, ValueError, TypeError):
        return {}


def read_transitions(now: float | None = None) -> dict[TransitionGroup, set[str]]:
    """The statuses that Jira allowed a ticket to move to, as {(project, issue type, status): {status names}}, from the
    last `TRANSITIONS_HOURS` hours. A workflow belongs to a project and an issue type, so every ticket of a type in one
    status allows the same moves."""
    return {group: moves for group, (moves, _) in saved_transitions(time.time() if now is None else now).items()}


def write_transitions(groups: dict[TransitionGroup, set[str]], now: float | None = None) -> None:
    """Saves the moves of `groups` as just heard from Jira, beside the saved ones that are still fresh. Older entries go, so
    the file stays as small as the workflows of the board."""
    now = time.time() if now is None else now
    entries = {**saved_transitions(now), **{group: (moves, now) for group, moves in groups.items()}}
    path = os.path.join(cache_dir(), "transitions.json")
    try:
        private_dir()
        temp = temp_path(path)
        with open(temp, "w") as f:
            json.dump([[*group, sorted(moves), at] for group, (moves, at) in entries.items()], f)
        os.replace(temp, path)
    except OSError:
        pass


def ticket_file(key: str) -> str | None:
    """Where the details view saves a ticket. None for a key that is not a ticket key, so no other path is ever used."""
    return os.path.join(cache_dir(), "tickets", f"{key}.json") if adf.TICKET_KEY.fullmatch(key) else None


def attachment_file(attachment: dict[str, Any], ending: str) -> str:
    """The cache file of a downloaded attachment, by its id, which is a number, so no other path can be written."""
    return os.path.join(cache_dir(), "attachments", f"{int(attachment['id'])}{ending}")


def download_attachment(email: str, attachment: dict[str, Any]) -> bytes:
    """The attachment's bytes, from the cache or from Jira. Needs the API token."""
    path = attachment_file(attachment, ".bin")
    if os.path.exists(path):
        os.utime(path)  # used now: pruning keeps it longer
        with open(path, "rb") as f:
            return f.read()
    data = jira.rest(email, "GET", f"/rest/api/3/attachment/content/{int(attachment['id'])}")
    private_dir(os.path.dirname(path))
    temp = temp_path(path)
    with open(temp, "wb") as f:
        f.write(data)
    os.replace(temp, path)
    return data


def read_ticket(key: str) -> tuple[dict[str, Any], float] | None:
    """A ticket the details view saved, as (issue, when it was fetched), or None."""
    path = ticket_file(key)
    try:
        with open(path or "") as f:
            data = json.load(f)
        return (data["issue"], data["fetched"]) if data.get("v") == conf.CACHE_VERSION else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def write_ticket(key: str, issue: dict[str, Any]) -> None:
    """Saves a ticket for the details view, so it shows at once the next time it opens."""
    path = ticket_file(key)
    if not path:
        return
    try:
        private_dir(os.path.dirname(path))
        temp = temp_path(path)
        with open(temp, "w") as f:
            json.dump({"v": conf.CACHE_VERSION, "fetched": time.time(), "issue": issue}, f)
        os.replace(temp, path)
    except OSError:
        pass


def cached_site() -> str:
    """The Jira site whose data the cache holds, or "" when that is not recorded."""
    try:
        with open(os.path.join(cache_dir(), "site")) as f:
            return f.read().strip()
    except OSError:
        return ""


def note_site(site: str) -> None:
    """Records the Jira site whose data the cache holds, so that a login to another site clears it."""
    private_dir(cache_dir())
    path = os.path.join(cache_dir(), "site")
    temp = temp_path(path)
    with open(temp, "w") as f:
        f.write(site)
    os.replace(temp, path)


def remember_site() -> None:
    """Records the site of the login when the cache has no record yet. Runs in the background, and does nothing when the
    site is not known."""
    with contextlib.suppress(RuntimeError, OSError):
        if not cached_site():
            note_site(jira.site())


def clear_cache() -> int:
    """Removes everything the board saved: cards, tickets, views, board list and settings, avatars and the last project.

    Returns the number of files removed. Only the board's own directory is touched, never the rest of the cache directory.
    """
    directory = cache_dir()
    if os.path.basename(directory) != "jira-rex":
        return 0
    keep = {"cleared", "board.lock"}  # the lock of a board that is open must stay, or a second board could start
    count = sum(1 for root, _, files in os.walk(directory) for name in files if not (root == directory and name in keep))
    try:
        names = os.listdir(directory)
    except OSError:
        names = []
    for name in names:
        path = os.path.join(directory, name)
        if name in keep:
            continue
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                os.remove(path)
    try:
        private_dir(directory)
        with open(os.path.join(directory, "cleared"), "w") as f:
            f.write(str(time.time_ns()))
    except OSError:
        pass
    return count


def clear_marker() -> int:
    """Changes whenever the cache is cleared, so a board that is open can tell and forget what it holds in memory."""
    try:
        return os.stat(os.path.join(cache_dir(), "cleared")).st_mtime_ns
    except OSError:
        return 0


BOARDS_TTL = 600  # seconds a saved board list counts as fresh
SETTINGS_TTL = 86400  # seconds the saved settings of a board count as fresh


def read_boards_cache() -> dict[str, Any]:
    """The saved board list and board settings, shared by every project. Empty when there is none."""
    try:
        with open(os.path.join(cache_dir(), "boards.json")) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("v") == conf.CACHE_VERSION else {}


def write_boards_cache(data: dict[str, Any]) -> None:
    path = os.path.join(cache_dir(), "boards.json")
    try:
        private_dir(os.path.dirname(path))
        temp = temp_path(path)
        with open(temp, "w") as f:
            json.dump({**data, "v": conf.CACHE_VERSION}, f)
        os.replace(temp, path)
    except OSError:
        pass


def read_views() -> dict[str, Any]:
    """The saved view of every board, by the name of its cache file. See `Board.view_state`."""
    try:
        with open(os.path.join(cache_dir(), "views.json")) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def preview_file(url: str) -> str:
    """Where the details view saves the web preview of `url`: one file per link, named by a hash of the link."""
    return os.path.join(cache_dir(), "previews", hashlib.sha1(url.encode(), usedforsecurity=False).hexdigest()[:16] + ".json")


def read_preview(url: str) -> dict[str, Any] | None:
    """The web preview of `url` that the details view saved (see webpreviews.load_preview), or None."""
    try:
        with open(preview_file(url)) as f:
            data = json.load(f)
        return data["preview"] if data.get("v") == conf.CACHE_VERSION and data.get("url") == url else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def write_preview(url: str, preview: dict[str, Any]) -> None:
    """Saves the web preview of `url`, so it shows at once the next time the mouse rests on the link."""
    path = preview_file(url)
    try:
        private_dir(os.path.dirname(path))
        temp = temp_path(path)
        with open(temp, "w") as f:
            json.dump({"v": conf.CACHE_VERSION, "url": url, "preview": preview}, f)
        os.replace(temp, path)
    except OSError:
        pass


PROJECTS_TTL = 86400  # seconds the saved project list counts as fresh


def load_project_keys(now: float | None = None) -> None:
    """Sets adf.PROJECT_KEYS from projects.json in the cache and, when that is a day old or missing, from the project
    list. Runs in the background. adf.PROJECT_KEYS is a lookup that only ever gets a new frozenset, so drawing can read it
    at any time."""
    path = os.path.join(cache_dir(), "projects.json")
    now = time.time() if now is None else now
    try:
        with open(path) as f:
            saved = json.load(f)
        adf.PROJECT_KEYS = frozenset(saved["keys"])
        if now - saved["fetched"] < PROJECTS_TTL:
            return
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        data = reads.load_projects()
    except (RuntimeError, ValueError):
        return
    keys = sorted({p["key"] for p in data if isinstance(p, dict) and isinstance(p.get("key"), str)})
    if not keys:
        return
    adf.PROJECT_KEYS = frozenset(keys)
    try:
        private_dir(os.path.dirname(path))
        temp = temp_path(path)
        with open(temp, "w") as f:
            json.dump({"keys": keys, "fetched": now}, f)
        os.replace(temp, path)
    except OSError:
        pass
