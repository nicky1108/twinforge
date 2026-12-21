import asyncio
import json
import os
import time
from collections import defaultdict

from twinforge.config import AgentSettings

from .base import AgentResponse, MockBackend
from .probe import BINARIES, TEMPLATES, CapabilityProbe, environment, stop_process


def command(name, settings, stream=False):
    args = [BINARIES[name]]
    model, effort = "--model", "--effort"
    if name == "agy":
        args += [
            "--mode",
            "plan",
            "--sandbox",
            "--disable-slash-commands",
            "--no-server",
            "--output-format",
            "stream-json" if stream else "json",
        ]
        if stream:
            args += ["--input-format", "stream-json"]
        args += ["--print"]
    elif name == "claude-code":
        args += [
            "-p",
            "--output-format",
            "json",
            "--tools",
            "",
            "--strict-mcp-config",
            "--no-session-persistence",
        ]
    elif name == "codex":
        args += [
            "exec",
            "--json",
            "--sandbox",
            "read-only",
            "--skip-git-repo-check",
            "--ephemeral",
            "-c",
            'approval_policy="never"',
        ]
        model = "-m"
    else:
        manifest = TEMPLATES[name]
        model, effort = manifest["model"], manifest["effort"]
        args += manifest["command"]
    if settings.model:
        args += [model, settings.model]
    if settings.effort:
        args += (
            ["-c", "model_reasoning_effort=" + json.dumps(settings.effort)]
            if name == "codex"
            else [effort, settings.effort]
        )
    if name == "codex":
        args.append("-")
    return args


def decode(line):
    """Extract only assistant results. Never treat a tool event, usage or error as a reply."""
    try:
        frame = json.loads(line)
    except ValueError:
        return None
    if not isinstance(frame, dict):
        return None
    if frame.get("is_error") or frame.get("type") in ("error", "turn.failed"):
        raise RuntimeError("底座返回错误")
    if "action" in frame:
        return AgentResponse.model_validate(frame)
    result = frame.get("structured_output") or frame.get("result") or frame.get("response")
    if frame.get("type") == "item.completed" and frame["item"].get("type") == "agent_message":
        result = frame["item"]["text"]
    if frame.get("type") == "text" and "part" in frame:
        result = frame["part"]["text"]
    if not result:
        return None
    if isinstance(result, str):
        text = result.strip().removeprefix("```json").removesuffix("```").strip()
        result = json.loads(text)
    return AgentResponse.model_validate(result)


class CLIBackend:
    def __init__(self, name, settings, folder, stream):
        self.name = name
        self.settings = settings
        self.stream = stream
        self.folder = folder
        self.lock = asyncio.Lock()
        self.worker = None
        self.turns = 0
        self.session = None

    async def spawn(self, prompt):
        env = environment(self.folder)
        for key in {
            "codex": ["OPENAI_API_KEY", "CODEX_API_KEY"],
            "claude-code": ["ANTHROPIC_API_KEY"],
            "agy": ["GEMINI_API_KEY"],
        }.get(self.name, []):
            if key in os.environ:
                env[key] = os.environ[key]
        args = command(self.name, self.settings, self.stream)
        argv = [prompt if arg == "{prompt}" else arg for arg in args]
        self.worker = await asyncio.create_subprocess_exec(
            *argv,
            env=env,
            cwd=self.folder,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
            limit=2**20,
        )
        self.turns = 0
        return "{prompt}" in args

    async def close(self):
        worker, self.worker = self.worker, None
        await stop_process(worker)

    async def invoke(self, request):
        prompt = request.prompt()
        if self.session != request.session or self.turns >= self.settings.max_turns:
            await self.close()
        self.session = request.session
        arg = False
        if not self.worker or self.worker.returncode is not None:
            arg = await self.spawn(prompt)
        proc = self.worker
        if self.stream:
            msg = {"type": "user", "message": {"role": "user", "content": prompt}}
            proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
            await proc.stdin.drain()
            while line := await proc.stdout.readline():
                if answer := decode(line):
                    self.turns += 1
                    return answer
            raise BrokenPipeError
        out, _ = await proc.communicate(None if arg else prompt.encode())
        if proc.returncode:
            raise RuntimeError("调用失败")
        if answer := decode(out):
            return answer
        for line in reversed(out.splitlines()):
            if answer := decode(line):
                return answer
        raise ValueError("缺少结构化结果")

    async def generate(self, request):
        async with self.lock:
            try:
                async with asyncio.timeout(self.settings.timeout_sec):
                    try:
                        result = await self.invoke(request)
                    except (BrokenPipeError, ConnectionResetError):
                        await self.close()
                        result = await self.invoke(request)
            except BaseException:
                await self.close()
                raise
            finally:
                if not self.stream:
                    await self.close()
            result.backend = self.name
            result.model_used = self.settings.model or self.name
            return result


class AgentRouter:
    def __init__(self, folder, routing):
        self.routing = routing
        self.probe = CapabilityProbe(folder)
        self.backends = {"mock": MockBackend()}
        self.failures = defaultdict(int)
        self.blocked_until = {}

    def backend(self, name):
        if name not in self.backends:
            settings = self.routing.profiles.get(name, AgentSettings())
            cap = self.probe.results.get(name)
            mode = (
                settings.transport
                if settings.transport != "auto"
                else cap.protocol
                if cap
                else "oneshot_exec"
            )
            self.backends[name] = CLIBackend(
                name,
                settings,
                self.probe.folder / name / "im_reply",
                name == "agy" and mode == "stream_json_daemon",
            )
        return self.backends[name]

    async def generate(self, request):
        start = time.monotonic()
        for name in dict.fromkeys([self.routing.primary, self.routing.fallback]):
            if not name or time.monotonic() < self.blocked_until.get(name, 0):
                continue
            cap = self.probe.results.get(name)
            if cap and not cap.available:
                continue
            try:
                result = await self.backend(name).generate(request)
                if result.action == "reply" and not result.reply_text.strip():
                    raise ValueError
                result.latency_ms = int(1000 * (time.monotonic() - start))
                self.failures[name] = 0
                return result
            except (OSError, TimeoutError, RuntimeError, ValueError, TypeError, KeyError):
                self.failures[name] += 1
                if self.failures[name] >= 3:
                    self.blocked_until[name] = time.monotonic() + 60
        raise RuntimeError("没有可用底座")

    async def close(self):
        await asyncio.gather(*(b.close() for b in self.backends.values()))

    async def configure(self, routing):
        await self.close()
        self.routing = routing
        self.backends = {"mock": MockBackend()}
        self.failures.clear()
        self.blocked_until.clear()
        await self.probe.run()
