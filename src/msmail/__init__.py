"""msmail package."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("msmail")
except PackageNotFoundError:
    __version__ = "unknown"
