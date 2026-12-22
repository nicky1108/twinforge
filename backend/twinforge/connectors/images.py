"""Bounded image inspection and private, short-lived files shared by IM and Agent transports."""

import asyncio
import hashlib
import os
import re
import secrets
import shutil
import stat
import struct
import sys
import time
import zlib
from contextlib import contextmanager, suppress
from io import BytesIO
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from twinforge.config import MediaConfig

EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp"}
PNG = b"\x89PNG\r\n\x1a\n"
HEIF = {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"heif"}
SIPS = Path("/usr/bin/sips")
_SCRATCH = re.compile(r"(?:batch|turn)-(\d+)-[0-9a-f]{16}")
_ACTIVE: set[Path] = set()


class PreparedImage(BaseModel):
    index: int
    attachment_id: str
    message_id: str
    origin: Literal["body", "quote", "forward"] = "body"
    mime_type: Literal["image/jpeg", "image/png", "image/gif", "image/webp"]
    original_mime_type: str | None = None
    size_bytes: int
    width: int
    height: int
    sha256: str
    local_path: Path = Field(exclude=True, repr=False)

    def read(self):
        data = read_private(self.local_path, self.local_path.parent, self.size_bytes)
        if len(data) != self.size_bytes or hashlib.sha256(data).hexdigest() != self.sha256:
            raise ImageError("INVALID_PATH")
        return data


class ImageBatchContext(BaseModel):
    expected_count: int = 0
    ready_count: int = 0
    failed_count: int = 0
    truncated_count: int = 0
    summary_indices: list[int] = Field(default_factory=list)
    failure_reasons: list[str] = Field(default_factory=list)
    items: list[dict] = Field(default_factory=list)


class ImageError(ValueError):
    """Only constant error codes may cross the media boundary."""

    def __init__(self, code="INVALID_MAGIC"):
        self.code = code
        super().__init__(code)


def _size(width, height, config):
    if not width or not height:
        raise ImageError()
    if max(width, height) > config.max_image_dimension or width * height > config.max_image_pixels:
        raise ImageError("PIXEL_BOMB")
    return width, height


def _jpeg(data, config):
    offset = 2
    size = None
    while offset + 4 <= len(data) and data[offset] == 0xFF:
        marker = data[offset + 1]
        if marker == 0xFF:
            offset += 1
            continue
        length = int.from_bytes(data[offset + 2 : offset + 4], "big")
        if length < 2 or offset + 2 + length > len(data):
            break
        if marker in (0xC0, 0xC1, 0xC2) and length >= 8:
            h, w = struct.unpack_from(">HH", data, offset + 5)
            size = _size(w, h, config)
        if marker == 0xDA:
            if size and data.endswith(b"\xff\xd9"):
                return size
            break
        offset += 2 + length
    raise ImageError()


def _png(data, config):
    if data[8:16] != b"\0\0\0\rIHDR":
        raise ImageError()
    size = _size(*struct.unpack_from(">II", data, 16), config)
    offset = 8
    has_data = False
    while offset + 12 <= len(data):
        length = int.from_bytes(data[offset : offset + 4], "big")
        end = offset + 8 + length
        if end + 4 > len(data):
            break
        chunk = data[offset + 4 : offset + 8]
        if zlib.crc32(memoryview(data)[offset + 4 : end]) != int.from_bytes(data[end : end + 4], "big"):
            break
        if chunk == b"IDAT" and length:
            has_data = True
        if chunk == b"IEND" and length == 0 and has_data and end + 4 == len(data):
            return size
        offset = end + 4
    raise ImageError()


def _gif(data, config):
    w, h = _size(*struct.unpack_from("<HH", data, 6), config)

    def table_len(flags):
        return 6 << (flags & 7) if flags & 128 else 0

    i = 13 + table_len(data[10])
    frame = False
    while i < len(data):
        if data[i] == 0x3B and frame:
            return w, h
        if data[i] == 0x2C:
            fw, fh = struct.unpack_from("<HH", data, i + 5)
            _size(fw, fh, config)
            i += 11 + table_len(data[i + 9])
            frame = True
        elif data[i] == 0x21:
            i += 2
        else:
            break
        while data[i]:
            i += data[i] + 1
        i += 1
    raise ImageError()


