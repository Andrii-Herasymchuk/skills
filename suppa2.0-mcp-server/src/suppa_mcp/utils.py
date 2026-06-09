"""Shared utilities: filters, date parsing, HTML helpers."""

import json
import re
from datetime import datetime, timedelta, timezone


def make_filter(field: str, value, comparator: str = "=") -> dict:
    return {"field": field, "value": value, "comparator": comparator}


def parse_deadline(s: str) -> str:
    """Parse human-friendly deadline strings into ISO datetime."""
    now = datetime.now(timezone.utc)
    s = s.strip().lower()
    if s == "today":
        return now.replace(hour=23, minute=59, second=59).isoformat()
    if s == "tomorrow":
        return (now + timedelta(days=1)).replace(hour=23, minute=59, second=59).isoformat()
    m = re.match(r"^\+(\d+)([dhm])$", s)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        delta = {"d": timedelta(days=n), "h": timedelta(hours=n), "m": timedelta(minutes=n)}[unit]
        return (now + delta).isoformat()
    # Assume ISO already
    return s


# Runs of one or more consecutive \uXXXX / \UXXXXXXXX escape literals.
_UNICODE_ESCAPE_RUN = re.compile(r"(?:\\u[0-9a-fA-F]{4}|\\U[0-9a-fA-F]{8})+")


def _decode_escape_run(match: "re.Match[str]") -> str:
    """Decode one run of \\uXXXX/\\UXXXXXXXX literals, recombining surrogate pairs."""
    codes = [int(a or b, 16) for a, b in
             re.findall(r"\\u([0-9a-fA-F]{4})|\\U([0-9a-fA-F]{8})", match.group(0))]
    out: list[str] = []
    i = 0
    while i < len(codes):
        c = codes[i]
        if 0xD800 <= c <= 0xDBFF:  # high surrogate — expect a low surrogate next
            if i + 1 < len(codes) and 0xDC00 <= codes[i + 1] <= 0xDFFF:
                out.append(chr(0x10000 + ((c - 0xD800) << 10) + (codes[i + 1] - 0xDC00)))
                i += 2
                continue
            return match.group(0)  # lone high surrogate — leave the run untouched
        if 0xDC00 <= c <= 0xDFFF:  # lone low surrogate — not decodable
            return match.group(0)
        if c > 0x10FFFF:  # \UXXXXXXXX can encode a value outside the Unicode range
            return match.group(0)
        out.append(chr(c))
        i += 1
    return "".join(out)


def unescape_unicode(text: str) -> str:
    """Heal literal ``\\uXXXX`` escape runs back into real characters.

    Some MCP clients serialize content with ``ensure_ascii=True`` and pass the
    *escaped* string straight through as a value, so non-ASCII text (Cyrillic,
    en/em-dashes «guillemets», emoji) arrives as the literal six-character run
    ``\\u041e`` instead of ``О``. We decode only the ``\\uXXXX``/``\\UXXXXXXXX``
    runs (recombining UTF-16 surrogate pairs); every other byte — real text,
    lone backslashes, ``\\n``, HTML — is left intact. Callers must skip this for
    code/source content, where ``\\u…`` can be a genuine literal.

    Limitation: this is a write-time heuristic and cannot distinguish a
    double-escaped value from prose that *literally* contains ``\\u041e`` (rare in
    this domain). Such text is decoded; pass ``heal=False`` (or use a code block)
    to preserve literal escape sequences.
    """
    if not text or ("\\u" not in text and "\\U" not in text):
        return text
    return _UNICODE_ESCAPE_RUN.sub(_decode_escape_run, text)


def wrap_html(text: str, heal: bool = True) -> str:
    """Wrap plain text in <p> if not already HTML (healing \\uXXXX escapes first)."""
    if heal:
        text = unescape_unicode(text)
    if text.strip().startswith("<"):
        return text
    return f"<p>{text}</p>"


def strip_html(html: str) -> str:
    """Remove HTML tags for plain-text output."""
    return re.sub(r"<[^>]+>", "", html or "")


def json_response(data) -> str:
    """Convert data to a compact JSON string for MCP tool response."""
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


def confirm_required(action: str, target: dict, proposed_changes=None) -> str:
    """Approval-gate response returned by a mutating tool called without ``confirm=True``.

    The operation is NOT performed. The agent must surface this to the user, get
    explicit approval, then re-call the same tool with ``confirm=true``. This is the
    human-in-the-loop guard for destructive (delete) and modifying (update) actions.
    """
    body = {
        "status": "confirmation_required",
        "action": action,
        "target": target,
        "message": (
            f"⚠️ APPROVAL REQUIRED before this {action} — it was NOT performed. "
            "Do not proceed on your own: show the target to the user (read the record "
            "first if it may be important), get explicit approval, then re-call this tool "
            "with confirm=true."
        ),
    }
    if proposed_changes is not None:
        body["proposed_changes"] = proposed_changes
    return json_response(body)
