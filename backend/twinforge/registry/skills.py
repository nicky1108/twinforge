"""Local skill inventory, manifests and guarded directory operations."""

import hashlib
import json
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from twinforge.privacy import redact
from twinforge.storage import HostingError, now_ms

from .files import encode, guard, read_bytes
from .skills_hub import MAX_FILE, SKILL_ID, check_id, checked_add, missing, relative, unsafe

MANIFEST = ".twinforge-skill.json"
PATH_ERROR = "INVALID_SKILL_PATH"


def _guard(path):
    guard(path, PATH_ERROR)


def _read(path):
    return read_bytes(path, MAX_FILE, code=PATH_ERROR)


def _manifest(folder):
    raw = _read(folder / MANIFEST)
    if raw is None:
        return {}
    try:
        data = json.loads(raw)
        if (
            isinstance(data, dict)
            and data.get("managed_by") == "twinforge"
            and data.get("skill_id") == folder.name
            and data.get("version") == 1
            and isinstance(data.get("files", []), list)
            and all(
                isinstance(data.get(field, ""), str)
                for field in ("source", "source_type", "name", "description", "content_hash")
            )
        ):
            return data
    except (ValueError, RecursionError):
        pass
    return {}


def _description(uid, raw):
    text = raw.decode("utf-8-sig", errors="replace").strip()
    first = text.split("\n", 1)[0]
    match = re.match(r"^---\r?\n(.{0,16384}?)\r?\n---(?:\r?\n|$)", text, re.DOTALL)
    if match:
        try:
            data = yaml.safe_load(match[1])
            if isinstance(data, dict):
                name, desc = data.get("name"), data.get("description")
                return (
                    redact(name[:120]) if isinstance(name, str) and name else uid,
                    redact(desc[:400]) if isinstance(desc, str) else "",
                )
        except (yaml.YAMLError, ValueError, RecursionError):
            pass
    return uid, redact(first[:160])


def _hash(files):
    h = hashlib.sha256()
    for name, body in sorted(files.items()):
        h.update(name.encode() + b"\0" + hashlib.sha256(body).digest())
    return h.hexdigest()


def _tree(folder):
    _guard(folder)
    for path in folder.rglob("*"):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise unsafe()
        yield path


def _contents(folder):
    files = {}
    for path in _tree(folder):
        if path.is_file() and path != folder / MANIFEST:
            raw = _read(path)
            if raw is None:
                raise missing()
            checked_add(files, path.relative_to(folder).as_posix(), raw)
    if "SKILL.md" not in files:
        raise missing()
    return files


def _write(folder, files, meta):
    _guard(folder)
    if folder.exists():
        if not folder.is_dir() or not _manifest(folder):
            raise HostingError(409, "SKILL_SLUG_CONFLICT", "目标已存在非托管目录，请先确认并移除")
        for _ in _tree(folder):
            pass
    folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder.parent, prefix=".install-") as tmp:
        stage = Path(tmp) / "new"
        stage.mkdir(mode=0o700)
        for name, body in files.items():
            path = stage / relative(name)
            if path.exists() or any(p.is_file() for p in path.parents if p != stage):
                raise unsafe()
            _guard(path)
            if not path.resolve().is_relative_to(stage.resolve()):
                raise unsafe()
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with path.open("xb") as f:
                f.write(body)
        (stage / MANIFEST).write_bytes(encode(meta))
        if _hash(_contents(stage)) != meta["content_hash"]:
            raise unsafe()
        backup = Path(tmp) / "old"
        _guard(folder)
        if folder.exists():
            folder.rename(backup)
        try:
            stage.replace(folder)
        except BaseException:
            if backup.exists():
                backup.rename(folder)
            raise


def _folders(root):
    _guard(root)
    if root.is_dir():
        for folder in sorted(root.iterdir()):
            if SKILL_ID.fullmatch(folder.name) and ".." not in folder.name:
                yield folder


def _registry_files(entry):
    meta = yaml.safe_dump(
        {"name": entry.display_name or entry.id, "description": entry.description},
        sort_keys=False,
        allow_unicode=True,
    )
    return {"SKILL.md": f"---\n{meta}---\n{entry.instructions}".encode()}


