"""Writing config.toml so it always parses again.

The defect this module exists for (21 Dec, on Amr's own laptop): the installer
wrote ``models_dir = "D:\\Wakil\\engine\\models"`` into config.toml with a raw
backslash. ``tomllib`` read it as an escape and refused the whole file, so the
app died before it drew a window:

    Unescaped '\\' in a string (at line 5, column 19)

Patching that one line would have left the next writer free to do the same, so
every value that reaches config.toml goes through :func:`toml_string` here, and
every write is parsed before it is saved — a config that cannot be read back is
never left on disk.
"""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

_ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t",
            "\b": "\\b", "\f": "\\f"}


def toml_string(value: str) -> str:
    """A TOML basic string with every backslash, quote and control char escaped."""
    out = ['"']
    for char in str(value):
        if char in _ESCAPES:
            out.append(_ESCAPES[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append("\\u%04x" % ord(char))
        else:
            out.append(char)
    out.append('"')
    return "".join(out)


def render(value) -> str:
    """A TOML literal: numbers and booleans bare, everything else a string."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return toml_string(str(value))


def set_key(text: str, key: str, value, section: str = "agent") -> str:
    """Set one key line, adding the section if it is missing."""
    line = f"{key} = {render(value)}"
    pattern = re.compile(rf"(?m)^(\s*){re.escape(key)}\s*=\s*.*$")
    if pattern.search(text):
        return pattern.sub(lambda m: m.group(1) + line, text, count=1)
    header = re.compile(rf"(?m)^\[{re.escape(section)}\]\s*$")
    match = header.search(text)
    if match:
        at = match.end()
        return text[:at] + "\n" + line + text[at:]
    return text.rstrip("\n") + f"\n\n[{section}]\n{line}\n"


def parses(text: str) -> tuple[bool, str]:
    """True when tomllib accepts the text; otherwise the reason."""
    try:
        tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError) as exc:
        return False, str(exc)
    return True, ""


def write_verified(path: str | Path, text: str) -> Path:
    """Parse before writing. A config the app cannot read is never saved."""
    ok, reason = parses(text)
    if not ok:
        raise ValueError(f"config.toml مش صالح — مش هيتكتب: {reason}")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def rewrite(path: str | Path, changes: dict[str, str],
            section: str = "agent") -> dict:
    """Apply several key changes at once, verified, and report what changed."""
    path = Path(path)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    for key, value in changes.items():
        text = set_key(text, key, value, section=section)
    write_verified(path, text)
    return {"config": str(path), "changed": sorted(changes)}


_BARE = re.compile(r'(?m)^(\s*[A-Za-z0-9_.-]+\s*=\s*)"(.*)"\s*$')


def repair_text(text: str) -> tuple[str, int]:
    """Re-escape every quoted value that does not parse on its own.

    This is what rescues a config.toml written by an older build, where a
    Windows path went in with a raw backslash and tomllib read the \\U in
    C:\\Users as a broken
    unicode escape. Values that already parse are left exactly as they are, so
    a good path is never double-escaped.
    """
    changed = 0

    def fix(match: re.Match) -> str:
        nonlocal changed
        head, raw = match.group(1), match.group(2)
        candidate = '"' + raw + '"'
        try:
            tomllib.loads("x = " + candidate)
            return head + candidate
        except (tomllib.TOMLDecodeError, ValueError):
            changed += 1
            return head + toml_string(raw.replace('\\"', '"'))

    return _BARE.sub(fix, text), changed
