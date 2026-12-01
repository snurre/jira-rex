"""Markdown text as spans: the inline styles of a README or a text attachment."""

import re

from . import adf

INLINE = re.compile(r"`([^`]+)`|\*\*(.+?)\*\*|__(.+?)__|(?<!\w)[*_](?!\s)(.+?)(?<!\s)[*_](?!\w)|!?\[([^\]]*)\]\(([^)\s]+)[^)]*\)")


def inline_spans(text: str, style: str = "") -> list["adf.Span"]:
    """Markdown inline text as spans: `code`, **bold**, *italic*, [links](address); ticket keys and web addresses in the
    rest become links, as in ticket text."""
    spans, at = [], 0
    for match in INLINE.finditer(text):
        spans += adf.linked_spans(text[at : match.start()], style) if match.start() > at else []
        code, bold, bold2, italic, label, url = match.groups()
        if code is not None:
            spans.append((code, " ".join(filter(None, [style, "code"]))))
        elif bold is not None or bold2 is not None:
            spans += adf.linked_spans(bold or bold2, " ".join(filter(None, [style, "bold"])))
        elif italic is not None:
            spans += adf.linked_spans(italic, " ".join(filter(None, [style, "italic"])))
        else:
            spans.append(adf.url_span(label or url, url, style) if url.startswith(("http://", "https://")) else (label or url, style))
        at = match.end()
    return spans + (adf.linked_spans(text[at:], style) if at < len(text) else [])
