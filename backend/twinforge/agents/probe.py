import asyncio
import os
import re
import shutil
import signal
from pathlib import Path

import yaml
from pydantic import BaseModel

TEMPLATES = yaml.safe_load(Path(__file__).with_name("templates.yaml").read_text())
BINARIES = {
    "agy": "agy",
    "claude-code": "claude",
    "codex": "codex",
    **{k: v["binary"] for k, v in TEMPLATES.items()},
}


def environment(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    allowed = {"PATH", "LANG", "LC_ALL", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "SSL_CERT_FILE"}
    return {
        **{key: value for key, value in os.environ.items() if key in allowed},
        "HOME": str(folder),
        "CODEX_HOME": str(folder / ".codex"),
        "XDG_CONFIG_HOME": str(folder / ".config"),
        "CLAUDE_CONFIG_DIR": str(folder / ".claude"),
        "HERMES_HOME": str(folder / ".hermes"),
    }


async def stop_process(proc):
    if proc is None or proc.returncode is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), 2)
        except TimeoutError:
            os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
    except ProcessLookupError:
        await proc.wait()


class Capability(BaseModel):
    id: str
    binary: str
    path: str | None = None
    available: bool = False
    version: str = ""
    protocol: str = "oneshot_exec"
    template: bool = False
    reason: str = ""
    supports_json: bool = False
    supports_sandbox: bool = False


class CapabilityProbe:
    def __init__(self, folder):
        self.folder = folder
        self.results = {}

    async def _call(self, name, path, flag):
        directory = self.folder / name / "probe"
        proc = await asyncio.create_subprocess_exec(
            path,
            flag,
            env=environment(directory),
            cwd=directory,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            stdin=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 4)
            return proc.returncode == 0, out.decode(errors="replace")[:40000]
        finally:
            await stop_process(proc)

    async def probe(self, name, binary):
        item = Capability(id=name, binary=binary, path=shutil.which(binary), template=name in TEMPLATES)
        if not item.path:
            item.reason = "未安装"
            return item
        try:
            (ok, version), (_, help_text) = await asyncio.gather(
                self._call(name, item.path, "--version"), self._call(name, item.path, "--help")
            )
            match = re.search(r"\d+\.\d+(?:\.\d+)?", version)
            item.version = match.group() if match else ""
            item.available = ok
            if not ok:
                item.reason = "版本探测失败"
            if name == "agy" and "stream-json" in help_text:
                item.protocol = "stream_json_daemon"
            item.supports_json = "json" in help_text.lower()
            item.supports_sandbox = "--sandbox" in help_text or "--tools" in help_text
        except (TimeoutError, OSError):
            item.reason = "探测超时或执行失败"
        return item

    async def run(self):
        items = await asyncio.gather(*(self.probe(k, v) for k, v in BINARIES.items()))
        items.append(
            Capability(id="mock", binary="内置", available=True, version="1.0", protocol="in_process")
        )
        self.results = {item.id: item for item in items}
        return self.results
