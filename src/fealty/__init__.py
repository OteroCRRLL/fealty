"""Fealty: a personal, fair, randomised YouTube feed."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("fealty")
except PackageNotFoundError:  # running from a source tree without installation
    __version__ = "0.0.0+unknown"
