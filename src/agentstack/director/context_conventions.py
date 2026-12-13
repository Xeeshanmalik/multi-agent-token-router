"""Recognize only exact, already-inspected native convention links without trusting opaque paths."""

import hashlib
import os
import stat
from pathlib import Path

from agentstack.config import Privacy
from agentstack.contracts import RepositoryMap, RoutingContext
from agentstack.director.privacy import check_privacy
from agentstack.workspace.path_io import open_directory, read_regular


def safe_convention_links(root: Path, snapshot: RepositoryMap, policy: Privacy) -> set[str]:
    """Recognize CLAUDE/GEMINI -> AGENTS only after target bytes and raw privacy validation.

    The map still labels these symlinks uninspected; this only establishes that the raw
    context is inspectable for cloud admission. Every path stays in the normal privacy
    guard, and arbitrary/broken/outside links never gain this exception.
    """
    target = next((file for file in snapshot.files if file.path == "AGENTS.md"), None)
    if target is None or target.parser == "uninspected" or target.content_sha256 is None:
        return set()
    try:
        data = read_regular(root, "AGENTS.md", 1 << 20)
        if len(data) > 1 << 20 or hashlib.sha256(data).hexdigest() != target.content_sha256:
            return set()
        raw = data.decode("utf-8")
        if check_privacy(
            raw, RoutingContext(repo_root=root, paths=["AGENTS.md"]), policy
        ).local_only:
            return set()
        directory = open_directory(root)
        try:
            names: set[str] = set()
            for name in ("CLAUDE.md", "GEMINI.md"):
                try:
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if (
                        stat.S_ISLNK(info.st_mode)
                        and os.readlink(name, dir_fd=directory) == "AGENTS.md"
                    ):
                        names.add(name)
                except OSError:
                    continue
            return names
        finally:
            os.close(directory)
    except (OSError, ValueError, RuntimeError, UnicodeError):
        return set()
