"""Managed Agent OpenAPI. Credentials are resolved at the HTTP boundary only."""

import asyncio
import json
import os
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from twinforge.config import MA_BASE_URL, MA_TOKEN_ENV, normalize_ma_base_url
from twinforge.privacy import redact
from twinforge.storage import now_ms

from .acp import finish
from .base import AgentResponse, decode

MA_ID = "qwenwork-ma"


class MAOpenAPIError(RuntimeError):
    def __init__(self, reason, kind="protocol", status=0, code="", trace_id=""):
        super().__init__(redact(reason)[:400])
        self.kind = kind
        self.status = status
        self.code = code
        self.trace_id = trace_id


def resolve_ma_token(token_env_var=MA_TOKEN_ENV):
    if not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,63}", token_env_var):
        raise MAOpenAPIError("无效的 Token 变量名", "configuration")
    return os.environ.get(token_env_var, "").strip()


def _safe(value, token):
    text = str(value or "")
    return redact(text.replace(token, "[已脱敏]") if token else text)[:240]


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value):
        raise MAOpenAPIError("MA 未返回有效的会话或轮次标识")
    return value


def _failure(response, token):
    try:
        data = response.json()
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    code = _safe(data.get("code"), token)
    reason = (
        "远端 Agent 已归档"
        if code == "AGENT_ARCHIVED"
        else f"千问办公 MA 请求失败（HTTP {response.status_code}）"
    )
    return MAOpenAPIError(
        reason, "http", response.status_code, code, _safe(data.get("trace_id"), token)
    )


class _Transport:
    def __init__(self, base_url, token_env_var, timeout_sec):
        self.base_url = normalize_ma_base_url(base_url)
        self.token_env_var = token_env_var
        self.request_timeout = timeout = min(timeout_sec, 8.0)
        self.http = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=min(timeout, 5)), trust_env=False
        )

    def headers(self):
        token = resolve_ma_token(self.token_env_var)
        if not token:
            raise MAOpenAPIError(f"服务端环境变量 {self.token_env_var} 未配置", "token_missing")
        if not token.isascii() or not token.isprintable():
            raise MAOpenAPIError("服务端凭据格式无效", "configuration")
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    async def _exchange(self, method, path, headers, params, body):
        async with asyncio.timeout(self.request_timeout):
            return await self.http.request(
                method, self.base_url + path, headers=headers, params=params, json=body
            )

    async def request(self, method, path, *, expected=(200,), body=None, params=None, submit=False):
        # A retry must have the same idempotency key AND the same prompt nonce.
        extra = {"Idempotency-Key": str(uuid4())} if submit else {}
        retries = 0
        while True:
            headers = self.headers() | extra
            try:
                response = await self._exchange(method, path, headers, params, body)
            except (TimeoutError, httpx.TimeoutException):
                if submit and retries == 0:
                    retries += 1
                    continue
                raise MAOpenAPIError("千问办公 MA 请求超时", "timeout") from None
            except (httpx.HTTPError, httpx.InvalidURL):
                raise MAOpenAPIError("无法连接千问办公 MA", "network") from None
            token = headers["Authorization"][7:]
            if response.status_code not in expected:
                error = _failure(response, token)
                if (
                    submit
                    and error.status == 409
                    and error.code in ("CONCURRENT_OPERATION", "IDEMPOTENCY_IN_PROGRESS")
                ):
                    delay = response.headers.get("Retry-After", "1")
                    await asyncio.sleep(
                        max(0.1, int(delay) if delay.isdigit() and len(delay) < 5 else 1)
                    )
                    continue
                raise error
            try:
                data = response.json() if response.content else {}
            except ValueError:
                raise MAOpenAPIError("MA 响应不是有效 JSON") from None
            if not isinstance(data, dict):
                raise MAOpenAPIError("MA 响应格式错误")
            return data


@dataclass
class MAVerifyResult:
    ok: bool = False
    token_configured: bool = False
    reason: str = ""
    error_kind: str = ""
    handshake: dict = field(default_factory=dict)
    latency_ms: int = 0
    upstream_code: str = ""
    upstream_trace_id: str = ""


