"""Shared utilities: filters, date parsing, HTML helpers."""

import json
import mimetypes
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote


def make_filter(field: str, value, comparator: str = "=") -> dict:
    return {"field": field, "value": value, "comparator": comparator}


def parse_deadline(s: str) -> str:
    """Parse human-friendly deadline strings into ISO datetime.

    Accepts: 'today', 'tomorrow', '+Nd'/'+Nh'/'+Nm' (relative), '+Nw' (weeks),
    or an ISO-8601 datetime. Anything else raises ValueError with guidance —
    passing free text through to the platform would store a garbage deadline.
    """
    now = datetime.now(timezone.utc)
    raw = s.strip()
    s = raw.lower()
    if s == "today":
        return now.replace(hour=23, minute=59, second=59, microsecond=0).isoformat()
    if s == "tomorrow":
        return (now + timedelta(days=1)).replace(hour=23, minute=59, second=59, microsecond=0).isoformat()
    m = re.match(r"^\+(\d+)([wdhm])$", s)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        delta = {"w": timedelta(weeks=n), "d": timedelta(days=n),
                 "h": timedelta(hours=n), "m": timedelta(minutes=n)}[unit]
        return (now + delta).replace(microsecond=0).isoformat()
    # Otherwise it must be a valid ISO-8601 datetime (naive = UTC on the platform).
    try:
        datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return raw
    except ValueError:
        raise ValueError(
            f"Unrecognized deadline '{raw}'. Use 'today', 'tomorrow', '+3d', '+2h', "
            "'+30m', '+1w', or an ISO datetime like '2026-06-15T17:00:00+03:00' "
            "(naive datetimes are treated as UTC)."
        ) from None


def parse_json_param(raw: str, param: str, expect: type | tuple = (dict, list)):
    """Parse a JSON string tool parameter, raising an instructive ValueError.

    MCP tools receive structured payloads as JSON *strings*; a malformed one
    must come back as a clear, actionable message — not a bare JSONDecodeError
    traceback the model can't act on.
    """
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as e:
        detail = f"{e.msg} at position {e.pos}" if isinstance(e, json.JSONDecodeError) else str(e)
        raise ValueError(
            f"Parameter '{param}' is not valid JSON ({detail}). "
            f"Pass a JSON-encoded string, e.g. '{{\"field\": \"value\"}}' — "
            "check for unescaped quotes or trailing commas."
        ) from None
    if not isinstance(value, expect):
        names = " or ".join(t.__name__ for t in (expect if isinstance(expect, tuple) else (expect,)))
        raise ValueError(
            f"Parameter '{param}' must be a JSON {names}, got {type(value).__name__}."
        )
    return value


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
    """Convert data to a compact JSON string for MCP tool response.

    Compact on purpose: tool output is consumed by a model, and indentation on
    a 20-row result wastes a meaningful share of the context window.
    """
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)


def _content_disposition_filename(filename: str) -> str:
    """Build a header-injection-safe ``filename=`` / ``filename*=`` clause.

    The only real injection vectors are CR/LF (which would let a crafted name
    inject extra multipart headers) and the double-quote/backslash that delimit
    and escape the quoted value — those are stripped/escaped. Non-ASCII bytes are
    NOT a security risk and are kept verbatim in ``filename=`` so the platform
    (which reads that part as UTF-8) round-trips Cyrillic/emoji names intact —
    replacing them with ``?`` would corrupt the stored name. A best-effort
    RFC 5987 ``filename*`` is appended for clients that honour it.
    """
    name = filename.replace("\r", "").replace("\n", "")
    quoted = name.replace("\\", "\\\\").replace('"', '\\"')
    disposition = f'filename="{quoted}"'
    if any(ord(c) > 127 for c in name):
        disposition += f"; filename*=UTF-8''{quote(name)}"
    return disposition


# Hard ceiling on an upload's size. The whole file is read into memory and the
# multipart body copies it once more, so an unbounded path is a memory-DoS vector
# when the file path comes from an agent. 100 MiB is generous for attachments.
MAX_UPLOAD_BYTES = 100 * 1024 * 1024


def build_file_upload(meta: dict, file_path: str) -> "tuple[bytes, str]":
    """Build a ``multipart/form-data`` body for ``/api/core/files/upload``.

    Returns ``(body_bytes, content_type)``. The ``meta`` JSON part and the binary
    ``files`` part are framed with a random boundary; the filename clause is
    sanitised by :func:`_content_disposition_filename`. Raises ``FileNotFoundError``
    if ``file_path`` is not a regular file, or ``ValueError`` if it exceeds
    :data:`MAX_UPLOAD_BYTES`.
    """
    if not os.path.isfile(file_path):
        raise FileNotFoundError(file_path)
    size = os.path.getsize(file_path)
    if size > MAX_UPLOAD_BYTES:
        raise ValueError(
            f"File is {size} bytes; the upload limit is {MAX_UPLOAD_BYTES} bytes "
            f"({MAX_UPLOAD_BYTES // (1024 * 1024)} MiB)."
        )
    filename = os.path.basename(file_path)
    with open(file_path, "rb") as f:
        file_data = f.read()
    ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"

    boundary = "----SuppaBoundary" + uuid.uuid4().hex
    disposition = _content_disposition_filename(filename)
    parts = [
        f"--{boundary}".encode(),
        # NOTE: the meta part is intentionally a plain form field with NO
        # Content-Type header. The platform reads it as a JSON *string* and
        # JSON.parses it; adding `Content-Type: application/json` makes the
        # server's multipart parser pre-deserialize it to an object, which the
        # handler then re-parses -> HTTP 500 `"[object Object]" is not valid JSON`.
        b'Content-Disposition: form-data; name="meta"',
        b"",
        json.dumps(meta, ensure_ascii=False).encode("utf-8"),
        f"--{boundary}".encode(),
        f'Content-Disposition: form-data; name="files"; {disposition}'.encode("utf-8"),
        f"Content-Type: {ctype}".encode(),
        b"",
        file_data,
        f"--{boundary}--".encode(),
        b"",
    ]
    return b"\r\n".join(parts), f"multipart/form-data; boundary={boundary}"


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
