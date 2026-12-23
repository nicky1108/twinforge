"""Bounded skills.sh catalog and GitHub Contents client."""

import base64
import json
import os
import re
import time
from collections import OrderedDict
from urllib.parse import quote, urlsplit

import httpx

from twinforge.storage import HostingError, now_ms

MAX_FILE = 512 * 1024
MAX_TOTAL = 5 * 1024 * 1024
MAX_FILES = 50
MAX_DEPTH = 4
SKILL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
SOURCE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
HOSTS = {"skills.sh", "api.github.com", "raw.githubusercontent.com"}
GITHUB = "https://api.github.com/repos"
RAW = "https://raw.githubusercontent.com"


def unsafe():
    return HostingError(422, "INVALID_SKILL_PATH", "技能标识、来源或相对路径不安全")


def too_large():
    return HostingError(
        422, "SKILL_ARCHIVE_TOO_LARGE", "技能超过限制（4 层、50 个文件、单文件 512 KiB、总计 5 MiB）"
    )


def unavailable():
    return HostingError(502, "SKILLS_HUB_UNAVAILABLE", "技能源暂时不可用，请稍后重试")


def missing():
    return HostingError(404, "SKILL_NOT_FOUND", "未找到技能或 SKILL.md")


def check_id(uid):
    if not isinstance(uid, str) or not SKILL_ID.fullmatch(uid) or ".." in uid:
        raise unsafe()
    return uid


def relative(path):
    if (
        not isinstance(path, str)
        or len(path) > 2048
        or re.search(r"[\\:\x00-\x1f\x7f\ud800-\udfff]", path)
        or any(
            p.casefold() in ("", ".", "..", ".git", ".twinforge-skill.json") or len(p.encode()) > 255
            for p in path.split("/")
        )
    ):
        raise unsafe()
    return path


def check_source(source):
    if not isinstance(source, str) or not SOURCE.fullmatch(source):
        raise unsafe()
    return relative(source)


def checked_add(files, name, data):
    relative(name)
    if (
        name in files
        or len(name.split("/")) > MAX_DEPTH + 1
        or len(files) >= MAX_FILES
        or len(data) > MAX_FILE
        or sum(map(len, files.values())) + len(data) > MAX_TOTAL
    ):
        raise too_large()
    files[name] = data


def _decode(data):
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        raise unavailable() from None


def _catalog(data):
    if not isinstance(data, dict) or not isinstance(data.get("skills"), list):
        raise unavailable()
    result = []
    for item in data["skills"]:
        if not isinstance(item, dict):
            continue
        try:
            source = check_source(item.get("source"))
            uid = check_id(item.get("skillId"))
            count = max(0, int(item.get("installs", 0)))
        except (HostingError, ValueError, OverflowError, TypeError):
            continue
        result.append(
            {
                "source": source,
                "skill_id": uid,
                "name": str(item.get("name") or uid)[:200],
                "installs": count,
                "is_official": item.get("isOfficial") is True,
            }
        )
    return result


class SkillsHub:
    def __init__(self, transport=None):
        self.transport = transport
        self.cache = OrderedDict()

    def client(self):
        return httpx.AsyncClient(
            transport=self.transport, timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False
        )

    async def _get(self, client, url, *, params=None, limit=2 * 1024 * 1024, archive=False):
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc not in HOSTS:
            raise unsafe()
        headers = {}
        if parsed.netloc == "api.github.com" and (token := os.getenv("GITHUB_TOKEN")):
            headers["Authorization"] = "Bearer " + token
        try:
            async with client.stream("GET", url, params=params, headers=headers) as res:
                if res.status_code in (403, 429):
                    raise HostingError(429, "SKILLS_HUB_RATE_LIMITED", "技能源请求过于频繁，请稍后重试")
                if res.status_code == 404 and parsed.netloc != "skills.sh":
                    return None
                if res.status_code != 200:
                    raise unavailable()
                data = bytearray()
                async for chunk in res.aiter_bytes():
                    if len(data) + len(chunk) > limit:
                        raise too_large() if archive else unavailable()
                    data.extend(chunk)
                return bytes(data)
        except (httpx.HTTPError, httpx.InvalidURL, OSError):
            raise unavailable() from None

    async def _load(self, key, ttl, url, params, refresh):
        cached = self.cache.get(key)
        if cached:
            self.cache.move_to_end(key)
            if not refresh and time.monotonic() - cached[0] < ttl:
                return {**cached[1], "cached": True}
        try:
            async with self.client() as client:
                items = _catalog(_decode(await self._get(client, url, params=params)))
        except HostingError as exc:
            if cached and exc.status_code == 502:
                return {**cached[1], "cached": True, "stale": True}
            raise
        result = {"items": items, "cached": False, "stale": False, "fetched_at_ms": now_ms()}
        self.cache[key] = (time.monotonic(), result)
        if len(self.cache) > 64:
            self.cache.popitem(last=False)
        return result

    async def popular(self, page=0, refresh=False):
        return await self._load(
            ("popular", page), 300, f"https://skills.sh/api/skills/all-time/{page}", None, refresh
        )

    async def search(self, q, limit=20, refresh=False):
        q = q.strip()
        if len(q) < 2:
            raise HostingError(422, "QUERY_TOO_SHORT", "至少输入 2 个字符开始搜索")
        if not 1 <= limit <= 50:
            raise HostingError(422, "INVALID_LIMIT", "结果数量应在 1 至 50 之间")
        result = await self._load(
            ("search", q, limit), 120, "https://skills.sh/api/search", {"q": q, "limit": limit}, refresh
        )
        return {**result, "query": q}

    async def download(self, source, skill_id, subdir=None):
        check_source(source)
        uid = check_id(skill_id)
        paths = list(
            dict.fromkeys(
                ([relative(subdir)] if subdir is not None else []) + [f"skills/{uid}", uid, ""]
            )
        )
        async with self.client() as client:
            repo = _Repository(self, client, source)
            try:
                for path in paths:
                    rows = await repo.directory(path)
                    if not any(
                        r["name"] in ("SKILL.md", "skill.md") and r["type"] == "file" for r in rows
                    ):
                        continue
                    await repo.collect(path, rows, root=not path)
                    if "SKILL.md" in repo.files:
                        return path, repo.files, False
            except HostingError as exc:
                if exc.status_code != 429:
                    raise
                for branch in ("main", "master"):
                    for path in paths:
                        address = "/".join(filter(None, [RAW, source, branch, quote(path), "SKILL.md"]))
                        raw = await self._get(client, address, limit=MAX_FILE, archive=True)
                        if raw is not None:
                            return path, {"SKILL.md": raw}, True
                raise
        raise missing()