def _webp(data, config):
    if int.from_bytes(data[4:8], "little") + 8 != len(data):
        raise ImageError()
    size = None
    i = 12
    while i + 8 <= len(data):
        kind = data[i : i + 4]
        n = int.from_bytes(data[i + 4 : i + 8], "little")
        chunk = data[i + 8 : i + 8 + n]
        if len(chunk) != n:
            break
        if kind == b"VP8 " and chunk[3:6] == b"\x9d\x01\x2a":
            w, h = struct.unpack_from("<HH", chunk, 6)
            inner = _size(w & 16383, h & 16383, config)
            return size or inner
        if kind == b"VP8L" and n >= 5 and chunk[0] == 47:
            bits = int.from_bytes(chunk[1:5], "little")
            inner = _size((bits & 16383) + 1, ((bits >> 14) & 16383) + 1, config)
            return size or inner
        if kind in (b"VP8X", b"ANMF") and n >= 12 - 2 * (kind == b"VP8X"):
            j = 4 if kind == b"VP8X" else 6
            dims = _size(
                int.from_bytes(chunk[j : j + 3], "little") + 1,
                int.from_bytes(chunk[j + 3 : j + 6], "little") + 1,
                config,
            )
            size = size or dims
        i += 8 + n + (n & 1)
    if size and i == len(data):
        return size
    raise ImageError()


def _heic_size(data, start, config):
    # ispe is a FullBox with version 0 and zero flags. Ignore stray text in compressed data.
    largest = None
    for match in re.compile(b"ispe\0\0\0\0").finditer(data, start + 4):
        offset = match.start() - 4
        length = struct.unpack_from(">I", data, offset)[0]
        if not 20 <= length <= len(data) - offset:
            continue
        w, h = _size(*struct.unpack_from(">II", data, match.end()), config)
        if largest is None or w * h > largest[0] * largest[1]:
            largest = w, h
    if largest is None:
        raise ImageError("HEIC_UNSUPPORTED")
    return largest


def inspect_image(data: bytes, config: MediaConfig):
    """Read dimensions before invoking any optional decoder, irrespective of declared MIME."""
    if not data:
        raise ImageError("EMPTY_FILE")
    if len(data) > config.max_image_bytes:
        raise ImageError("TOO_LARGE")
    try:
        if data.startswith(PNG):
            return "image/png", *_png(data, config)
        if data.startswith(b"\xff\xd8\xff"):
            return "image/jpeg", *_jpeg(data, config)
        if data.startswith((b"GIF87a", b"GIF89a")):
            return "image/gif", *_gif(data, config)
        if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            return "image/webp", *_webp(data, config)
        if data.startswith(b"BM") and len(data) >= 54:
            w, h = struct.unpack_from("<ii", data, 18)
            if w > 0:
                return "image/bmp", *_size(w, abs(h), config)
        if data[4:8] == b"ftyp":
            end = min(int.from_bytes(data[:4], "big"), len(data), 256)
            if any(data[i : i + 4] in HEIF for i in range(8, end, 4) if i != 12):
                return "image/heic", *_heic_size(data, end, config)
    except (struct.error, IndexError):
        raise ImageError() from None
    raise ImageError()


def cleanup_stale_scratch(folder: Path, max_age_sec=0, *, turns_only=False):
    """Only delete our exact names. Never follow links into user-controlled directories."""
    root = folder / ".media-scratch"
    if root.is_symlink() or not root.is_dir():
        return
    cutoff = (time.time() - max_age_sec) * 1000
    for path in root.iterdir():
        match = _SCRATCH.fullmatch(path.name)
        if (
            match
            and (not turns_only or path.name.startswith("turn-"))
            and (not max_age_sec or int(match[1]) <= cutoff)
            and not path.is_symlink()
            and path.is_dir()
            and path not in _ACTIVE
        ):
            shutil.rmtree(path, ignore_errors=True)


def cleanup_workspace(folder: Path, cli_workdirs=()):
    cleanup_stale_scratch(folder)
    for workdir in cli_workdirs:
        # Link validation persisted a canonical directory. It may have disappeared
        # or been replaced with a symlink since the previous run.
        with suppress(OSError, RuntimeError, ValueError):
            path = Path(workdir)
            if path.is_absolute() and path.resolve(strict=True) == path:
                cleanup_stale_scratch(path, turns_only=True)
    runtime = folder / "runtime"
    if runtime.is_symlink() or not runtime.is_dir():
        return
    for agent in runtime.iterdir():
        if agent.is_dir() and not agent.is_symlink():
            for role in agent.iterdir():
                if role.is_dir() and not role.is_symlink():
                    cleanup_stale_scratch(role)


@contextmanager
def scratch_dir(folder, prefix, ttl=3600):
    root = Path(folder).resolve() / ".media-scratch"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise ImageError("INVALID_PATH")
    root.chmod(0o700)
    cleanup_stale_scratch(root.parent, ttl, turns_only=prefix == "turn")
    path = root / f"{prefix}-{time.time_ns() // 1_000_000}-{secrets.token_hex(8)}"
    path.mkdir(mode=0o700)
    _ACTIVE.add(path)
    try:
        yield path
    finally:
        _ACTIVE.discard(path)
        shutil.rmtree(path, ignore_errors=True)


