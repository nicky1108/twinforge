import asyncio
import json
import time
from collections import defaultdict

from twinforge.config import AgentSettings

from .acp import spawn, stop_process
from .base import MockBackend, decode
from .probe import BINARIES, TEMPLATES, CapabilityProbe, environment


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
            "stream-json" if stream else "json",
            "--tools",
            "",
            "--strict-mcp-config",
            "--no-session-persistence",
        ]
        if stream:
            args += ["--input-format", "stream-json", "--verbose"]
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


class CLIBackend:
    def __init__(
        self,
        name,
        settings,
        folder,
        stream,
        *,
        binary_path="",
        command_args=(),
        workdir=None,
        env_passthrough=None,
        process_factory=None,
        on_rotate=None,
    ):
        self.name = name
        self.settings = settings
        self.stream = stream
        self.folder = folder
        self.cwd = workdir or folder
        self.binary_path = binary_path or BINARIES[name]
        self.command_args = command_args
        self.env_names = (
            TEMPLATES[name]["env_passthrough_defaults"] if env_passthrough is None else env_passthrough
        )
        self.factory = process_factory
        self.on_rotate = on_rotate
        self.lock = asyncio.Lock()
        self.worker = None
        self.active_subprocesses = set()
        self.turns = 0
        self.session = None
        self.rotating = False
        self.stopping = False

    @property
    def pid(self):
        return self.worker.pid if self.worker else None

    async def wait_exit(self):
        return await self.worker.wait()

    async def spawn(self, prompt):
        args = command(self.name, self.settings, self.stream)
        args[0] = self.binary_path
        pos = -1 if self.name == "codex" else len(args)
        args[pos:pos] = self.command_args
        argv = [prompt if arg == "{prompt}" else arg for arg in args]
        proc = await spawn(
            argv,
            self.cwd,
            environment(self.folder, self.env_names),
            stderr=asyncio.subprocess.DEVNULL,
            factory=self.factory,
        )
        return proc, "{prompt}" in args

    async def start(self):
        if not self.stream:
            return
        self.worker, _ = await self.spawn("")
        self.turns = 0
        try:
            await asyncio.sleep(0.2)
            if self.worker.returncode is not None:
                raise RuntimeError("CLI 常驻进程提前退出")
        except BaseException:
            await self.close()
            raise

    async def close(self):
        worker, self.worker = self.worker, None
        await asyncio.gather(
            stop_process(worker), *(stop_process(p, graceful=False) for p in self.active_subprocesses)
        )

    async def oneshot(self, prompt):
        proc, arg = await self.spawn(prompt)
        self.active_subprocesses.add(proc)
        try:
            out, _ = await proc.communicate(None if arg else prompt.encode())
            if proc.returncode:
                raise RuntimeError("调用失败")
            if answer := decode(out):
                return answer
            for line in reversed(out.splitlines()):
                if answer := decode(line):
                    return answer
            raise ValueError("缺少结构化结果")
        finally:
            self.active_subprocesses.discard(proc)
            await stop_process(proc, graceful=False)

    async def rotate(self):
        self.rotating = True
        try:
            await self.close()
            await self.start()
        finally:
            self.rotating = False
            if self.on_rotate:
                self.on_rotate(self.pid)

    async def invoke(self, request):
        prompt = request.prompt()
        if not self.stream:
            return await self.oneshot(prompt)
        if (
            not self.worker
            or self.turns >= self.settings.max_turns
            or (self.session is not None and self.session != request.session)
        ):
            await self.rotate()
        self.session = request.session
        proc = self.worker
        msg = {"type": "user", "message": {"role": "user", "content": prompt}}
        proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
        await proc.stdin.drain()
        while line := await proc.stdout.readline():
            if answer := decode(line):
                self.turns += 1
                return answer
        raise BrokenPipeError

    async def generate(self, request):
        async with self.lock:
            try:
                async with asyncio.timeout(self.settings.timeout_sec):
                    try:
                        result = await self.invoke(request)
                    except (BrokenPipeError, ConnectionResetError):
                        if self.on_rotate or not self.stream:
                            raise
                        await self.close()
                        result = await self.invoke(request)
            except asyncio.CancelledError:
                # A human takeover cancels just this turn. A new worker must
                # not read the abandoned response as the next IM reply.
                if self.stream and self.on_rotate and not self.stopping and self.worker:
                    await self.rotate()
                elif self.stream:
                    await self.close()
                raise
            except Exception:
                if self.stream:
                    await self.close()
                raise
            result.backend = self.name
            result.model_used = self.settings.model or self.name
            return result


class AgentRouter:
    def __init__(self, folder, routing, host_manager=None):
        self.host_manager = host_manager
        self.routing = routing
        self.probe = host_manager.probe if host_manager else CapabilityProbe(folder)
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
        if request.agent_id and self.host_manager:
            return await self.host_manager.generate(request.agent_id, request)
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
        if self.host_manager:
            await self.host_manager.refresh()
        else:
            await self.probe.run()
