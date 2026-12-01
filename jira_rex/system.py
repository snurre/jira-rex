"""What differs between macOS, Linux and Windows: the browser, the clipboard, where the API token is stored, the board
lock, the editor and the cache folder. macOS is tested; Linux and Windows are not tested yet."""

import base64
import ctypes
import os
import re
import shutil
import subprocess
import sys
import webbrowser
from typing import IO, Any

PLATFORM = sys.platform  # "darwin", "linux" or "win32"


def is_mac() -> bool:
    return PLATFORM == "darwin"


def is_windows() -> bool:
    return PLATFORM == "win32"


def cache_base() -> str:
    """The folder that holds the cache folder: %LOCALAPPDATA% on Windows, else $XDG_CACHE_HOME or ~/.cache."""
    if os.environ.get("XDG_CACHE_HOME"):
        return os.environ["XDG_CACHE_HOME"]
    if is_windows():
        return os.environ.get("LOCALAPPDATA") or os.path.expanduser(os.path.join("~", "AppData", "Local"))
    return os.path.expanduser(os.path.join("~", ".cache"))


def config_base() -> str:
    """The folder that holds the config folder: %APPDATA% on Windows, else $XDG_CONFIG_HOME or ~/.config."""
    if os.environ.get("XDG_CONFIG_HOME"):
        return os.environ["XDG_CONFIG_HOME"]
    if is_windows():
        return os.environ.get("APPDATA") or os.path.expanduser(os.path.join("~", "AppData", "Roaming"))
    return os.path.expanduser(os.path.join("~", ".config"))


def tool_folders() -> list[str]:
    """Folders to look for tools in besides PATH: Homebrew's, which a terminal started from an app may not have."""
    if is_mac():
        return ["/opt/homebrew/bin", "/usr/local/bin"]
    if PLATFORM.startswith("linux"):
        return ["/home/linuxbrew/.linuxbrew/bin", "/usr/local/bin"]
    return []


def installed(tool: str) -> bool:
    """Whether `tool` is on PATH. The Rex plugin puts Homebrew's folders on PATH."""
    return shutil.which(tool) is not None


def default_editor() -> str:
    return "notepad" if is_windows() else "vi"


def open_page(url: str) -> bool:
    """Opens a web address in the browser. Returns whether it could."""
    try:
        return webbrowser.open(url)
    except webbrowser.Error:
        return False


def open_link(url: str) -> str:
    """Opens a web address in the browser and returns "", or returns why it did not open. Only http and https open: a
    ticket's text can hold any link, and the system's `open` would also start apps for file:// or custom schemes."""
    if not re.match(r"https?://", url or ""):
        return f"Not opened: only http and https links open ({url[:40]})"
    return "" if open_page(url) else "Could not open the browser"


