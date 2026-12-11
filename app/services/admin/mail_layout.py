"""The HTML frame of every BCM Tools email: one look for all of them.

Email clients ignore most modern CSS, so this is a table layout with inline styles. Callers
write plain body HTML (`<p>`, `<ul>`, `<b>Label:</b> value`); `render` styles it, so a new
email looks like the others without any markup of its own:

- paragraphs made only of `<b>Label:</b> value` lines (joined by `<br>`) become one facts table;
- bare `<p>`, `<ul>`, `<ol>`, `<li>` and `<a>` get the body typography and the link colour.

The CIMB Niaga logo (frontend/public/cimb-niaga-logo.png, resized) travels inside the message
as an inline image (`cid:bcm-logo`, attached by `admin/mail.py`), so it shows without the
reader loading remote images and also in development, where no public URL exists.
"""

from __future__ import annotations

from html import escape
from pathlib import Path

LOGO_CID = "bcm-logo"
LOGO_PATH = Path(__file__).with_name("assets") / "cimb-niaga-logo.png"

# Brand colours, from the logo: #790008 (dark red) and #ED3024 (bright red).
DARK = "#790008"
BRIGHT = "#ed3024"
BUTTON = "#b0170f"
INK = "#111827"
TEXT = "#374151"
MUTED = "#6b7280"
LINE = "#e5e7eb"
PAGE = "#f3f4f6"
FONT = "'Segoe UI',Helvetica,Arial,sans-serif"

PARAGRAPH = f"margin:0 0 14px;font-size:15px;line-height:1.6;color:{TEXT}"
LIST = f"margin:0 0 14px;padding-left:22px;font-size:15px;line-height:1.6;color:{TEXT}"
ITEM = "margin:0 0 4px"
LINK = f"color:{BUTTON};text-decoration:underline"


def _split_br(inner: str) -> list[str]:
    """Split on `<br>`, `<br/>`, or `<br />` in linear time without backtracking."""
    parts: list[str] = []
    pos = 0
    while True:
        idx = inner.find("<br", pos)
        if idx == -1:
            parts.append(inner[pos:])
            break
        gt = inner.find(">", idx + 3)
        if gt == -1:
            parts.append(inner[pos:])
            break
        middle = inner[idx + 3 : gt]
        if middle in ("", "/") or (middle.strip() in ("", "/") and len(middle) <= 8):
            parts.append(inner[pos:idx])
            pos = gt + 1
        else:
            parts.append(inner[pos : idx + 3])
            pos = idx + 3
    return parts


def _parse_label_line(line: str) -> tuple[str, str] | None:
    stripped = line.lstrip()
    if not stripped.startswith("<b>"):
        return None
    close = stripped.find("</b>", 3)
    if close == -1:
        return None
    raw_label = stripped[3:close]
    if "<" in raw_label:
        return None
    if raw_label.endswith(":"):
        raw_label = raw_label[:-1]
    label = raw_label.strip()
    if not label:
        return None
    rest = stripped[close + 4 :]
    if rest.startswith(":"):
        rest = rest[1:]
    value = rest.strip()
    if not value:
        return None  # a bare "<b>Heading:</b>" is a heading, not a fact
    return label, value


def _style_links(html: str) -> str:
    out: list[str] = []
    pos = 0
    while True:
        idx = html.find("<a ", pos)
        if idx == -1:
            out.append(html[pos:])
            break
        gt = html.find(">", idx + 3)
        if gt == -1:
            out.append(html[pos:])
            break
        out.append(html[pos : idx + 3])
        if "style=" not in html[idx + 3 : gt]:
            out.append(f'style="{LINK}" ')
        pos = idx + 3
    return "".join(out)


def _facts_table(rows: list[tuple[str, str]]) -> str:
    cells = "".join(
        "<tr>"
        f'<td style="padding:8px 14px;width:38%;vertical-align:top;font-size:13px;'
        f'color:{MUTED};border-top:1px solid {LINE if index else "#f9fafb"}">{label}</td>'
        f'<td style="padding:8px 14px;vertical-align:top;font-size:14px;font-weight:600;'
        f'color:{INK};border-top:1px solid {LINE if index else "#f9fafb"}">{value or "—"}</td>'
        "</tr>"
        for index, (label, value) in enumerate(rows)
    )
    return (
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        f'style="margin:0 0 18px;background:#f9fafb;border:1px solid {LINE};'
        f'border-radius:6px;border-collapse:separate">{cells}</table>'
    )


def _paragraph_facts(inner: str) -> list[tuple[str, str]] | None:
    """The (label, value) lines of a paragraph that is only `<b>Label:</b> value` lines."""
    rows = []
    for line in _split_br(inner):
        parsed = _parse_label_line(line)
        if parsed is None:
            return None  # a bare "<b>Heading:</b>" is a heading, not a fact
        rows.append(parsed)
    return rows


def _style_body(body_html: str) -> str:
    """Turn fact paragraphs into one table per run, then give the rest the body typography."""
    parts: list[str] = []
    pending: list[tuple[str, str]] = []
    position = 0

    def flush() -> None:
        nonlocal pending
        if pending:
            parts.append(_facts_table(pending))
            pending = []

    while True:
        start = body_html.find("<p>", position)
        if start == -1:
            break
        end = body_html.find("</p>", start + 3)
        if end == -1:
            break
        between = body_html[position:start]
        inner = body_html[start + 3 : end]
        whole_end = end + 4
        facts = _paragraph_facts(inner)
        if facts is not None and not between.strip():
            pending.extend(facts)
        else:
            flush()
            parts.append(between)
            if facts is not None:
                pending.extend(facts)
            else:
                parts.append(body_html[start:whole_end])
        position = whole_end
    flush()
    parts.append(body_html[position:])
    styled = "".join(parts)
    styled = styled.replace("<p>", f'<p style="{PARAGRAPH}">')
    styled = styled.replace("<ul>", f'<ul style="{LIST}">').replace("<ol>", f'<ol style="{LIST}">')
    styled = styled.replace("<li>", f'<li style="{ITEM}">')
    return _style_links(styled)


