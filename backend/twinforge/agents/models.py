"""Read-only model discovery. Recommendations only refer to accepted upstream rows."""

import asyncio
import json
import math
import os
import re
from contextlib import suppress
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from twinforge.config import ModelId, ModelListSource, ModelListStatus
from twinforge.privacy import redact
from twinforge.storage import now_ms

from .acp import ACPClient, ACPMethodUnsupported, declares, sanitize
from .ma_openapi import MA_ID, MAOpenAPIError, fetch_ma_session_modes
from .probe import TEMPLATES, discovery_environment, inspect_command

_MAX_BYTES = 2 * 1024 * 1024
_MODEL_ID = TypeAdapter(ModelId)
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
_AUTH_REQUIRED = re.compile(
    r"\b(?:sign[\s-]?in|log[\s-]?in|not (?:logged|signed) in|unauthori[sz]ed|unauthenticated|"
    r"auth(?:entication)? (?:is )?(?:required|failed))\b|未登录|请(?:先)?登录|需要认证|认证失败",
    re.IGNORECASE,
)
_DISCOVERY_TIMEOUTS = {"cli": 20.0, "acp": 12.0}
_FAST = {"mini", "flash", "lite", "haiku", "nano", "fast", "economy"}
_LIGHT = _FAST | {"turbo", "small", "quick", "spark", "7b", "8b"}
_HIGH = {
    "opus",
    "pro",
    "max",
    "ultra",
    "xhigh",
    "flagship",
    "performance",
    "codex",
    "sonnet",
    "reasoning",
    "o1",
    "o3",
    "neon",
}
_SOURCES = {
    "acp_protocol": "ACP 协议",
    "cli_command": "CLI 命令",
    "cli_local_cache": "官方本地缓存",
    "ma_openapi_session_modes": "MA 会话模式",
    "ma_openapi_agent": "MA Agent 配置",
    "mock_demo": "Mock 演示",
}


class ModelOption(BaseModel):
    id: ModelId
    label: str
    description: str = ""
    tier_hint: Literal["flagship", "balanced", "fast", "unknown"] = "unknown"
    is_default: bool = False
    raw_source: ModelListSource


class ModelCatalogResult(BaseModel):
    available_models: list[ModelOption] = Field(default_factory=list)
    model_list_source: ModelListSource = "unavailable"
    model_list_status: ModelListStatus
    model_list_message: str
    fetched_at: int = Field(default_factory=now_ms)
    recommended_reply_model: str | None = None
    recommended_graph_model: str | None = None


def unavailable(reason, status="error"):
    return ModelCatalogResult(
        model_list_status=status,
        model_list_message=f"未从该 Agent 获取到模型列表（{redact(reason)[:240]}），请手动输入模型 ID 或点击重新获取",
    )


def _discovery_timeout(protocol):
    raw = os.getenv(
        f"TWINFORGE_{protocol.upper()}_MODEL_DISCOVERY_TIMEOUT",
        os.getenv("TWINFORGE_MODEL_DISCOVERY_TIMEOUT", ""),
    )
    with suppress(ValueError):
        seconds = float(raw)
        if math.isfinite(seconds) and seconds > 0:
            return seconds
    return _DISCOVERY_TIMEOUTS[protocol]


def _words(option):
    return set(re.split(r"[-_./\s]+", (option.id + " " + option.label).lower()))


def _tier(option):
    words = _words(option)
    if words & _LIGHT or option.id == "speed":
        return "fast"
    if words & _HIGH or re.search(
        r"(?i)(?:^|[-_./\s])gpt-5(?:$|[-_./\s])", option.id + " " + option.label
    ):
        return "flagship"
    if option.id in {"standard", "balanced", "auto"}:
        return "balanced"
    return "unknown"


def _catalog(options, *, ranked=False):
    unique = {}
    for option in options:
        if option.id in unique:
            unique[option.id].is_default |= option.is_default
        else:
            unique[option.id] = option
    models = list(unique.values())
    if not models:
        return unavailable("查询成功，但没有返回可用的模型项", "empty")
    source = models[0].raw_source
    reply = (
        next((m for m in models if m.is_default and m.tier_hint != "fast"), None)
        or next((m for m in models if m.tier_hint == "flagship"), None)
        or next((m for m in models if m.is_default), models[0])
    )
    fast = [m for m in models if m.tier_hint == "fast"]
    if fast:
        graph = next((m for m in fast if _words(m) & _FAST), fast[0])
    else:
        graph = next(
            (m for m in models if m.tier_hint == "balanced" and m.id != reply.id),
            models[-1] if ranked else models[0],
        )
    return ModelCatalogResult(
        available_models=models,
        model_list_source=source,
        model_list_status="ok",
        model_list_message=f"已通过{_SOURCES[source]}获取到 {len(models)} 个可用模型",
        recommended_reply_model=reply.id,
        recommended_graph_model=graph.id,
    )