def _require(target):
    if not target.primary:
        raise HostingError(409, "AGENT_SKILLS_UNSUPPORTED", "当前 Agent 不支持本机技能安装")


def _scan_root(root):
    found = {}
    for folder in _folders(root):
        try:
            if folder.is_symlink():
                # Show a removable link without following it, even for metadata.
                found[folder.name] = ({}, folder.name, "符号链接，仅可移除链接", 0, True)
                continue
            if not folder.is_dir():
                continue
            doc = _read(folder / "SKILL.md")
            if doc is not None:
                manifest = _manifest(folder)
                count = len(manifest.get("files", []))
                if not count:
                    try:
                        count = sum(path.is_file() for path in _tree(folder) if path.name != MANIFEST)
                    except HostingError:
                        count = 1
                found[folder.name] = (manifest, *_description(folder.name, doc), count, False)
        except HostingError:
            continue
    return found


class SkillLibrary:
    def __init__(self, home, registry):
        self.root = home / "skills_library"
        self.registry = registry

    def list(self):
        items = {}
        for folder in _folders(self.root):
            if folder.is_symlink() or not folder.is_dir():
                continue
            meta = _manifest(folder)
            doc = folder / "SKILL.md"
            if meta and not doc.is_symlink() and doc.is_file():
                items[folder.name] = meta
        return items

    def store(self, uid, source, path, files, overwrite=False, *, source_type="skills_sh", scope=None):
        folder = self.root / check_id(uid)
        _guard(folder)
        prior = _manifest(folder)
        if prior and prior.get("source") != source and not overwrite:
            raise HostingError(409, "SKILL_SLUG_CONFLICT", "全局库已有同名不同来源的技能")
        name, description = _description(uid, files["SKILL.md"])
        meta = {
            "version": 1,
            "managed_by": "twinforge",
            "skill_id": uid,
            "name": name,
            "description": description,
            "source": source,
            "source_type": source_type,
            "repo_path": path,
            "files": sorted(files),
            "content_hash": _hash(files),
            "downloaded_at_ms": now_ms(),
            "scope": scope,
        }
        _write(folder, files, meta)
        return meta

    def remove(self, uid):
        folder = self.root / check_id(uid)
        _guard(folder)
        if not _manifest(folder):
            raise missing()
        for _ in _tree(folder):
            pass
        shutil.rmtree(folder)

    def entries(self, scope=None):
        return {e.id: e for e in self.registry.list(scope) if e.kind == "skill"}

    def scan_agent_skills(self, target, *, library=None, entries=None, cache=None):
        library = self.list() if library is None else library
        entries = self.entries() if entries is None else entries
        cache = {} if cache is None else cache
        local = {}
        if target.primary:
            for root in (target.primary, *target.compat):
                if root not in cache:
                    cache[root] = _scan_root(root)
                for uid, record in cache[root].items():
                    local.setdefault(uid, (root, record))
        counts = dict.fromkeys(("installed", "external", "downloaded", "not_installed"), 0)
        items = []
        for uid in sorted(local.keys() | library.keys() | entries.keys()):
            entry = entries.get(uid)
            meta = library.get(uid, {})
            installed = {}
            root = None
            link = False
            name = meta.get("name") or (entry.display_name if entry else "") or uid
            desc = meta.get("description") or (entry.description if entry else "")
            count = len(meta.get("files", [])) or 1
            if uid in local:
                root, (installed, name, desc, count, link) = local[uid]
                status = "installed" if not link and (installed or meta or entry) else "external"
            else:
                status = "downloaded" if meta else "not_installed"
            counts[status] += 1
            info = installed or meta
            expected = meta.get("content_hash")
            if entry and info.get("source_type", "registry") == "registry":
                expected = _hash(_registry_files(entry))
            items.append(
                {
                    "skill_id": uid,
                    "name": name,
                    "description": desc,
                    "status": status,
                    "source": info.get("source", "本地编写" if entry else ""),
                    "source_type": info.get("source_type", "registry" if entry else "external"),
                    "files_count": count,
                    "installed_path": str(root / uid) if root else None,
                    "in_compat_dir": root in target.compat,
                    "is_shared_dir": bool(root and root.parent.name == ".agents"),
                    "is_symlink": link,
                    "managed_by_twinforge": not link and bool(installed),
                    "needs_update": bool(
                        root and not link and expected and expected != installed.get("content_hash")
                    ),
                    "scope": entry.scope if entry else None,
                    "registry_entry": entry.model_dump() if entry else None,
                    "in_library": bool(meta),
                }
            )
        return {
            "agent_id": target.id,
            "supports_skills_install": bool(target.primary),
            "primary_dir": str(target.primary or ""),
            "compat_dirs": list(map(str, target.compat)),
            "counts": counts,
            "items": items,
        }

    def install(self, target, uid, origin=None, scope=None):
        _require(target)
        source = self.root / check_id(uid)
        dest = target.primary / uid
        _guard(dest)
        if dest.exists() and not _manifest(dest):
            raise HostingError(409, "SKILL_SLUG_CONFLICT", "请先确认并移除本机外部技能，避免覆盖")
        meta = _manifest(source)
        if origin == "registry" or (origin is None and not meta):
            entry = self.entries(scope).get(uid)
            if not entry:
                raise missing()
            meta = self.store(
                uid, "本地编写", "", _registry_files(entry), source_type="registry", scope=entry.scope
            )
        if not meta:
            raise missing()
        files = _contents(source)
        if _hash(files) != meta.get("content_hash"):
            raise HostingError(422, "INVALID_SKILL_PATH", "全局技能内容已改变，请重新下载")
        _write(dest, files, meta)
        return next(item for item in self.scan_agent_skills(target)["items"] if item["skill_id"] == uid)

    def preview(self, target, uid):
        check_id(uid)
        item = next((i for i in self.scan_agent_skills(target)["items"] if i["skill_id"] == uid), None)
        if not item:
            raise missing()
        if item["installed_path"] or item["in_library"]:
            folder = Path(item["installed_path"]) if item["installed_path"] else self.root / uid
            files = _contents(folder)
        else:
            files = _registry_files(self.entries()[uid])
        data = files["SKILL.md"]
        return {
            "skill_id": uid,
            "name": item["name"],
            "source": item["source"],
            "installed_path": item["installed_path"],
            "files": sorted(files),
            "content": redact(data[:65536].decode(errors="replace")),
            "truncated": len(data) > 65536,
        }

    def uninstall_agent_skill(self, target, uid, allow_external=False, location=None):
        _require(target)
        check_id(uid)
        roots = (target.primary, *target.compat)
        for root in roots:
            if location and location != ("primary" if root == target.primary else "compat"):
                continue
            _guard(root)
            folder = root / uid
            if folder.parent.resolve() != root.resolve():
                raise unsafe()
            link = folder.is_symlink()
            if not link and not folder.exists():
                continue
            managed = False
            if not link:
                if folder.is_dir():
                    managed = bool(_manifest(folder))
                if not managed and (not folder.is_dir() or _read(folder / "SKILL.md") is None):
                    raise HostingError(422, "NOT_A_SKILL_DIRECTORY", "此目录不包含技能，不允许删除")
                for _ in _tree(folder):
                    pass
            shared = root.parent.name == ".agents"
            if not managed and not allow_external:
                raise HostingError(
                    409,
                    "EXTERNAL_SKILL_CONFIRM_REQUIRED",
                    "仅移除符号链接，保留原目录，请确认" if link else "请确认卸载本机外部技能",
                    is_symlink=link,
                    installed_path=str(folder),
                    is_shared_dir=shared,
                )
            if link:
                folder.unlink()
            else:
                _guard(folder)
                shutil.rmtree(folder)
            return {
                "ok": True,
                "agent_id": target.id,
                "skill_id": uid,
                "removed_path": str(folder),
                "is_shared_dir": shared,
            }
        raise missing()