async def verify_ma_connection(
    base_url=MA_BASE_URL,
    workspace_id=None,
    remote_agent_id=None,
    token_env_var=MA_TOKEN_ENV,
    timeout_sec=45,
    *,
    readiness=False,
):
    started = time.monotonic()
    api = _Transport(base_url, token_env_var, timeout_sec)
    result = MAVerifyResult()
    try:
        token = resolve_ma_token(token_env_var)
        result.token_configured = bool(token)
        info = {
            "base_url": api.base_url,
            "workspace_id": workspace_id,
            "access_checked": False,
            "access_allowed": None,
        }
        if not readiness:
            try:
                access = await api.request("GET", "/access")
            except MAOpenAPIError as exc:
                # Workspace tokens need not have access to user-level endpoints.
                if exc.status not in (403, 404):
                    raise
            else:
                if access.get("allowed") is not True:
                    raise MAOpenAPIError("当前账号未获千问办公 Managed Agents 产品准入", "access")
                info.update(access_checked=True, access_allowed=True)
            listing = await api.request(
                "GET", "/agents", params={"workspace_id": workspace_id, "limit": 20}
            )
            if not isinstance(listing.get("items"), list):
                raise MAOpenAPIError("无法读取工作空间 Agent 列表")
            if not remote_agent_id:
                info["available_agents"] = [
                    {
                        "id": _safe(i.get("id"), token),
                        "name": _safe(i.get("name"), token),
                        "version": i.get("version") if isinstance(i.get("version"), int) else None,
                        "archived_at": _safe(i.get("archived_at"), token) or None,
                    }
                    for i in listing["items"][:20]
                    if isinstance(i, dict)
                ]
        if remote_agent_id:
            agent = await api.request(
                "GET", f"/agents/{_identifier(remote_agent_id)}", params={"workspace_id": workspace_id}
            )
            if (
                agent.get("id") != remote_agent_id
                or agent.get("workspace_id", workspace_id) != workspace_id
            ):
                raise MAOpenAPIError("远端 Agent 或工作空间 ID 不匹配")
            if agent.get("archived_at") is not None:
                raise MAOpenAPIError("远端 Agent 已归档", "archived")
            model = agent.get("model") or {}
            info["remote_agent"] = {
                "id": remote_agent_id,
                "name": _safe(agent.get("name"), token),
                "version": agent.get("version") if isinstance(agent.get("version"), int) else None,
                "agent_version_id": _safe(agent.get("agent_version_id"), token),
                "model_mode": _safe(model.get("mode"), token) if isinstance(model, dict) else "",
                "archived": False,
            }
        result.ok = True
        result.handshake = info
    except MAOpenAPIError as exc:
        result.reason, result.error_kind = str(exc), exc.kind
        result.upstream_code, result.upstream_trace_id = exc.code, exc.trace_id
    finally:
        await api.http.aclose()
        result.latency_ms = round((time.monotonic() - started) * 1000)
    return result