def _options(rows, source, *, current="", env=None):
    """Whitelist the fields which may cross the API and SQLite boundaries."""
    if not isinstance(rows, list):
        return

    def clean(value):
        if not isinstance(value, str):
            return ""
        text = _ANSI.sub("", value).strip()
        return sanitize(text, env or {})

    for row in rows:
        if isinstance(row, str):
            row = {"id": row}
        if not isinstance(row, dict):
            continue
        uid = clean(row.get("modelId") or row.get("id") or row.get("slug"))
        if not uid:
            continue
        try:
            _MODEL_ID.validate_python(uid)
        except ValidationError:
            continue
        label = clean(row.get("name") or row.get("label") or row.get("display_name"))
        item = ModelOption(
            id=uid,
            label=label[:240] or uid,
            description=clean(row.get("description"))[:240],
            is_default=uid == current
            or any(row.get(k) is True for k in ("isDefault", "default", "is_default")),
            raw_source=source,
        )
        tier = row.get("tier_hint")
        item.tier_hint = tier if tier in ("flagship", "fast", "balanced") else _tier(item)
        yield item


def _acp_options(payload):
    if not isinstance(payload, dict):
        return
    current = payload.get("currentModelId")
    models = payload.get("models")
    if isinstance(models, dict):
        yield from _acp_options(models)
    else:
        yield from _options(models, "acp_protocol", current=current)
    yield from _options(payload.get("availableModels"), "acp_protocol", current=current)
    for config in payload.get("configOptions") or []:
        if not isinstance(config, dict) or "model" not in (config.get("category"), config.get("id")):
            continue
        if not isinstance(config.get("options"), list):
            continue
        for option in config["options"]:
            group = option.get("options", [option]) if isinstance(option, dict) else [option]
            if isinstance(group, list):
                choices = [
                    {**row, "modelId": row["value"]}
                    if isinstance(row, dict) and "value" in row
                    else row
                    for row in group
                ]
                yield from _options(choices, "acp_protocol", current=config.get("currentValue"))
    for key in ("agentCapabilities", "sessionCapabilities"):
        yield from _acp_options(payload.get(key))


async def _acp_models(argv, cwd, env, factory, initialized):
    client = initialized or ACPClient(argv, cwd, env, process_factory=factory)
    timeout = _discovery_timeout("acp")
    try:
        async with asyncio.timeout(timeout):
            if not initialized:
                await client.start(timeout=timeout)
            caps = client.capabilities
            items = [*_acp_options(client.initial_models), *_acp_options(caps)]
            if not items:
                with suppress(ACPMethodUnsupported):
                    await client.new_session()
                    items = list(_acp_options(client.session_models))
            if not items and (
                declares(caps, "models/list", "listModels")
                or isinstance(caps.get("models"), dict)
                and declares(caps["models"], "list")
            ):
                with suppress(ACPMethodUnsupported):
                    data = await client.list_models()
                    items = [*_acp_options(data), *_options(data.get("items"), "acp_protocol")]
            return items
    finally:
        if not initialized:
            await client.close()


def _read_cache(path):
    if not path.is_file():
        return None
    with path.open("rb") as stream:
        raw = stream.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES:
        raise ValueError
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        raise TypeError
    rows = [
        {
            "id": row["slug"],
            "label": row.get("display_name"),
            "description": row.get("description"),
            "priority": row.get("priority"),
            "is_default": row.get("is_default"),
        }
        for row in data["models"]
        if isinstance(row, dict)
        and row.get("slug")
        and row.get("visibility") != "hide"
        and row.get("supported_in_api") is not False
    ]
    rows.sort(key=lambda row: row["priority"] if type(row.get("priority")) is int else float("inf"))
    return rows


def _command_rows(text, parser):
    text = _ANSI.sub("", text)
    lines = text.splitlines()
    if parser != "tsv":
        # A progress banner may precede a JSON array or object.
        for index, line in enumerate(lines):
            if line.lstrip().startswith(("[", "{")):
                try:
                    data = json.loads("\n".join(lines[index:]))
                except ValueError:
                    break
                if isinstance(data, dict):
                    data = data.get("models") or data.get("items")
                return data if isinstance(data, list) else []
    rows = []
    for line in lines:
        if re.match(r"(?i)^\s*(?:fetching|loading|retrieving|updating|checking|downloading)\b", line):
            continue
        parts = line.split("\t", 2)
        uid = parts[0].strip()
        if (
            (parser == "tsv" and len(parts) < 2)
            or (len(parts) == 1 and _AUTH_REQUIRED.fullmatch(uid.rstrip(".!")))
            or uid.lower().rstrip(":")
            in {
                "id",
                "model",
                "models",
                "model_id",
                "model-id",
                "name",
                "usage",
                "provider",
                "available",
                "error",
                "warning",
                "done",
                "success",
                "ok",
            }
            or uid.endswith(("...", ":"))
        ):
            continue
        rows.append(
            {
                "id": uid,
                "label": parts[1] if len(parts) > 1 else "",
                "description": parts[2] if len(parts) > 2 else "",
            }
        )
    return rows