def copy_text(text: str) -> None:
    """Puts `text` on the clipboard: pbcopy on macOS, Set-Clipboard on Windows, and on Linux wl-copy, xclip or xsel,
    else the terminal's clipboard code (OSC 52), which many terminals support. Raises OSError when nothing can."""
    if is_mac():
        commands = [["pbcopy"]]
    elif is_windows():
        commands = [["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value ([Console]::In.ReadToEnd())"]]
    else:
        commands = [["wl-copy"]] if os.environ.get("WAYLAND_DISPLAY") else []
        commands += [["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
    for command in commands:
        if shutil.which(command[0]):
            subprocess.run(command, input=text, text=True, check=True)
            return
    if is_windows():
        raise OSError("no clipboard tool found")
    os.write(1, b"\x1b]52;c;" + base64.b64encode(text.encode()) + b"\x07")


def lock(handle: IO[Any]) -> None:
    """Locks the open file `handle` for this process, without waiting. Raises OSError when another process has it."""
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


# The API token: the macOS Keychain, the Secret Service on Linux (secret-tool), the Credential Manager on Windows.
SECRET_STORE = {"darwin": "the macOS Keychain", "win32": "the Windows Credential Manager"}.get(PLATFORM, "the Secret Service (secret-tool)")


def read_secret(service: str, account: str) -> str | None:
    """The secret stored for `service` and `account`, or None when there is none. Raises OSError when the store cannot
    be read."""
    if is_mac():
        r = subprocess.run(
            ["security", "find-generic-password", "-s", service, "-a", account, "-w"], capture_output=True, text=True, check=False
        )
        return r.stdout.strip() if r.returncode == 0 else None
    if is_windows():
        return _windows_read(f"{service}:{account}")
    if not shutil.which("secret-tool"):
        raise OSError("secret-tool is not installed (it is in the libsecret-tools or libsecret package)")
    r = subprocess.run(["secret-tool", "lookup", "service", service, "account", account], capture_output=True, text=True, check=False)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def store_secret(service: str, account: str, secret: str) -> str:
    """Stores `secret` for `service` and `account`, replacing one stored before. Returns an error message, or "". The
    secret goes to the store on stdin or through the API, never on a command line, which other processes can read."""
    if is_mac():
        quoted = f'add-generic-password -U -s {service} -a "{account}" -w "{secret}"\n'  # callers check both for quotes
        r = subprocess.run(["security", "-i"], input=quoted, text=True, capture_output=True, check=False)
        return (r.stderr.strip() or "security failed") if r.returncode else ""
    if is_windows():
        return _windows_write(f"{service}:{account}", account, secret)
    if not shutil.which("secret-tool"):
        return "secret-tool is not installed (it is in the libsecret-tools or libsecret package)"
    label = f"{service} API token for {account}"
    r = subprocess.run(
        ["secret-tool", "store", "--label", label, "service", service, "account", account],
        input=secret,
        text=True,
        capture_output=True,
        check=False,
    )
    return (r.stderr.strip() or "secret-tool failed") if r.returncode else ""


def delete_secret(service: str, account: str) -> str:
    """Removes the secret stored for `service` and `account`. Returns an error message, or "". A secret that is not there
    is not an error."""
    if is_mac():
        r = subprocess.run(
            ["security", "delete-generic-password", "-s", service, "-a", account], capture_output=True, text=True, check=False
        )
        return "" if r.returncode in (0, 44) else (r.stderr.strip() or "security failed")  # 44: nothing stored
    if is_windows():
        return _windows_delete(f"{service}:{account}")
    if not shutil.which("secret-tool"):
        return "secret-tool is not installed (it is in the libsecret-tools or libsecret package)"
    r = subprocess.run(["secret-tool", "clear", "service", service, "account", account], capture_output=True, text=True, check=False)
    return (r.stderr.strip() or "secret-tool failed") if r.returncode else ""


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", ctypes.c_uint32),
        ("Type", ctypes.c_uint32),
        ("TargetName", ctypes.c_wchar_p),
        ("Comment", ctypes.c_wchar_p),
        ("LastWritten", ctypes.c_uint64),
        ("CredentialBlobSize", ctypes.c_uint32),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
        ("Persist", ctypes.c_uint32),
        ("AttributeCount", ctypes.c_uint32),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", ctypes.c_wchar_p),
        ("UserName", ctypes.c_wchar_p),
    ]


def _windows_read(target: str) -> str | None:
    """The secret of the generic credential `target` in the Windows Credential Manager, or None."""
    if sys.platform != "win32":
        raise OSError("the Credential Manager is only on Windows")
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    found = ctypes.POINTER(_Credential)()
    if not api.CredReadW(target, 1, 0, ctypes.byref(found)):  # 1: a generic credential
        return None
    try:
        return ctypes.string_at(found.contents.CredentialBlob, found.contents.CredentialBlobSize).decode()
    finally:
        api.CredFree(found)


def _windows_write(target: str, account: str, secret: str) -> str:
    """Stores `secret` as the generic credential `target`. Returns an error message, or ""."""
    if sys.platform != "win32":
        return "the Credential Manager is only on Windows"
    blob = secret.encode()
    credential = _Credential(Type=1, TargetName=target, UserName=account, Persist=2)  # 2: kept for this user, on this machine
    credential.CredentialBlobSize = len(blob)
    credential.CredentialBlob = ctypes.cast(ctypes.create_string_buffer(blob, len(blob)), ctypes.POINTER(ctypes.c_char))
    if not ctypes.WinDLL("advapi32", use_last_error=True).CredWriteW(ctypes.byref(credential), 0):
        return f"the Credential Manager refused the token (error {ctypes.get_last_error()})"
    return ""


def _windows_delete(target: str) -> str:
    """Removes the generic credential `target`. Returns an error message, or ""."""
    if sys.platform != "win32":
        return "the Credential Manager is only on Windows"
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    if not api.CredDeleteW(target, 1, 0) and ctypes.get_last_error() != 1168:  # 1168: no such credential
        return f"the Credential Manager refused to remove the token (error {ctypes.get_last_error()})"
    return ""


# Pages that say how to install a tool, for a system without Homebrew.
INSTALL_PAGES = {
    "acli": "https://developer.atlassian.com/cloud/acli/guides/introduction/",
    "gh": "https://cli.github.com",
    "uv": "https://docs.astral.sh/uv/getting-started/installation/",
}
