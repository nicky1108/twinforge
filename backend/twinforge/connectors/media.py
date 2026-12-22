"""Voice transcription precedes the silence window. Image files live only for generation."""

import asyncio
import hashlib
from collections import defaultdict
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

from twinforge.agents.probe import environment, stop_process
from twinforge.privacy import redact

from .base import AttachmentMeta, ContentBlock, EventEnvelope
from .images import (
    EXTENSIONS,
    ImageBatchContext,
    ImageError,
    PreparedImage,
    scratch_dir,
    validate_and_normalize_image,
    write_private,
)


async def _transcribe(tool, source, directory):
    proc = await asyncio.create_subprocess_exec(
        str(tool),
        str(source),
        cwd=directory,
        start_new_session=True,
        env=environment(directory),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        result, _ = await proc.communicate()
    finally:
        await stop_process(proc)
    if proc.returncode or not result.strip():
        return ""
    return result.decode().strip()[:4000]


async def prepare_voice(events, connector, config, root):
    for event in events:
        for block in event.blocks:
            if block.kind != "voice" or block.text:
                continue
            tool = config.voice_to_text
            if not tool or not tool.is_absolute() or not block.media_ref:
                return False
            with TemporaryDirectory(dir=root) as temp:
                directory = Path(temp)
                async with asyncio.timeout(config.timeout_sec):
                    source = await connector.download_media(event, block, directory)
                    if (
                        source.is_symlink()
                        or not source.resolve().is_relative_to(directory)
                        or not 0 < source.stat().st_size <= 8 * 1024 * 1024
                    ):
                        return False
                    result = await _transcribe(tool, source, directory)
                    if not result:
                        return False
                    block.text = "[语音转写] " + result
    return True


def _failure(exc):
    if isinstance(exc, ImageError):
        return exc.code
    if isinstance(exc, TimeoutError):
        return "TIMEOUT"
    if isinstance(exc, NotImplementedError):
        return "DOWNLOAD_UNSUPPORTED"
    if isinstance(exc, FileNotFoundError):
        return "CLI_UNAVAILABLE"
    return "DOWNLOAD_FAILED"


def _fail(meta, code):
    meta.error_code = code
    meta.status = "skipped_limit" if code == "LIMIT_EXCEEDED" else "failed"


@dataclass
class ImageBatchHandle:
    images: list[PreparedImage] = field(default_factory=list)
    indices: dict[str, int] = field(default_factory=dict)
    entries: list[tuple[EventEnvelope, ContentBlock]] = field(default_factory=list)
    total_bytes: int = 0
    summaries: dict[int, str] = field(default_factory=dict)

    async def summarize(self, config):
        """Only run an explicitly configured legacy processor on validated pictures."""
        tool = config.image_to_text
        if not tool or not tool.is_absolute():
            return
        for image in self.images:
            try:
                async with asyncio.timeout(config.timeout_sec):
                    text = await _transcribe(tool, image.local_path, image.local_path.parent)
            except (OSError, ValueError, RuntimeError):
                continue
            if text:
                self.summaries[image.index] = redact(text)

    @property
    def context(self):
        if not self.entries:
            return None
        items, failures = [], []
        truncated = 0
        for _, block in self.entries:
            meta = block.attachment
            item = meta.public()
            if meta.status == "skipped_limit":
                truncated += 1
            elif meta.error_code:
                failures.append(meta.error_code)
            if meta.attachment_id in self.indices:
                item["index"] = self.indices[meta.attachment_id]
            items.append(item)
        return ImageBatchContext(
            expected_count=len(items),
            ready_count=len(self.images),
            failed_count=len(failures),
            truncated_count=truncated,
            summary_indices=sorted(self.summaries),
            failure_reasons=list(dict.fromkeys(failures)),
            items=items,
        )

    def payload(self, events):
        if not self.entries:
            return redact("\n".join(e.text for e in events))
        lines = []
        shown = set()
        for event in events:
            if event.text:
                lines.append(redact(event.text))
            for block in event.image_blocks:
                meta = block.attachment
                if not meta:
                    continue
                if meta.status == "skipped_limit":
                    lines.append("[另有图片因数量上限未加载]")
                elif meta.status in ("failed", "unsupported"):
                    lines.append("[图片未能读取]")
                elif index := self.indices.get(meta.attachment_id):
                    origin = {"body": "", "quote": "引用消息", "forward": "转发消息"}[meta.origin]
                    lines.append(f"[{origin}附带图片 #{index}]")
                    if index not in shown and index in self.summaries:
                        lines.append("[图片摘要] " + self.summaries[index])
                        shown.add(index)
        return "\n".join(lines)

    async def add(self, meta, path, directory, batch, config):
        if isinstance(path, ImageError):
            raise path
        data, mime, w, h, original, raw_size = await validate_and_normalize_image(
            path, directory, config
        )
        sha = hashlib.sha256(data).hexdigest()
        image = next((img for img in self.images if img.sha256 == sha), None)
        if not image:
            cost = max(raw_size, len(data))
            if self.total_bytes + cost > config.max_total_image_bytes:
                raise ImageError("LIMIT_EXCEEDED")
            image = PreparedImage(
                index=len(self.images) + 1,
                attachment_id=meta.attachment_id,
                message_id=meta.message_id,
                origin=meta.origin,
                mime_type=mime,
                original_mime_type=original,
                size_bytes=len(data),
                width=w,
                height=h,
                sha256=sha,
                local_path=write_private(batch, data, EXTENSIONS[mime]),
            )
            self.images.append(image)
            self.total_bytes += cost
        self.indices[meta.attachment_id] = image.index
        meta.status = "converted" if original != mime or raw_size != len(data) else "ready"
        meta.error_code = None
        meta.mime_type, meta.size_bytes, meta.width, meta.height = mime, len(data), w, h


_PRIORITY = {"body": 0, "quote": 1, "forward": 2}


def _entries(events, config):
    entries = []
    for event in events:
        for block in event.image_blocks:
            if not block.attachment:
                block.attachment = AttachmentMeta(media_ref=block.media_ref)
            meta = block.attachment
            meta.message_id = meta.message_id or event.message_id
            if (meta.origin == "quote" and not config.include_quoted_images) or (
                meta.origin == "forward" and not config.include_forward_images
            ):
                continue
            entries.append((event, block))
    return sorted(entries, key=lambda pair: _PRIORITY[pair[1].attachment.origin])


def _expand_placeholders(event, blocks, paths):
    # A flattened message may have a single marker for several mget resources.
    # Only expand unidentified markers, never a direct single-resource request.
    if len(paths) <= len(blocks) or all(b.media_ref for b in blocks):
        return
    source = next(b.attachment for b in blocks if not b.media_ref)
    pos = event.blocks.index(blocks[-1]) + 1
    extra = [
        ContentBlock(
            kind="image",
            attachment=AttachmentMeta(
                source=source.source,
                ref_type=source.ref_type,
                message_id=source.message_id,
                origin=source.origin,
            ),
        )
        for _ in paths[len(blocks) :]
    ]
    event.blocks[pos:pos] = extra
    blocks.extend(extra)


async def _prepare_message(handle, connector, config, batch, seq, primary, blocks, capacity):
    if capacity:
        try:
            with TemporaryDirectory(dir=batch, prefix=f"dl-{seq}-") as temp:
                directory = Path(temp)
                async with asyncio.timeout(config.timeout_sec):
                    paths = await connector.download_message_images(
                        blocks[0].attachment.message_id,
                        primary.conversation_id,
                        blocks[:capacity],
                        directory,
                        timeout_sec=config.timeout_sec,
                        max_bytes=config.max_image_bytes,
                    )
                _expand_placeholders(primary, blocks, paths)
                for i, block in enumerate(blocks[:capacity]):
                    try:
                        if i >= len(paths):
                            raise ImageError("DOWNLOAD_FAILED")
                        await handle.add(block.attachment, paths[i], directory, batch, config)
                    except (OSError, ValueError, RuntimeError, SyntaxError, OverflowError) as exc:
                        _fail(block.attachment, _failure(exc))
        except (OSError, ValueError, RuntimeError) as exc:
            for block in blocks[:capacity]:
                _fail(block.attachment, _failure(exc))
    for block in blocks[capacity:]:
        _fail(block.attachment, "LIMIT_EXCEEDED")


def _reuse(handle, blocks, repeated):
    for i, block in enumerate(repeated):
        meta = block.attachment
        source = next(
            (b for b in blocks if block.media_ref and b.media_ref == block.media_ref),
            blocks[min(i, len(blocks) - 1)],
        ).attachment
        block.attachment = source.model_copy(
            update={"origin": meta.origin, "attachment_id": meta.attachment_id}
        )
        if source.attachment_id in handle.indices:
            handle.indices[meta.attachment_id] = handle.indices[source.attachment_id]


@asynccontextmanager
async def prepare_images(events, connector, config, root):
    handle = ImageBatchHandle(entries=_entries(events, config))
    if not handle.entries:
        yield handle
        return
    with ExitStack() as stack:
        if not config.image_enabled:
            for _, block in handle.entries:
                _fail(block.attachment, "DOWNLOAD_UNSUPPORTED")
            yield handle
            return
        try:
            batch = stack.enter_context(scratch_dir(root, "batch", config.scratch_ttl_sec))
        except (OSError, ImageError):
            for _, block in handle.entries:
                _fail(block.attachment, "INVALID_PATH")
            yield handle
            return

        # Group repeated quotations by source message. Process body images first.
        groups = defaultdict(dict)
        for event, block in handle.entries:
            mid = block.attachment.message_id
            groups[mid].setdefault(event.trace_id, (event, []))[1].append(block)
        used = defaultdict(int)
        remaining = config.max_images_per_batch
        for seq, group in enumerate(groups.values()):
            (primary, blocks), *copies = group.values()
            capacity = min(remaining, config.max_images_per_message - used[primary.trace_id])
            await _prepare_message(handle, connector, config, batch, seq, primary, blocks, capacity)
            count = min(capacity, len(blocks))
            remaining -= count
            used[primary.trace_id] += count
            for other, repeated in copies:
                room = config.max_images_per_message - used[other.trace_id]
                _reuse(handle, blocks, repeated[:room])
                used[other.trace_id] += min(room, len(repeated))
                for block in repeated[room:]:
                    _fail(block.attachment, "LIMIT_EXCEEDED")
        handle.entries = _entries(events, config)
        yield handle
