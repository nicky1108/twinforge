import argparse
import asyncio
import fcntl
import json
import os
from contextlib import contextmanager

import httpx
import uvicorn

from .agents import CapabilityProbe
from .agents.ma_tokens import MATokenStore
from .api import create_app
from .config import Settings, atomic_write
from .runtime import Runtime
from .storage import HostingStore


@contextmanager
def daemon_lock(settings, host, port):
    """Only one process may subscribe for a given home at a time."""
    marker = settings.home / "daemon.json"
    with (settings.home / "daemon.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("此数据目录已有守护进程运行") from None
        atomic_write(marker, json.dumps({"pid": os.getpid(), "host": host, "port": port}))
        try:
            yield
        finally:
            marker.unlink(missing_ok=True)


def live_status(settings, workspace):
    marker = settings.home / "daemon.json"
    try:
        state = json.loads(marker.read_text())
        if state["host"] not in ("localhost", "127.0.0.1"):
            return None
        os.kill(int(state["pid"]), 0)
        response = httpx.get(
            f"http://{state['host']}:{int(state['port'])}/api/health",
            params={"workspace": workspace},
            timeout=2,
            trust_env=False,
        )
        response.raise_for_status()
        return {**response.json(), "daemon": state}
    except (OSError, ValueError, KeyError, httpx.HTTPError):
        return None


def main():
    parser = argparse.ArgumentParser(prog="twinforge")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="启动本地控制台")
    serve.add_argument("--host")
    serve.add_argument("--port", type=int)
    for key in ("status", "probe", "index"):
        commands.add_parser(key).add_argument("--workspace")
    args = parser.parse_args()
    settings = Settings()
    if args.command == "serve":
        host = args.host or settings.config.host
        if host not in ("127.0.0.1", "localhost"):
            parser.error("控制台仅支持回环地址")
        port = args.port or settings.config.port
        with daemon_lock(settings, host, port):
            uvicorn.run(create_app(settings.home), host=host, port=port, access_log=False)
        return
    ws = settings.load(args.workspace)
    if args.command == "probe":
        folder = settings.directory(ws.workspace_id)
        results = asyncio.run(
            CapabilityProbe(
                folder / "runtime",
                HostingStore(folder, ws.workspace_id),
                ma_tokens=MATokenStore(settings.home, folder),
            ).run()
        )
        result = [r.model_dump() for r in results.values()]
    elif args.command == "status" and (live := live_status(settings, ws.workspace_id)):
        result = live
    else:
        runtime = Runtime(settings, ws)
        if args.command == "index":
            result = {
                "graph": runtime.graph.rebuild_index(),
                "sources": {s["id"]: runtime.knowledge.sync(s["id"]) for s in runtime.knowledge.list()},
            }
        else:
            result = runtime.health()
            result["status"] = "offline"
            result["graph"] = runtime.graph.rows(
                "SELECT (SELECT count(*) FROM entities) entities, (SELECT count(*) FROM relationships) relationships"
            )[0]
            result["home"] = str(settings.home)
    print(json.dumps(result, ensure_ascii=False, indent=2))
