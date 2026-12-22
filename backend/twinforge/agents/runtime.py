import asyncio
import json
import time
from collections import defaultdict
from contextlib import ExitStack, contextmanager

from twinforge.config import AgentSettings
from twinforge.connectors.images import EXTENSIONS, ImageError, scratch_dir, write_private
from twinforge.knowledge.enterprise_context import build_agy_mcp_settings, write_agy_mcp_settings

from .acp import spawn, stop_process
from .base import MockBackend, WorkerClosedError, decode
from .probe import BINARIES, TEMPLATES, CapabilityProbe, discovery_environment


def command(name, settings, stream=False, settings_path=None):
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
        if settings_path:
            args += ["--settings", str(settings_path)]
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
        on_worker_failure=None,
        mcp_policy_provider=None,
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
        self.on_worker_failure = on_worker_failure
        self.mcp_policy_provider = mcp_policy_provider
        self.mcp_policy = mcp_policy_provider() if mcp_policy_provider else None
        self.worker_settings_key = self._settings(self.mcp_policy, True)
        self.lock = asyncio.Lock()
        self.worker = None
        self.worker_model = ""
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

    def _settings(self, policy, allow_tools):
        if self.name == "agy":
            return build_agy_mcp_settings(policy, allow_tools)
        return None

    def _turn_settings(self, request):
        if self.name != "agy":
            return request.restrict_mcp(None), None
        current = self.mcp_policy_provider() if self.mcp_policy_provider else self.mcp_policy
        if self.mcp_policy_provider or current is not None:
            request = request.restrict_mcp(current)
        policy = request.effective_mcp_policy
        return request, self._settings(policy or current, policy is not None)

    async def spawn(self, prompt, model, *, stream=False, permissions=None):
        settings_path = None
        if self.name == "agy":
            directory = self.folder.parent if self.folder.name == "im_reply" else self.folder
            settings_path = write_agy_mcp_settings(
                directory, permissions or self._settings(self.mcp_policy, False)
            )
        args = command(
            self.name, self.settings.model_copy(update={"model": model}), stream, settings_path
        )
        args[0] = self.binary_path
        pos = -1 if self.name == "codex" else len(args)
        args[pos:pos] = self.command_args
        argv = [prompt if arg == "{prompt}" else arg for arg in args]
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        proc = await spawn(
            argv,
            self.cwd,
            discovery_environment(self.env_names),
            stderr=asyncio.subprocess.DEVNULL,
            factory=self.factory,
        )
        return proc, "{prompt}" in args

    async def start(self):
        if not self.stream:
            return
        self.worker_model = self.settings.model
        self.worker_settings_key = self._settings(self.mcp_policy, True)
        self.worker, _ = await self.spawn(
            "", self.worker_model, stream=True, permissions=self.worker_settings_key
        )
        self.session = None
        self.turns = 0
        try:
            await asyncio.sleep(0.2)
            if self.worker.returncode is not None:
                raise RuntimeError("CLI 常驻进程提前退出")
        except BaseException:
            await self._close_worker()
            raise

    async def _close_worker(self):
        worker, self.worker = self.worker, None
        await stop_process(worker)

    async def close(self):
        await asyncio.gather(
            self._close_worker(), *(stop_process(p, graceful=False) for p in self.active_subprocesses)
        )

    async def oneshot(self, prompt, model, permissions=None):
        proc, arg = await self.spawn(prompt, model, permissions=permissions)
        self.active_subprocesses.add(proc)
        try:
            out, _ = await proc.communicate(None if arg else prompt.encode())
            if proc.returncode:
                raise RuntimeError(f"CLI 调用失败（退出码 {proc.returncode}）")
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
            await self._close_worker()
            await self.start()
        finally:
            self.rotating = False
            if self.on_rotate:
                self.on_rotate(self.pid)

    async def set_reply_model(self, model):
        async with self.lock:
            self.settings.model = model
            if self.stream and model != self.worker_model:
                await self.rotate()

    async def sync_mcp_policy(self, policy):
        async with self.lock:
            if self.name == "agy" and self.mcp_policy != policy:
                self.mcp_policy = policy
                if self.stream:
                    await self.rotate()

    @property
    def supports_image_prompt(self):
        return self.name in ("agy", "codex")

    @contextmanager
    def _prompt(self, request):
        with ExitStack() as stack:
            paths = []
            if request.has_images and request.images and self.supports_image_prompt:
                try:
                    directory = stack.enter_context(
                        scratch_dir(self.cwd, "turn", request.scratch_ttl_sec)
                    )
                    for image in request.images:
                        data = image.read()
                        path = write_private(directory, data, EXTENSIONS[image.mime_type])
                        paths.append(str(path.relative_to(self.cwd.resolve())))
                except (OSError, ImageError):
                    paths = []
            delivery = "cli_paths" if paths else "unavailable"
            yield (
                request.prompt(image_delivery=delivery, image_paths=paths),
                "cli_paths" if paths else "degraded",
            )

    async def invoke(self, request, prompt):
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

    async def _generate_stream(self, request, prompt):
        try:
            async with asyncio.timeout(self.settings.timeout_sec):
                try:
                    return await self.invoke(request, prompt)
                except (BrokenPipeError, ConnectionResetError):
                    if self.on_rotate:
                        raise
                    await self._close_worker()
                    return await self.invoke(request, prompt)
        except asyncio.CancelledError:
            # A human takeover cancels just this turn. A new worker must
            # not read the abandoned response as the next IM reply.
            if self.on_rotate and not self.stopping and self.worker:
                await self.rotate()
            else:
                await self._close_worker()
            raise
        except Exception as exc:
            await self._close_worker()
            if self.on_worker_failure:
                self.on_worker_failure(exc)
            raise

    def _check_hosted_worker(self):
        if (
            self.stream
            and self.on_rotate
            and not self.rotating
            and (self.worker is None or self.worker.returncode is not None)
        ):
            raise WorkerClosedError("CLI 托管进程已关闭")

    async def generate(self, request):
        model = request.effective_model(self.settings.model)
        request, turn_settings_key = self._turn_settings(request)
        if (
            self.stream
            and model == self.settings.model
            and turn_settings_key == self.worker_settings_key
        ):
            async with self.lock:
                # A queued request can straddle either a model or a permissions rotation.
                request, turn_settings_key = self._turn_settings(request)
                if model == self.settings.model and turn_settings_key == self.worker_settings_key:
                    self._check_hosted_worker()
                    with self._prompt(request) as (prompt, delivery):
                        result = await self._generate_stream(request, prompt)
                    return result.record_model(
                        request, self.name, "cli", self.worker_model
                    ).record_images(request, delivery)

        # Independent children may run across rotation, but not after worker failure.
        self._check_hosted_worker()
        async with asyncio.timeout(self.settings.timeout_sec):
            with self._prompt(request) as (prompt, delivery):
                result = await self.oneshot(prompt, model, turn_settings_key)
        return result.record_model(request, self.name, "cli", model).record_images(request, delivery)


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
