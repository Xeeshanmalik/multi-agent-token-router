"""Errors raised by the repository map builder (B1)."""


class RepositoryMapError(RuntimeError):
    """The repository cannot be mapped safely: bad root, unborn HEAD, Git failure or deadline."""
