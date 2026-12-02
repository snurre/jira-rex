"""An attachment of a ticket: how it can be shown, where it lives on the Jira site, and fetching it."""

from typing import Any

from . import cache, humanize

IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp", "image/tiff"}


TEXT_ENDINGS = (".md", ".markdown", ".txt", ".text", ".log")


MAX_BYTES = {"image": 10_000_000, "text": 2_000_000}  # larger files are not downloaded: they open in the browser
AUTO_BYTES = 2_000_000  # the most that the board downloads by itself, for the pictures of a ticket; a click or a hover loads more


def kind_of(attachment: dict[str, Any]) -> str | None:
    """How the board shows an attachment: "image", "text", or None when only the browser can."""
    mime = (attachment.get("mimeType") or "").split(";")[0].strip().lower()
    name = (attachment.get("filename") or "").lower()
    if mime in IMAGE_TYPES:
        return "image"
    if mime.startswith("text/") or name.endswith(TEXT_ENDINGS):
        return "text"
    return None


def content_url(attachment: dict[str, Any]) -> str:
    """The attachment's address on the Jira site, which works with the browser's login."""
    return f"{str(attachment.get('self', '')).split('/rest/')[0]}/rest/api/3/attachment/content/{attachment.get('id', '')}"


def find(issue: dict[str, Any], attachment_id: str | int) -> dict[str, Any] | None:
    """The attachment `attachment_id` of a ticket from `acli jira workitem view`, or None."""
    return next((a for a in (issue.get("fields") or {}).get("attachment") or [] if str(a.get("id")) == str(attachment_id)), None)


def download(email: str, attachment: dict[str, Any]) -> tuple[str, bytes]:
    """The kind of an attachment ("image" or "text") and its bytes, downloaded once and kept in the cache. Raises
    RuntimeError, with the text to show, when it cannot be shown here or is too large."""
    kind = kind_of(attachment)
    if not kind:
        raise RuntimeError("the board cannot show this kind of file; press o to open it in the browser")
    if (attachment.get("size") or 0) > MAX_BYTES[kind]:
        raise RuntimeError(f"this file is {humanize.size_text(attachment['size'])}; press o to open it in the browser")
    return kind, cache.download_attachment(email, attachment)
