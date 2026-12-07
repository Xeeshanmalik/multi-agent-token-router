"""agentstack: a local-first, token-optimizing multi-agent director."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("agentstack")
except PackageNotFoundError:  # running from a source tree without an install
    __version__ = "0.0.0"

__all__ = ["__version__"]