async def fetch_ma_session_modes(
    base_url=MA_BASE_URL,
    workspace_id=None,
    remote_agent_id=None,
    token_env_var=MA_TOKEN_ENV,
    timeout_sec=45,
    *,
    verified_mode=None,
):
    """Return only safe public mode fields. Never fall back on an auth failure."""
    api = _Transport(base_url, token_env_var, timeout_sec)
    try:
        token = resolve_ma_token(token_env_var)
        try:
            data = await api.request("GET", "/session-modes")
        except MAOpenAPIError as exc:
            if exc.status not in (404, 405):
                raise
            data = {"items": []}
        if not isinstance(data.get("items"), list):
            raise MAOpenAPIError("MA 模型列表格式错误")
        items = []
        for item in data["items"]:
            if not isinstance(item, dict) or not isinstance(item.get("mode"), str):
                continue
            items.append(
                {
                    "id": _safe(item["mode"], token),
                    "label": _safe(item.get("name") or item.get("label"), token),
                    "description": _safe(item.get("description"), token),
                    "is_default": bool(
                        item.get("default")
                        or item.get("is_default")
                        or item["mode"] == data.get("default")
                    ),
                }
            )
        if verified_mode is None and workspace_id and remote_agent_id:
            agent = await api.request(
                "GET", f"/agents/{_identifier(remote_agent_id)}", params={"workspace_id": workspace_id}
            )
            if (
                agent.get("id") != remote_agent_id
                or agent.get("workspace_id", workspace_id) != workspace_id
                or agent.get("archived_at") is not None
            ):
                raise MAOpenAPIError("远端 Agent 不匹配或已归档")
            model = agent.get("model")
            if isinstance(model, dict) and isinstance(model.get("mode"), str):
                verified_mode = model["mode"]
        return items, _safe(verified_mode, token)
    finally:
        await api.http.aclose()


@dataclass
class MASessionState:
    session_id: str
    cursor: int = 0
    turns: int = 0
    last_turn_id: str = ""


@dataclass
class _Turn:
    session_id: str
    turn_id: str
    messages: dict[str, str] = field(default_factory=dict)
    seen: set = field(default_factory=set)
    finished: bool = False
    blocked: bool = False
    question_id: str | None = None
    pending_action: dict | None = None

    def consume(self, event):
        if (
            self.blocked
            or event.get("turn_id") != self.turn_id
            or event.get("session_id", self.session_id) != self.session_id
        ):
            return
        kind, method, subtype = event.get("type"), event.get("method"), event.get("sub_type")
        raw = event.get("raw", {})
        if kind == "error" or raw.get("error"):
            raise MAOpenAPIError("远端轮次执行失败")
        if subtype == "prompt_response" or method == "prompt_response" or kind == "prompt_response":
            if raw.get("result", {}).get("stopReason") != "end_turn":
                raise MAOpenAPIError("远端轮次未正常结束")
            self.finished = True
            return
        if method != "session/update":
            return
        update = raw.get("params", {}).get("update", {})
        if (subtype or update.get("sessionUpdate")) != "agent_message_chunk" or update.get(
            "sessionUpdate", "agent_message_chunk"
        ) != "agent_message_chunk":
            return
        content = update.get("content", {})
        if content.get("type", "text") != "text" or not isinstance(content.get("text"), str):
            return
        mid = event["id"]
        seq = event.get("seq_ids") or [event.get("seq_id")]
        if len(seq) == 1 and (mid, seq[0]) in self.seen:
            return
        self.seen.update((mid, i) for i in seq)
        prior = "" if len(seq) > 1 else self.messages.get(mid, "")
        self.messages[mid] = prior + content["text"]
        if sum(map(len, self.messages.values())) > 2**20:
            raise MAOpenAPIError("MA 回复过长")

    def answer(self):
        text = (
            "".join(self.messages.values()).strip().removeprefix("```json").removesuffix("```").strip()
        )
        try:
            response = decode(text)
        except (ValueError, RuntimeError, TypeError, KeyError):
            response = None
        if not response:
            return AgentResponse(action="skip")
        # Observability codes are assigned only by this transport.
        response.reason_code = ""
        return response


async def _frames(response):
    event = "message"
    cursor = None
    lines = []
    async for line in response.aiter_lines():
        if not line:
            if lines:
                data = json.loads("\n".join(lines))
                if isinstance(data, dict):
                    yield event, cursor, data
            event, cursor, lines = "message", None, []
            continue
        key, _, value = line.partition(":")
        value = value.lstrip(" ")
        if key == "event":
            event = value
        elif key == "id" and value.isdigit():
            cursor = int(value)
        elif key == "data":
            lines.append(value)


