---
project: twinforge
stage: READY_FOR_REVIEW
updated_at: 2026-12-21 16:40 +08:00
updated_by: Linux / Codex
next_owner: maintainer
ttl_days: 7
---

# TwinForge 阶段二交接单

## 1. 当前进度

已实现 [Agent 托管规范 v1.2](AGENT_HOSTING_SPEC.md) 的实时目录、双模型选择、运行态分流与热更新。保留单工作区单活、连接器独占和三段式真人介入检测。真实 IM 默认关闭。使用说明见 [README](../README.md#选择与切换双模型)。

- `storage/hosting.py` 和 `config.py` 负责 Schema v3、配置校验、旧值回填与兼容镜像。
- `agents/models.py`、`agents/templates.yaml` 和各协议实现负责实时探测、选项过滤、来源与推荐。`agents/host.py` 维护 300 秒内存缓存、热更新和按角色记录的最近调用。
- `api/`、`runtime.py`、`context/curation.py` 和 `silence.py` 接通消息回复、知识召回和图谱建议。
- 控制台的 `Agents.tsx` 与 `DualModels.tsx` 共用双模型选择区。`ui.tsx` 中的运行摘要同时用于底座页和运行总览。构建产物在 `backend/twinforge/web_static/`。

## 2. 下一步

维护者可用隔离工作区复核以下流程。

1. 打开「Agent 底座 → 配置双模型」，检查 Mock 演示来源。选择两个不同模型并保存，在模拟器触发代回。检查 `GET /api/health` 的 `active_agent.last_models_used.reply` 和 `GET /api/audit` 的 `outbound[].model_used`。
2. 调用 `POST /api/knowledge/recall` 与 `POST /api/context/curate`，对照 `model_role`、`model_slot` 和 `diagnostics.configured_model`。通过 `PATCH /api/agents/{id}/models` 只修改一个槽位并复测。停止后两个接口均应返回 409 `NO_RUNNING_AGENT`。
3. 在授权环境核验实际 CLI 版本、ACP 握手与 MA 权限。首次链接或编辑后检查目录来源。用「重新获取模型列表」跳过内存缓存。检查未暴露列表时的原因、手动输入和重试。仅使用虚构材料试运行。

## 3. 已做决定

- `runtime.db` 从 v1 先升级至 v2，再按缺失列执行幂等迁移。旧 `model` 回填至 `reply_model`，后续写入持续同步。图谱模型独立，空串交给协议默认值。旧版 `PUT /api/agents` 同步回复模型并保留图谱配置。
- `verify` 实时预览且不落库。`POST/PUT .../link` 强制探测并返回目录。列表与单项详情使用摘要。进程重启、缓存过期、重探测、解绑或强制刷新后重新获取，不用 SQLite 快照代替实时查询。没有有效项时返回空列表和两个空推荐值。
- ACP 读取握手、会话或显式声明的模型能力，回退 CLI 时保留真实来源。CLI 读取声明的命令或 Codex 官方缓存。MA 只读查询会话模式与远端 Agent 配置。数据库仅保存凭据变量名，模拟演示源限 Mock。
- `reply` 和 `recall` 走 `reply_model`，`graph` 走 `graph_model`。常驻 CLI 的回复模型变更触发受控轮换，不同模型通过独立、受跟踪的单次进程执行。ACP 与 MA 按会话和模型隔离。`agent_models_updated` 通知工作区内的控制台刷新。
- 知识召回遵循披露域，图谱梳理先脱敏，最多接受 12000 字符，仅返回建议。诊断只记录模型、角色、协议、调用标识与时间等，不含提示正文。

## 4. 验证结果

- `.venv/bin/pytest` 全量 198 项通过，含 90 项托管测试。v1.2 新增 36 项，覆盖 T33–T42，含协议实参、代理传递、快照和 TTL、迁移、进程轮换、WebSocket、审计、跨工作区隔离与异常路径。
- `.venv/bin/ruff check backend`、`.venv/bin/ruff format --check backend`、`.venv/bin/pip check`、`git diff --check` 通过。含未跟踪文件的指定隐私词、凭据特征与外部参考文件名扫描无命中。
- `cd frontend && npm run build` 通过。核对入口引用与 JS、CSS 文件一致。额外构建 wheel 并隔离安装，检查示例图谱、静态页面、双模型配置、召回与梳理接口。
- 在隔离目录启动 `127.0.0.1:18787`，只使用临时脚本、回环 MA 桩与合成凭据。Chrome 检查 320 至 1400 像素的八种宽度，实操首次确认、刷新、手动输入、空列表、热更新、409 切换与换绑、模拟代回及四类审计提示。已停服。

## 5. 分支和提交

`main` 分支，基线 `edb1149`。保留任务开始时已有的规范改动。项目与共享交接均仅本地更新，未暂存、未提交、未推送。验收时请纳入新增模块、静态资源以及旧散列资源的删除记录。额外安装包在 Git 忽略的 `.local-test/dist/` 下。

## 6. 阻塞项与风险

本地验收无阻塞。真实账号、远端权限、实际可用额度和长期运行稳定性尚未验证。选用外部底座时，模型请求会携带相应材料与上下文。留空时诊断以底座标识表示默认模型，Mock 使用角色对应的演示值。常驻 CLI 轮换失败会保留新配置并进入异常态，需修正配置后重启。服务重启不会自动拉起外部 Agent。

## 7. 流程签核记录

- [x] 已按托管规范 v1.2 实施
- [x] Codex 本地自测和打包完成
- [ ] 维护者验收与提交