def _button(url: str, label: str) -> str:
    safe_url = escape(url)
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
        'style="margin:8px 0 6px"><tr>'
        f'<td align="center" bgcolor="{BUTTON}" style="border-radius:6px">'
        f'<a href="{safe_url}" style="display:inline-block;padding:12px 24px;'
        f"font-family:{FONT};font-size:15px;font-weight:600;color:#ffffff;"
        f'text-decoration:none;border-radius:6px">{escape(label)}</a></td></tr></table>'
        f'<p style="margin:10px 0 0;font-size:12px;line-height:1.5;color:{MUTED}">'
        f"If the button does not work, copy this link into your browser:<br>"
        f'<a href="{safe_url}" style="color:{MUTED};word-break:break-all">{safe_url}</a></p>'
    )


_ACTION_STYLES = {
    "approve": ("#15803d", "#ffffff", "#15803d"),
    "reject": ("#ffffff", "#b0170f", "#b0170f"),
    "primary": (BUTTON, "#ffffff", BUTTON),
    "neutral": ("#ffffff", INK, "#d1d5db"),
}


def _actions_block(
    actions: list[tuple[str, str, str]], fallback_url: str | None, fallback_label: str
) -> str:
    cells = []
    for index, (url, label, kind) in enumerate(actions):
        bg, fg, border = _ACTION_STYLES.get(kind, _ACTION_STYLES["primary"])
        safe_url = escape(url)
        pad = "padding-right:10px;" if index < len(actions) - 1 else ""
        cells.append(
            f'<td style="{pad}padding-bottom:8px">'
            f'<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
            f'<td align="center" bgcolor="{bg}" '
            f'style="border-radius:6px;border:1px solid {border}">'
            f'<a href="{safe_url}" style="display:inline-block;padding:11px 20px;'
            f"font-family:{FONT};font-size:14px;font-weight:600;color:{fg};"
            f'text-decoration:none;border-radius:6px">{escape(label)}</a>'
            "</td></tr></table></td>"
        )
    portal_html = ""
    if fallback_url:
        safe_portal = escape(fallback_url)
        portal_html = (
            f'<p style="margin:8px 0 0;font-size:13px;line-height:1.5;color:{MUTED}">'
            f'<a href="{safe_portal}" style="{LINK}">{escape(fallback_label)}</a></p>'
        )
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
        f'style="margin:10px 0 4px"><tr>{"".join(cells)}</tr></table>{portal_html}'
    )


def render(
    title: str,
    body_html: str,
    action_url: str | None = None,
    action_label: str = "Open BCM Tools",
    *,
    actions: list[tuple[str, str, str]] | None = None,
) -> str:
    """The full HTML document. `body_html` is trusted markup (callers escape their data)."""
    if actions:
        button = _actions_block(actions, action_url, action_label)
    else:
        button = _button(action_url, action_label) if action_url else ""
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="light"><meta name="supported-color-schemes" '
        f'content="light"><title>{escape(title)}</title></head>'
        f'<body style="margin:0;padding:0;background:{PAGE};">'
        # Shown by mail apps as the preview line, hidden in the message itself.
        '<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:transparent">'
        f"{escape(title)}</div>"
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        f'style="background:{PAGE}"><tr><td align="center" style="padding:28px 12px">'
        f'<table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" '
        f'style="width:100%;max-width:600px;background:#ffffff;border:1px solid {LINE};'
        f'border-radius:8px;border-collapse:separate;font-family:{FONT}">'
        # Header: the logo and the product name, closed by a bar in the logo's two reds.
        '<tr><td style="padding:20px 28px">'
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
        f'<td style="vertical-align:middle"><img src="cid:{LOGO_CID}" width="44" height="44" '
        'alt="CIMB Niaga" style="display:block;border:0;width:44px;height:44px"></td>'
        f'<td style="vertical-align:middle;padding-left:12px;font-family:{FONT}">'
        f'<div style="font-size:17px;font-weight:700;color:{INK};line-height:1.2">BCM Tools</div>'
        f'<div style="font-size:12px;color:{MUTED};line-height:1.4">'
        "Business Continuity Management · CIMB Niaga</div></td></tr></table></td></tr>"
        '<tr><td style="padding:0;font-size:0;line-height:0">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'
        f'<tr><td width="82%" height="4" bgcolor="{DARK}" style="height:4px;font-size:0;'
        f'line-height:0">&nbsp;</td><td width="18%" height="4" bgcolor="{BRIGHT}" '
        'style="height:4px;font-size:0;line-height:0">&nbsp;</td></tr></table></td></tr>'
        # Content.
        f'<tr><td style="padding:28px 28px 12px;font-family:{FONT};color:{TEXT}">'
        f'<h1 style="margin:0 0 18px;font-size:21px;line-height:1.3;font-weight:700;'
        f'color:{INK}">{escape(title)}</h1>'
        f"{_style_body(body_html)}{button}</td></tr>"
        # Footer.
        f'<tr><td style="padding:18px 28px 22px;border-top:1px solid {LINE};'
        f'font-family:{FONT};font-size:12px;line-height:1.6;color:{MUTED}">'
        "This message was sent automatically by BCM Tools. Internal use only; please do not "
        "forward it outside CIMB Niaga.</td></tr>"
        "</table></td></tr></table></body></html>"
    )
