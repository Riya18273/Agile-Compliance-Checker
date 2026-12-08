"""Load settings from a local .env file into the process environment. No extra package.
- A variable that is already set in the real environment wins over the file.
- Values are never printed or logged: only the NAMES that were loaded are returned.
- The file holds secrets (tokens, webhook addresses): it must stay out of git (see .gitignore) and is never read by anything but this loader."""
from __future__ import annotations

import os
import re
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def parse_env(text: str) -> dict[str, str]:
    """KEY=VALUE lines. Blank lines and lines starting with # are skipped; `export ` is allowed; matching quotes are removed;
    an unquoted value ends at a space followed by #."""
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        name, value = line.split("=", 1)
        name, value = name.strip(), value.strip()
        if not _NAME.match(name):
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
        out[name] = value
    return out


def load_env(path: Path | None = None, environ=None) -> list[str]:
    """Set variables from the file that are not set yet. Returns the names it set, never the values. A missing file is fine."""
    environ = os.environ if environ is None else environ
    path = Path(path) if path else ENV_FILE
    if not path.exists():
        return []
    loaded = []
    for name, value in parse_env(path.read_text(encoding="utf-8-sig")).items():
        if value and not environ.get(name):
            environ[name] = value
            loaded.append(name)
    return loaded


def gitignore_covers_env(root: Path | None = None) -> bool:
    """True when the repository's .gitignore lists .env, so the secrets file cannot be committed by accident."""
    gi = (Path(root) if root else ENV_FILE.parent) / ".gitignore"
    if not gi.exists():
        return False
    return any(l.strip() in (".env", ".env.*", "/.env", "*.env") for l in gi.read_text(encoding="utf-8").splitlines())


def shadowed(path: Path | None = None, environ=None) -> list[str]:
    """Names that are in the .env file but whose value in the running environment is different, so the shell value is the one in use.
    Names only, never values. A common cause: an old `$env:NAME = ...` in the same PowerShell window."""
    environ = os.environ if environ is None else environ
    path = Path(path) if path else ENV_FILE
    if not path.exists():
        return []
    return [n for n, v in parse_env(path.read_text(encoding="utf-8-sig")).items() if v and environ.get(n) and environ[n] != v]


def duplicates(path: Path | None = None) -> list[str]:
    """Names defined on more than one line of the .env file. Only the last line counts, which hides a correct earlier value."""
    path = Path(path) if path else ENV_FILE
    if not path.exists():
        return []
    seen: dict[str, int] = {}
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        name = line.split("=", 1)[0].strip()
        if _NAME.match(name):
            seen[name] = seen.get(name, 0) + 1
    return [n for n, c in seen.items() if c > 1]


def placeholders(template: Path | None = None, environ=None) -> list[str]:
    """Names whose value is still the example value from .env.example (for instance https://your-site.atlassian.net), so the real value was never filled in.
    Names only, never values."""
    environ = os.environ if environ is None else environ
    template = Path(template) if template else ENV_FILE.parent / ".env.example"
    if not template.exists():
        return []
    example = {n: v for n, v in parse_env(template.read_text(encoding="utf-8-sig")).items() if v}
    def same(a: str, b: str) -> bool:
        return a.strip().rstrip("/") == b.strip().rstrip("/") or "your-site" in a
    return [n for n, v in example.items() if environ.get(n) and same(environ[n], v)]


def malformed_urls(environ=None) -> list[str]:
    """Names of address settings (*_URL) that do not look like https://host[/path]: a missing slash, a space, a stray quote. Names only."""
    environ = os.environ if environ is None else environ
    ok = re.compile(r"^https://[A-Za-z0-9][A-Za-z0-9.-]*(:[0-9]+)?(/[^\s\"']*)?$")
    return [n for n, v in environ.items() if n.endswith("_URL") and v and n.startswith(("JIRA", "CONFLUENCE", "TEAMS", "RELEASE")) and not ok.match(v.strip())]


def diagnose_missing(name: str, path: Path | None = None) -> str:
    """Why a variable that should come from .env is not set: no such line, an empty value, a commented-out line, or a similar name. Never shows a value."""
    path = Path(path) if path else ENV_FILE
    if not path.exists():
        return f"there is no .env file at {path}"
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    parsed = parse_env(chr(10).join(lines))
    stray = [l for l in lines if l.strip() and not l.strip().startswith("#") and (("=" not in l) or not _NAME.match(l.split("=", 1)[0].replace("export ", "", 1).strip()) or len(l.split("=", 1)[0].strip()) > 40)]
    extra = f"; {len(stray)} other line(s) are not in NAME=VALUE form (was a value pasted on its own line, below the name?)" if stray else ""
    if name in parsed:
        return ("the line is there but its value is empty" + extra) if not parsed[name] else "it is set in the file (a value in this PowerShell window may differ)"
    for raw in lines:
        t = raw.strip()
        if t.startswith("#") and t.lstrip("# ").startswith(name):
            return "the line is commented out with a # at the start"
    key_part = name.split("_")[-1]
    similar = [n for n in parsed if n != name and (key_part in n or name.split("_")[1] in n if len(name.split("_")) > 1 else False)]
    hint = f"; similar names in the file: {', '.join(sorted(similar))}" if similar else ""
    return f"no line starts with {name}={hint}{extra}"
