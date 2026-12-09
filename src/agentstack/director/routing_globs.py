"""Gitignore-style glob matching for `privacy.local_only` (B1 private helper).

`**/` spans zero or more directories, `**` at the end matches everything below, `*` and `?`
stay within one path segment, and a pattern without a slash matches at any depth. Matching is
case-insensitive (macOS volumes usually are), and a path matches when it or any ancestor does,
so a pattern naming a directory covers its contents.
"""

import re
from collections.abc import Iterable
from functools import lru_cache


@lru_cache(maxsize=256)
def glob_regex(pattern: str) -> re.Pattern[str]:
    """Compile `pattern` into an anchored, case-insensitive regular expression."""
    pat = pattern.strip().replace("\\", "/").removeprefix("./").lstrip("/")
    if "/" not in pat.rstrip("/"):
        pat = "**/" + pat
    if pat.endswith("/"):
        pat += "**"
    parts: list[str] = []
    i = 0
    while i < len(pat):
        if pat.startswith("**/", i):
            parts.append("(?:.*/)?")
            i += 3
        elif pat.startswith("**", i):
            parts.append(".*")
            i += 2
        elif pat[i] == "*":
            parts.append("[^/]*")
            i += 1
        elif pat[i] == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(pat[i]))
            i += 1
    return re.compile("".join(parts) + r"\Z", re.IGNORECASE | re.DOTALL)


def matching_glob(rel_path: str, patterns: Iterable[str]) -> str | None:
    """Return the first pattern matching repo-relative `rel_path` or an ancestor, else None."""
    segments = [s for s in rel_path.replace("\\", "/").split("/") if s not in ("", ".")]
    candidates = ["/".join(segments[:n]) for n in range(len(segments), 0, -1)]
    for pattern in patterns:
        regex = glob_regex(pattern)
        if any(regex.match(candidate) for candidate in candidates):
            return pattern
    return None
