---
project: twinforge
stage: PHASE1_ACCEPTED
updated_at: 2026-12-21 13:40 +08:00
updated_by: Linux / Codex
next_owner: maintainer
ttl_days: 7
---

# TwinForge Phase 1 交接单

## 1. 当前进度

本地闭环已完成。首次运行初始化默认工作区、示例图谱、模拟器和 Mock。真实 IM 默认关闭。内嵌控制台覆盖运行总览、IM 联调、底座、图谱、知识源和 MCP 与技能。

## 2. 下一步

由验收方复核 [README](../README.md) 中的本地流程。真实账号接入需在获得授权的目标环境用专用测试会话核对事件字段、已读权限、引用投递及 CLI 登录状态，并完成 72 小时观察。重点检查不双发、不误标已读、不跨会话泄露。

## 3. 已做决定

沿用 1A、2A、3A、4A。控制台产物随 Python 包发布，原始 Markdown 只读。默认不把正文落入审计，外部标识加盐哈希。在线文档保留适配接口，配置投影仅供预览。

## 4. 验证结果

- `.venv/bin/pytest -q` 通过 104 项。`ruff check backend`、`ruff format --check backend` 与 `pip check` 通过。
- `cd frontend && npm install && npm run build` 成功，产物为 `backend/twinforge/web_static/`。wheel 含控制台、声明式模板与 19 份示例 Markdown。
- `twinforge serve --host 127.0.0.1 --port 18787` 实测首页、静态资源、健康、底座、图谱、模拟入站、已读打断和审计。重复入站去重，连续追问合并，确认只外发一次。测试结束已停服。
- Chrome 桌面与手机宽度均能访问全部六页。已实操工作区切换、消息打断、合并追踪、反馈、底座配置、图谱重建、知识增量索引与配置启停。
- 平台收发使用离线样本和模拟 HTTP，外部 CLI 推理使用测试进程。未在真实账号、真实模型或目标常驻机器运行。

## 5. 分支和提交

独立仓库 `twinforge`，分支 `main`，Phase 1 已本地提交；开源发布到 GitHub `nicky1108/twinforge`。主要改动在 `backend/`、`frontend/`、`examples/sample-graph/` 和根目录项目配置。

## 6. 阻塞项与风险

本地验收无阻塞。真实 IM 的可见事件由应用权限决定。底座探针只验证本机执行与版本、帮助信息。第三方 CLI 的参数、登录和工具权限需在部署环境验证。媒体处理依赖用户提供的本地可执行程序。

## 7. 流程签核记录

- [x] 已按产品规格和任务中确认的架构实施
- [x] Codex 实现与本地自测完成
- [x] agy 验收通过（钉钉 dws 契约修复后二次验收 PASS）