class _Repository:
    def __init__(self, hub, client, source):
        self.hub = hub
        self.client = client
        self.source = source
        self.files = {}
        self.directories = 0

    async def contents(self, path):
        address = f"{GITHUB}/{self.source}/contents"
        raw = await self.hub._get(
            self.client, address + ("/" + quote(path) if path else ""), archive=True
        )
        return _decode(raw) if raw is not None else None

    async def directory(self, path):
        self.directories += 1
        if self.directories > 100:
            raise too_large()
        rows = await self.contents(path)
        if not isinstance(rows, list):
            return []
        result = []
        for row in rows:
            if (
                not isinstance(row, dict)
                or row.get("type") not in ("file", "dir")
                or row.get("submodule_git_url")
                or row.get("target")
            ):
                continue
            name = row.get("name")
            if name == ".git" and row["type"] == "dir":
                continue
            if "/" in relative(name):
                raise unsafe()
            expected = "/".join(filter(None, [path, name]))
            if row.get("path", expected) != expected:
                raise unsafe()
            if row["type"] == "dir" and name.startswith("."):
                continue
            result.append(row)
        return result

    async def file(self, row, path, local):
        size = row.get("size", 0)
        if not isinstance(size, int) or size > MAX_FILE or len(self.files) >= MAX_FILES:
            raise too_large()
        address = row.get("download_url")
        if address:
            if not isinstance(address, str) or not address.startswith(f"{RAW}/{self.source}/"):
                raise unsafe()
            data = await self.hub._get(self.client, address, limit=MAX_FILE, archive=True)
            if data is None:
                raise missing()
        else:
            obj = row if "content" in row else await self.contents(path)
            if (
                not isinstance(obj, dict)
                or obj.get("type") != "file"
                or obj.get("target")
                or obj.get("submodule_git_url")
            ):
                raise missing()
            try:
                data = base64.b64decode("".join(obj["content"].split()), validate=True)
            except (KeyError, ValueError, TypeError, AttributeError):
                raise unavailable() from None
        checked_add(self.files, local, data)

    async def collect(self, path, rows, prefix="", root=False):
        if not prefix:
            doc = next((r for r in rows if r["name"] == "SKILL.md" and r["type"] == "file"), None)
            doc = doc or next(r for r in rows if r["name"] == "skill.md" and r["type"] == "file")
            await self.file(doc, "/".join(filter(None, [path, doc["name"]])), "SKILL.md")
        for row in rows:
            name = row["name"]
            if not prefix and name in ("SKILL.md", "skill.md"):
                continue
            if root and (
                row["type"] != "dir"
                or not re.search(
                    r"(?<![\w/.-])(?:\./)?" + re.escape(name) + "/",
                    self.files["SKILL.md"].decode(errors="replace"),
                )
            ):
                continue
            local = prefix + name
            remote = "/".join(filter(None, [path, name]))
            if row["type"] == "dir":
                if len(local.split("/")) > MAX_DEPTH:
                    raise too_large()
                await self.collect(remote, await self.directory(remote), local + "/")
            else:
                await self.file(row, remote, local)