async def _cli_models(aid, binary, cwd, env, factory, *, acp_error=""):
    def failure(reason, status="error"):
        if acp_error:
            return unavailable(f"{acp_error}，{reason}")
        return unavailable(reason, status)

    manifest = TEMPLATES[aid]
    empty_cache = False
    if aid == "codex":
        override = os.getenv("TWINFORGE_CODEX_MODELS_CACHE")
        codex_home = env.get("CODEX_HOME")
        home = Path(codex_home) if codex_home else Path(env.get("HOME") or Path.home()) / ".codex"
        path = Path(override) if override else home / manifest["local_models_cache"]
        try:
            rows = await asyncio.to_thread(_read_cache, path)
        except (ValueError, TypeError, OSError, RecursionError):
            return failure("Codex 本地模型缓存损坏、过大或无法读取")
        if rows is not None:
            items = list(_options(rows, "cli_local_cache", env=env))
            if items:
                if not any(m.is_default for m in items):
                    items[0].is_default = True
                return _catalog(items, ranked=True)
            empty_cache = True
    if not binary:
        if empty_cache:
            return failure("CLI 本地缓存没有可见模型", "empty")
        return failure("未找到 CLI 可执行文件或可用的本地模型缓存", "unsupported")
    timeout = _discovery_timeout("cli")
    args = manifest.get("models_command")
    if not args:
        ok, help_text, err = await inspect_command([binary, "--help"], cwd, env, timeout, factory)
        if not ok:
            if err == "探测超时":
                return failure("CLI 模型查询超时（读取帮助信息）")
            if _AUTH_REQUIRED.search(_ANSI.sub("", help_text)):
                return failure("CLI 未登录或需要认证")
            return failure("无法读取 CLI 帮助信息")
        if re.search(r"(?m)^\s*models(?:\s|$)|\bcommands:\s*models\b", help_text, re.IGNORECASE):
            args = ["models"]
        elif re.search(r"(?:^|\s)--list-models(?:[\s,=]|$)", help_text):
            args = ["--list-models"]
        else:
            return failure("当前 CLI 未提供模型查询接口", "unsupported")
    ok, output, err = await inspect_command(
        [binary, *args], cwd, env, timeout, factory, stdout_only=True, limit=_MAX_BYTES
    )
    if not ok and err == "探测超时":
        return failure("CLI 模型查询超时")
    diagnostic = _ANSI.sub("", output + "\n" + err)
    unknown = re.search(
        r"(?i)(?:unknown|unrecognized|invalid|unexpected|no such) (?:sub)?(?:command|argument|option)|未知命令",
        diagnostic,
    )
    if ok and not unknown:
        rows = _command_rows(output, manifest["models_parser"])
        items = list(_options(rows, "cli_command", env=env))
        if items:
            return _catalog(items)
    if _AUTH_REQUIRED.search(diagnostic):
        return failure("CLI 未登录或需要认证")
    if unknown or (aid == "codex" and not ok and not err):
        if empty_cache:
            return failure("本地缓存没有可见模型，当前 CLI 不支持模型查询命令", "empty")
        return failure("当前 CLI 不支持模型查询命令", "unsupported")
    if not ok:
        return failure("CLI 模型查询命令执行失败")
    return failure("CLI 查询成功，但没有返回可用的模型项", "empty")


async def discover_models(
    agent_id,
    protocol,
    *,
    binary=None,
    cwd=None,
    env=None,
    acp_command=(),
    acp_client=None,
    ma_config=None,
    verified_mode=None,
    process_factory=None,
):
    """Discovery failure is observable but cannot invalidate a successful handshake."""
    try:
        if agent_id == "mock":
            return _catalog(
                _options(
                    [
                        {"id": "mock-flagship", "label": "Mock 旗舰演示模型", "is_default": True},
                        {"id": "mock-fast", "label": "Mock 轻量高速演示模型"},
                    ],
                    "mock_demo",
                )
            )
        if agent_id == MA_ID:
            rows, mode = await fetch_ma_session_modes(**(ma_config or {}), verified_mode=verified_mode)
            return _catalog(
                [
                    *_options(rows, "ma_openapi_session_modes", current=mode),
                    *_options([mode], "ma_openapi_agent", current=mode),
                ]
            )
        if env is None:
            env = discovery_environment()
        acp_error = ""
        if protocol == "acp" and (acp_client or (acp_command and binary)):
            try:
                items = await _acp_models(acp_command, cwd, env, process_factory, acp_client)
            except TimeoutError:
                acp_error = "ACP 模型查询超时"
            except (OSError, ValueError, RuntimeError, TypeError, AttributeError, KeyError) as exc:
                # Only report a fixed category. Protocol errors can contain credentials.
                if _AUTH_REQUIRED.search(_ANSI.sub("", str(exc))):
                    acp_error = "ACP 认证失败"
                else:
                    acp_error = "ACP 模型查询失败"
            else:
                if items:
                    return _catalog(items)
        return await _cli_models(agent_id, binary, cwd, env, process_factory, acp_error=acp_error)
    except MAOpenAPIError as exc:
        return unavailable(str(exc))
    except (ValueError, OSError, TypeError, AttributeError, KeyError, RuntimeError):
        # Untrusted protocol exceptions can contain subprocess output or headers.
        return unavailable("读取模型目录失败，请检查连接或命令输出格式")