def write_private(directory, data, suffix=".bin"):
    path = directory / (secrets.token_hex(8) + suffix)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
        out.write(data)
    return path


def read_private(path, directory, max_bytes):
    directory = directory.resolve()
    if not path.is_absolute():
        path = directory / path
    if not path.is_relative_to(directory) or path.resolve() != path:
        raise ImageError("INVALID_PATH")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ImageError("INVALID_PATH")
    if info.st_size > max_bytes:
        raise ImageError("TOO_LARGE")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
        data = f.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ImageError("TOO_LARGE")
    return data


def downloaded_images(directory, subfolder, max_bytes, *, saved=None, limits=None, exclude=()):
    """CLI ledgers and unrelated files must never become attachments."""
    root = Path(directory)
    directory = root.resolve()
    candidates = []
    if isinstance(saved, str) and saved:
        path = Path(saved)
        # Only normalize the trusted root, never resolve links inside the download.
        candidates.append(
            path.relative_to(root) if path.is_absolute() and path.is_relative_to(root) else path
        )
    folder = directory / subfolder
    if not folder.is_symlink():
        candidates.extend(
            sorted(p for p in folder.rglob("*") if p.suffix.lower() != ".json" and p.is_file())
        )
    files = []
    error = ImageError("DOWNLOAD_FAILED")
    config = (limits or MediaConfig()).model_copy(update={"max_image_bytes": max_bytes})
    for path in candidates:
        path = directory / path
        if path in files or path in exclude or path.suffix.lower() == ".json":
            continue
        try:
            inspect_image(read_private(path, directory, max_bytes), config)
        except ImageError as exc:
            if error.code not in ("TOO_LARGE", "PIXEL_BOMB"):
                error = exc
            continue
        except (OSError, RuntimeError, ValueError):
            continue
        files.append(path)
        # Stop after the first overflow marker so the scheduler reports truncation.
        if exclude or saved or len(files) > config.max_images_per_message:
            break
    if not files:
        raise error
    return files


def _pillow_convert(data, mime, config):
    try:
        from PIL import Image, ImageOps
    except ImportError:
        if mime == "image/bmp":
            raise ImageError("FORMAT_UNSUPPORTED") from None
        return data
    with Image.open(BytesIO(data)) as im:
        _size(*im.size, config)
        im = ImageOps.exif_transpose(im)
        im.thumbnail((config.max_acp_image_dimension,) * 2)
        out = BytesIO()
        if mime == "image/bmp" or "A" in im.getbands() or "transparency" in im.info:
            im.convert("RGBA").save(out, "PNG", exif=b"")
        else:
            im.convert("RGB").save(out, "JPEG", quality=85, exif=b"")
        return out.getvalue()


async def _heic(data, directory, config):
    if sys.platform != "darwin" or not SIPS.is_file():
        raise ImageError("HEIC_UNSUPPORTED")
    source = write_private(directory, data, ".heic")
    dest = directory / (secrets.token_hex(8) + ".jpg")
    proc = await asyncio.create_subprocess_exec(
        str(SIPS),
        "-s",
        "format",
        "jpeg",
        "-s",
        "formatOptions",
        "85",
        str(source),
        "--out",
        str(dest),
        cwd=directory,
        env={"PATH": "/usr/bin:/bin"},
        umask=0o077,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        if await asyncio.wait_for(proc.wait(), min(config.timeout_sec, 10)):
            raise ImageError("HEIC_UNSUPPORTED")
        result = read_private(dest, directory, config.max_image_bytes)
        if inspect_image(result, config)[0] != "image/jpeg":
            raise ImageError("HEIC_UNSUPPORTED")
        return result
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        dest.unlink(missing_ok=True)
        source.unlink(missing_ok=True)


async def validate_and_normalize_image(path, directory, config):
    data = read_private(path, directory, config.max_image_bytes)
    original, w, h = inspect_image(data, config)
    raw_size = len(data)
    if original == "image/heic":
        data = await _heic(data, directory, config)
    if (
        original == "image/bmp"
        or max(w, h) > config.max_acp_image_dimension
        or len(data) > config.acp_inline_max_bytes
    ):
        data = await asyncio.to_thread(_pillow_convert, data, original, config)
    mime, w, h = inspect_image(data, config)
    if mime not in EXTENSIONS:
        raise ImageError("FORMAT_UNSUPPORTED")
    return data, mime, w, h, original, raw_size
