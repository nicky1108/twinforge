"""Optional one-shot local transcription. Untrusted input never determines the executable."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from twinforge.agents.probe import environment, stop_process


async def prepare(events, connector, config, root):
    for event in events:
        for block in event.blocks:
            if block.kind not in ("voice", "image") or block.text:
                continue
            voice = block.kind == "voice"
            tool = config.voice_to_text if voice else config.image_to_text
            if not tool or not tool.is_absolute() or not block.media_ref:
                return False
            with TemporaryDirectory(dir=root) as temp:
                directory = Path(temp)
                async with asyncio.timeout(config.timeout_sec):
                    source = await connector.download_media(event, block, directory)
                    if (
                        not source.resolve().is_relative_to(directory)
                        or not 0 < source.stat().st_size <= 8 * 1024 * 1024
                    ):
                        return False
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
                        return False
                    block.text = ("[语音转写] " if voice else "[图片摘要] ") + result.decode().strip()[
                        :4000
                    ]
    return True
