from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

_RELEASE = "1.9.0"
try:
    __version__ = version("twinforge")
except PackageNotFoundError:
    __version__ = _RELEASE
else:
    # Editable installs may retain stale metadata after a source update.
    if __version__ != _RELEASE and (Path(__file__).parents[2] / "pyproject.toml").is_file():
        __version__ = _RELEASE
