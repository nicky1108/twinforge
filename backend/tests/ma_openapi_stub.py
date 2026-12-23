"""Local MA fixture. No account, external requests or stored auth headers."""

import asyncio
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx

PREFIX = "/v1/managed-agent"


class MAStub:
    def __init__(self):
        self.workspace = str(uuid4())
        self.agent = str(uuid4())
        self.token = secrets.token_hex(24)
        self.calls = []
        self.sessions = {}
        self.access = 200
        self.allowed = True
        self.detail = 200
        self.modes_status = 200
        self.modes = [
            {"mode": "performance", "name": "高性能", "description": "综合处理", "default": True},
            {"mode": "fast", "name": "快速"},
        ]
        self.agent_mode = "performance"
        self.archived = False
        self.delay = 0
        self.submit_delay = 0
        self.turn_status = "completed"
        self.mode = "reply"
        self.message_id = "answer"
        self.noop = False
        self.cancel_status = 202
        self.conflict = ""
        self.received = threading.Event()

    def respond(self, method, path, headers, body):
        url = urlsplit(path)
        if headers.get("Authorization") != "Bearer " + self.token:
            return 401, {}
        return self.route(
            method,
            url.path.removeprefix(PREFIX),
            {k: v[0] for k, v in parse_qs(url.query).items()},
            json.loads(body or b"{}"),
            headers.get("Idempotency-Key"),
        )

    async def in_memory(self, request):
        assert str(request.url).startswith(self.base_url + "/")
        code, data = await asyncio.to_thread(
            self.respond, request.method, str(request.url), request.headers, request.content
        )
        if isinstance(data, str):
            return httpx.Response(code, text=data, headers={"Content-Type": "text/event-stream"})
        return httpx.Response(code, json=data, headers={"Retry-After": "0"} if code == 409 else {})

    def __enter__(self):
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def handle_request(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                code, data = stub.respond(self.command, self.path, self.headers, body)
                stream = isinstance(data, str)
                raw = (data if stream else json.dumps(data)).encode()
                try:
                    self.send_response(code)
                    self.send_header(
                        "Content-Type", "text/event-stream" if stream else "application/json"
                    )
                    self.send_header("Content-Length", str(len(raw)))
                    if code == 409:
                        self.send_header("Retry-After", "0")
                    self.end_headers()
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            do_GET = do_POST = do_DELETE = handle_request

        try:
            self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        except PermissionError:
            self.server = None
            self.base_url = f"http://127.0.0.1{PREFIX}"
        else:
            self.thread = threading.Thread(target=self.server.serve_forever, args=(0.01,))
            self.thread.start()
            self.base_url = f"http://127.0.0.1:{self.server.server_port}{PREFIX}"
        self.link = {
            "protocol": "ma_openapi",
            "base_url": self.base_url,
            "workspace_id": self.workspace,
            "remote_agent_id": self.agent,
            "token_env_var": "MA_TEST_TOKEN",
        }
        return self

    def __exit__(self, *args):
        if self.server:
            self.server.shutdown()
            self.thread.join()
            self.server.server_close()

    def matching(self, suffix):
        return [c for c in self.calls if c["path"].endswith(suffix)]

    def route(self, method, path, params, body, key):
        self.calls.append({"method": method, "path": path, "params": params, "body": body, "key": key})
        if path == "/access":
            time.sleep(self.delay)
            return self.access, {"allowed": self.allowed}
        if path == "/session-modes":
            return self.modes_status, {"items": self.modes}
        if path.startswith("/agents"):
            if params.get("workspace_id") != self.workspace:
                return 422, {}
            agent = {
                "id": self.agent,
                "version": 1,
                "name": "示例助手",
                "model": {"mode": self.agent_mode},
                "agent_version_id": str(uuid4()),
                "archived_at": "archived" if self.archived else None,
            }
            if path == "/agents":
                return 200, {"items": [agent]}
            if path == "/agents/" + self.agent:
                if self.detail != 200:
                    return self.detail, {
                        "message": self.token,
                        "code": "DENIED",
                        "trace_id": self.token,
                    }
                return 200, agent
        if method == "POST" and path == "/sessions":
            for field in ("model", "model_mode", "mode"):
                if field in body:
                    return 422, {
                        "code": "VALIDATION_ERROR",
                        "message": (
                            "must be omitted: the model is determined by the Agent version"
                            if field == "mode"
                            else f"unknown field {field} (this surface rejects unrecognised fields)"
                        ),
                        "detail": {"field": "mode" if field == "mode" else ""},
                    }
            if self.conflict:
                code, self.conflict = self.conflict, ""
                return 409, {"code": code}
            if body.get("workspace_id") != self.workspace or body.get("agent_id") != self.agent:
                return 422, {}
            sid = str(uuid4())
            tid = str(uuid4())
            self.sessions[sid] = {"turn_id": tid, "n": 1, "checks": 0, "mode": self.agent_mode}
            time.sleep(self.submit_delay)
            return 202, {"session_id": sid, "first_turn_id": tid, "status": "starting"}
        parts = path.split("/")
        if len(parts) < 3 or parts[2] not in self.sessions:
            return 404, {}
        sid = parts[2]
        state = self.sessions[sid]
        if path.endswith("/prompt"):
            state.update(turn_id=str(uuid4()), n=state["n"] + 1, checks=0)
            time.sleep(self.submit_delay)
            return 202, {"prompt_id": str(uuid4()), "turn_id": state["turn_id"], "status": "queued"}
        tid = state["turn_id"]
        if method == "DELETE":
            return 200, {}
        if path.endswith("/question-response"):
            return 202, {}
        if path.endswith("/cancel"):
            if self.noop:
                return 200, {"status": "noop", "reason": "no_active_turn"}
            return self.cancel_status, {}
        base = 5 * (state["n"] - 1)
        text = self.token if self.mode == "echo" else f"第{state['n']}轮"
        answer = json.dumps({"action": "reply", "reply_text": text})
        if path.endswith("/turns"):
            return 200, {
                "items": [
                    {
                        "turn_id": tid,
                        "status": self.turn_status,
                        "stop_reason": "end_turn",
                        "final_message": answer,
                    }
                ]
            }
        if len(parts) == 3:
            session = {
                "current_turn": None,
                "pending_action": None,
                "error": None,
                "cursor": base + 5,
            }
            if state["mode"] is not None:
                session["mode"] = state["mode"]
            if state.get("terminated"):
                return 200, {**session, "status": "terminated"}
            self.received.set()
            state["checks"] += 1
            if self.mode == "action":
                return 200, {
                    **session,
                    "status": "action_required",
                    "pending_action": {
                        "tool_call_id": "confirm",
                        "questions": [{"question": "请确认 Bearer " + self.token}],
                    },
                }
            status = {"slow": "running", "terminated": "terminated"}.get(self.mode, "idle")
            if self.mode == "starting":
                status = ["starting", "running", "idle"][min(2, state["checks"] - 1)]
            return 200, {**session, "status": status}
        common = {"session_id": sid, "turn_id": tid, "type": "method"}

        def chunk(text, seqs, subtype="agent_message_chunk"):
            update = {"sessionUpdate": subtype, "content": {"type": "text", "text": text}}
            return {
                **common,
                **({"id": self.message_id} if self.message_id is not None else {}),
                "method": "session/update",
                "sub_type": subtype,
                "seq_ids": seqs,
                "seq_id": seqs[-1],
                "raw": {"params": {"update": update}},
            }

        partial = chunk(answer[:10], [base + 3])
        if path.endswith("/events/stream"):

            def frame(kind, data):
                return f"event: {kind}\ndata: {json.dumps(data)}\n\n"

            frames = f"id: {base + 3}\n" + frame("session_event", partial)
            if self.mode == "blocked":
                return 200, frames + frame("content_blocked", {"session_id": sid, "turn_id": tid})
            return 200, frames + frame(
                "error",
                {
                    "code": "resync_required",
                    "poll_url": PREFIX + f"/sessions/{sid}/events",
                    "resume_from": base + 3,
                },
            )
        if path.endswith("/events"):
            if self.mode == "slow":
                return 200, {"items": [], "next_cursor": 0, "has_more": False}
            cursor = int(params["cursor"])
            if cursor < base + 3:
                return 200, {
                    "items": [
                        {**chunk("ignore", [base]), "id": "other", "turn_id": "other"},
                        {**chunk("tool", [base], "tool_call"), "id": "tool"},
                        {
                            **common,
                            "method": "session/prompt",
                            "sub_type": None,
                            "seq_id": base + 1,
                            "seq_ids": [base + 1],
                        },
                        {**chunk("thought", [base + 2], "agent_thought_chunk"), "id": "thought"},
                        partial,
                    ],
                    "has_more": True,
                    "next_cursor": base + 3,
                }
            if cursor >= base + 5:
                return 200, {"items": [], "next_cursor": cursor, "has_more": False}
            return 200, {
                "items": [
                    chunk(answer, [base + 3, base + 4]),
                    {
                        **common,
                        "id": "done",
                        "type": "result",
                        "method": None,
                        "sub_type": "prompt_response",
                        "seq_id": base + 5,
                        "seq_ids": [base + 5],
                        "raw": {"result": {"stopReason": "end_turn", "final_message": answer}},
                    },
                ],
                "has_more": False,
                "next_cursor": base + 5,
            }
        return 404, {}
