"""File-reference discovery in task text (B1 private helper).

Extraction is deliberately generous: privacy checks every candidate, and a candidate that names
nothing on disk is harmless there. `is_file_like` is the stricter test the tier-0 rule uses.
"""

import re

_WRAPPERS = "\"'`()[]{}<>,;!"
_FILE_NAME = re.compile(r"[\w*?\-][\w.*?\-]*\.[A-Za-z][\w]{0,9}")
_ENV_PATH = re.compile(r"\$\{?[A-Za-z_]")
_HOME_PATH = re.compile(r"~[\w.\-]*(?:/|\Z)")


def _clean(raw: str) -> str:
    token = raw.strip(_WRAPPERS)
    if token.strip("."):
        token = token.rstrip(".:?")
    return token.replace("\\", "/")


def is_env_or_home(token: str) -> bool:
    """True for `$VAR/...`, `${VAR}/...`, `~` and `~user/...` references."""
    return bool(_ENV_PATH.match(token)) or bool(_HOME_PATH.match(token))


def _looks_like_path(token: str) -> bool:
    if "/" in token or token.startswith("."):
        return True
    if token.startswith("$"):
        return bool(_ENV_PATH.match(token)) and "/" in token
    if token.startswith("~"):
        return bool(_HOME_PATH.match(token))
    return bool(_FILE_NAME.fullmatch(token))


def extract_references(text: str) -> list[str]:
    """Return path-like tokens from `text` in first-seen order, without URLs or emails."""
    found: dict[str, None] = {}
    for raw in text.split():
        token = _clean(raw)
        if not token or token.startswith("@") or "://" in token:
            continue
        if "@" in token and "/" not in token:
            continue
        if _looks_like_path(token):
            found.setdefault(token)
    return list(found)


def is_file_like(token: str) -> bool:
    """True if `token` is clearly a file reference: a path prefix or a name with an extension."""
    if token.startswith(("/", "./", "../", "~")) or is_env_or_home(token):
        return True
    last = token.rstrip("/").rsplit("/", 1)[-1]
    return bool(_FILE_NAME.fullmatch(last))