class MAOpenAPIClient(_Transport):
    def __init__(
        self,
        base_url,
        workspace_id,
        remote_agent_id,
        token_env_var=MA_TOKEN_ENV,
        max_turns=25,
        timeout_sec=45,
        *,
        use_sse=False,
        on_action=None,
        on_error=None,
    ):
        super().__init__(base_url, token_env_var, timeout_sec)
        self.workspace_id = workspace_id
        self.remote_agent_id = remote_agent_id
        self.max_turns = max_turns
        self.timeout_sec = timeout_sec
        self.use_sse = use_sse
        self.on_action = on_action
        self.on_error = on_error
        self._sessions = {}
        self._locks = defaultdict(asyncio.Lock)
        self._active_turns = set()
        self._tasks = set()
        self._interrupted_submissions = {}
        self._closed = False

    async def _exchange(self, method, path, headers, params, body):
        exchange = super()._exchange(method, path, headers, params, body)
        if "Idempotency-Key" not in headers:
            return await exchange
        # The server may already have accepted a POST when the local turn is
        # cancelled. Give that response a short grace period to learn its IDs.
        task = asyncio.create_task(exchange)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # Finish this POST in the owning turn's cleanup, after the turn
            # timeout is reported. A failed cancellation must remain visible.
            self._interrupted_submissions[asyncio.current_task()] = (task, path)
            raise

    async def _cancel_submission(self, task, path):
        try:
            response = await asyncio.wait_for(task, 3)
            if response.status_code != 202:
                return
            data = response.json()
            if path == "/sessions":
                sid, tid = self._ids(data["session_id"], data["first_turn_id"])
            else:
                sid, tid = self._ids(path.split("/")[2], data["turn_id"])
            await self._cleanup_request(f"/sessions/{sid}/cancel", {"turn_id": tid})
        except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError, MAOpenAPIError):
            if self.on_error:
                self.on_error("远端任务受理状态未确认，请在千问办公核对")

    def _ids(self, sid, tid):
        token = resolve_ma_token(self.token_env_var)
        if token and (token in str(sid) or token in str(tid)):
            raise MAOpenAPIError("MA 会话或轮次标识无效")
        return _identifier(sid), _identifier(tid)

    async def _submit(self, key, prompt):
        state = self._sessions.get(key)
        if state and state.turns < self.max_turns:
            current = await self.request("GET", f"/sessions/{state.session_id}")
            if current.get("status") == "action_required":
                # Never queue another prompt behind an outstanding question.
                pending = current.get("pending_action") or {}
                previous = current.get("current_turn") or {}
                _, tid = self._ids(
                    state.session_id,
                    previous.get("turn_id") or pending.get("turn_id") or state.last_turn_id,
                )
                return state, _Turn(state.session_id, tid, pending_action=pending)
            if current.get("status") == "terminated":
                state = None
        if state and state.turns < self.max_turns:
            data = await self.request(
                "POST",
                f"/sessions/{state.session_id}/prompt",
                body={"text": prompt},
                expected=(202,),
                submit=True,
            )
            _, tid = self._ids(state.session_id, data.get("turn_id"))
        else:
            data = await self.request(
                "POST",
                "/sessions",
                expected=(202,),
                submit=True,
                body={
                    "workspace_id": self.workspace_id,
                    "agent_id": self.remote_agent_id,
                    "locale": "zh-CN",
                    "timezone": "Asia/Shanghai",
                    **({"model": {"mode": key[1]}} if key[1] else {}),
                    "initial_prompt": {"text": prompt},
                },
            )
            sid, tid = self._ids(data.get("session_id"), data.get("first_turn_id"))
            state = MASessionState(sid)
            self._sessions[key] = state
        state.last_turn_id = tid
        state.turns += 1
        return state, _Turn(state.session_id, tid)

    async def _poll(self, state, turn):
        while True:
            page = await self.request(
                "GET",
                f"/sessions/{state.session_id}/events",
                params={"cursor": state.cursor, "limit": 100},
            )
            for event in page["items"]:
                turn.consume(event)
            previous = state.cursor
            state.cursor = page.get("next_cursor") or previous
            if not page.get("has_more"):
                return
            if state.cursor == previous:
                raise MAOpenAPIError("MA 事件分页缺少续读游标")

    async def _stream(self, state, turn):
        """Read a short slice. Recheck authoritative session status between streams."""
        path = f"/sessions/{state.session_id}/events"
        headers = self.headers() | {"Accept": "text/event-stream"}
        try:
            async with (
                asyncio.timeout(1.5),
                self.http.stream(
                    "GET",
                    self.base_url + path + "/stream",
                    params={"cursor": state.cursor, "include_status": "true"},
                    headers=headers,
                ) as res,
            ):
                if res.status_code != 200:
                    return
                async for kind, cursor, data in _frames(res):
                    if data.get("session_id", state.session_id) != state.session_id:
                        continue
                    if kind == "session_event":
                        turn.consume(data)
                        if cursor is not None:
                            state.cursor = cursor
                    elif kind == "session_status":
                        if data.get("status") == "terminated":
                            raise MAOpenAPIError("远端会话已终止")
                        if data.get("status") == "action_required":
                            return "action_required"
                    elif kind == "content_blocked" and data.get("turn_id") in (turn.turn_id, None):
                        turn.messages.clear()
                        turn.blocked = True
                        return
                    elif kind == "done":
                        if data.get("reason") == "session_terminated":
                            raise MAOpenAPIError("远端会话已终止")
                        return
                    elif kind == "error":
                        # Never send Authorization to an upstream-provided origin.
                        if (
                            data.get("poll_url")
                            and data["poll_url"] != urlsplit(self.base_url + path).path
                        ):
                            raise MAOpenAPIError("MA 不可信的事件补齐地址")
                        # Catch up via the canonical events path from the last
                        # confirmed message boundary, before applying resume_from.
                        return data.get("resume_from")
        except (TimeoutError, httpx.HTTPError, ValueError):
            return  # polling below catches up from the last complete SSE boundary

    async def _cleanup_request(self, path, body):
        try:
            async with asyncio.timeout(3):
                await self.request("POST", path, body=body, expected=(202, 200))
        except (MAOpenAPIError, TimeoutError):
            if self.on_error:
                self.on_error("远端轮次取消未确认，请在千问办公核对")

    async def _cancel(self, sid, tid):
        if (sid, tid) in self._active_turns:
            self._active_turns.remove((sid, tid))
            await self._cleanup_request(f"/sessions/{sid}/cancel", {"turn_id": tid})

    def _action(self, turn, pending, trace_id):
        token = resolve_ma_token(self.token_env_var)
        tool = pending.get("tool_call_id")
        arguments = pending.get("input") or {}
        question = pending.get("questions") or pending.get("question")
        if not question and isinstance(arguments, dict):
            question = arguments.get("questions") or arguments.get("question")
        if isinstance(question, list):
            question = " / ".join(
                str(q.get("question") or q.get("text") or "") if isinstance(q, dict) else str(q)
                for q in question
            )
        if self.on_action:
            self.on_action(
                {
                    "session_id": turn.session_id,
                    "turn_id": turn.turn_id,
                    "tool_call_id": _safe(tool, token),
                    "summary": _safe(question or "远端 Agent 请求人工确认", token),
                    "at_ms": now_ms(),
                },
                trace_id,
            )
        turn.question_id = tool
        return AgentResponse(action="escalate_to_owner", reason_code="MA_ACTION_REQUIRED")

    async def _completed(self, path, turn, status):
        if status.get("error"):
            raise MAOpenAPIError("远端会话报告错误")
        current = status.get("current_turn") or {}
        if current.get("turn_id") == turn.turn_id and current.get("status"):
            outcome = current["status"]
        else:
            try:
                page = await self.request(
                    "GET", path + "/turns", params={"pagination": "keyset", "limit": 3}
                )
            except MAOpenAPIError as exc:
                if exc.status not in (404, 405):
                    raise
                # Some deployments only expose session status and events.
                return status["status"] == "idle"
            outcome = next(
                (i.get("status") for i in page.get("items", []) if i.get("turn_id") == turn.turn_id),
                None,
            )
        if outcome in ("failed", "error", "cancelled", "canceled", "terminated", "blocked"):
            raise MAOpenAPIError("远端轮次执行失败或已取消")
        if outcome in ("completed", "succeeded", "success"):
            return True
        return status["status"] == "idle" and outcome is None

    async def _read(self, state, turn, trace_id):
        delay = 0.3
        path = f"/sessions/{state.session_id}"
        if turn.pending_action is not None:
            return self._action(turn, turn.pending_action, trace_id)
        status = await self.request("GET", path)
        while True:
            if status["status"] == "action_required":
                return self._action(turn, status.get("pending_action") or {}, trace_id)
            if status["status"] == "terminated":
                raise MAOpenAPIError("远端会话已终止")
            resume = None
            if self.use_sse:
                resume = await self._stream(state, turn)
                if turn.blocked:
                    return AgentResponse(action="skip", reason_code="MA_CONTENT_BLOCKED")
                if resume == "action_required":
                    status = await self.request("GET", path)
                    if status["status"] != "action_required":
                        status = {"status": "action_required"}
                    continue
            await self._poll(state, turn)
            if isinstance(resume, int) and resume > 0:
                state.cursor = max(state.cursor, resume)
            if not turn.finished:
                await asyncio.sleep(delay)
                delay = min(1.0, delay * 1.5)
            status = await self.request("GET", path)
            if turn.finished and status["status"] not in ("action_required", "terminated"):
                if await self._completed(path, turn, status):
                    result = turn.answer()
                    token = resolve_ma_token(self.token_env_var)
                    if token and token in result.model_dump_json():
                        raise MAOpenAPIError("MA 返回内容包含受保护字段")
                    return result
                await asyncio.sleep(delay)
                delay = min(1.0, delay * 1.5)

    async def _end_turn(self, turn):
        # Refusing a question does not end the remote turn. Complete both
        # operations even if the inference budget expired during cleanup.
        if turn.question_id:
            await self._cleanup_request(
                f"/sessions/{turn.session_id}/question-response",
                {"tool_call_id": turn.question_id, "outcome": "cancelled"},
            )
        await self._cancel(turn.session_id, turn.turn_id)

    async def _run(self, request):
        key = (request.session, request.model_override)
        async with self._locks[key]:
            if self._closed:
                raise MAOpenAPIError("MA 托管已停止")
            active = None
            try:
                async with asyncio.timeout(self.timeout_sec):
                    state, turn = await self._submit(key, request.prompt(image_delivery="unavailable"))
                    active = (state.session_id, turn.turn_id)
                    self._active_turns.add(active)
                    answer = await self._read(state, turn, request.trace_id)
                    if not answer.reason_code:
                        self._active_turns.discard(active)
                    return answer.record_model(
                        request, MA_ID, "ma_openapi", request.model_override
                    ).record_images(request, "degraded_unsupported")
            except (MAOpenAPIError, TimeoutError) as exc:
                if self.on_error:
                    reason = "Agent 生成超时" if isinstance(exc, TimeoutError) else str(exc)
                    self.on_error(f"{type(exc).__name__} · {reason}")
                raise
            finally:
                if not active or active in self._active_turns:
                    self._sessions.pop(key, None)
                if pending := self._interrupted_submissions.pop(asyncio.current_task(), None):
                    await finish(self._cancel_submission(*pending))
                elif active and active in self._active_turns:
                    await finish(self._end_turn(turn))

    async def generate(self, request):
        if self._closed:
            raise MAOpenAPIError("MA 托管已停止")
        task = asyncio.create_task(self._run(request))
        self._tasks.add(task)
        try:
            return await task
        finally:
            self._tasks.discard(task)

    async def close(self):
        self._closed = True
        await asyncio.gather(*(self._cancel(*key) for key in list(self._active_turns)))
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._sessions.clear()
        self._locks.clear()
        await self.http.aclose()
