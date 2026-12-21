---
project: twinforge
stage: READY_FOR_REVIEW
updated_at: 2026-12-21 15:50 +08:00
updated_by: Linux / Codex
next_owner: maintainer
ttl_days: 7
---

# TwinForge Agent 托管与千问办公 MA 交接单

## 1. 当前进度

已在原有图谱、静默窗口、真人介入和审计管线上实现 [Agent 托管规范 v1.1](AGENT_HOSTING_SPEC.md)。目录共 10 项，包含 8 类本地底座、内置 Mock 和固定可配置的千问办公 MA。控制台提供状态、链接校验、启停、切换、连接器归属和审计。真实 IM 默认关闭。

- 后端主要改动在 `agents/{host,acp,ma_openapi,probe,runtime,base}.py`、`agents/templates.yaml`、`storage/hosting.py`、`config.py`、`cli.py`、`runtime.py`、`api/`、`connectors/base.py` 和 `silence.py`。
- 控制台修改 `Agents.tsx`、`Connectors.tsx`、`Dashboard.tsx`、`ui.tsx`、`style.css`。生产资源已同步到 `backend/twinforge/web_static/`。
- 新增 `backend/tests/test_agent_hosting.py` 与回环 HTTP 桩 `ma_openapi_stub.py`。既有 API 和探针断言改为 10 项，钉钉已读复检用例显式绑定 Mock。
- [README](../README.md) 已补接入步骤和 API。全仓格式检查涉及 `PRODUCT_SPEC.md` 中两个 Python 示例，仅调整格式，语法树未变。

## 2. 下一步

维护者可从全新工作区复核以下流程。

1. 确认模拟器初始绑定运行中的 Mock。在「IM 连接器」解绑后发消息，验证 `UNBOUND_CONNECTOR`。绑定已链接但停止的 Agent 后验证 `BOUND_AGENT_NOT_RUNNING`。
2. 在「Agent 底座」完成校验和启动。确认切换后，检查旧实例已停止、连接器归属未自动迁移。再确认换绑，在模拟器中完成一次代回。
3. MA 仅在授权环境中注入服务端环境变量，默认名为 `MA_WORKSPACE_TOKEN`。校验工作空间、远端 Agent 和实际权限，先使用虚构内容。真实 IM 接入前核对事件、已读权限、引用投递、工具权限和数据披露范围。

## 3. 已做决定

- 每个本地工作区对应一个分身。`runtime.db` 独立存储托管状态，使用 WAL、外键、部分唯一索引和连接器唯一约束。v1 升级 v2 时事务重建配置表并检查外键。旧版主底座、模型参数和已启用通道只在首次引导时迁移。
- `GET /api/agents` 和 `POST /api/agents/probe` 返回能力、链接、运行和归属信息。通过 `/api/agents/{id}/verify`、`/link`、`/start`、`/stop` 管理生命周期。旧 `PUT /api/agents` 继续同步配置，入站严格按绑定路由。
- `TWIN_AGENT_ALREADY_RUNNING` 和 `CONNECTOR_ALREADY_BOUND` 均返回 409。显式传 `switch: true` 切换运行实例，传 `reassign: true` 换绑。连接器视角使用 `/api/connectors/{cid}/binding`，Agent 视角使用 `/api/agents/{id}/connectors`，批量分配全成功或全回滚。
- MA 使用 `qwenwork-ma` 和 `ma_openapi`。被动探测不联网，首次链接只读校验准入、空间列表及目标详情。只存凭据变量名，实时返回是否已配置。会话按本地对话隔离，停止时按轮次取消。人工确认触发脱敏状态和 WebSocket 告警，拒绝代答并取消该轮。人工确认和内容撤回均记入审计，零外发。
- 控制台订阅 `agent_state`、`connector_binding`、`agent_action_required`。平台是否就绪与路由是否有效独立显示。

## 4. 验证结果

- `.venv/bin/pytest -q` 全量 162 项通过，其中 108 项既有测试、54 项托管测试。覆盖规范 T01–T32 及受理回包延迟、旧会话终止、撤回、失败轮次、回显拦截和进程回收等边界。
- `ruff check`、`ruff format --check` 在根目录和 `backend` 均通过。`pip check`、`git diff --check` 通过。指定隐私词扫描含未跟踪文件，零匹配。
- `cd frontend && npm run build` 通过，入口引用与实际 JS、CSS 文件一致。
- 使用隔离目录、临时 ACP / CLI 脚本和本机 MA 桩，在 `127.0.0.1:18787` 实测。Chrome 检查 320 至 1400 像素宽度，实操三种协议链接、409 切换与换绑、模拟器代回、人工确认、内容撤回、强制解绑及两类路由拦截。已停服，未发现遗留测试进程或监听端口。

## 5. 分支和提交

`main` 分支，基线 `47bc44d`。工作树保留原有半成品及本轮实现，未暂存、未提交、未推送。验收时请一并检查未跟踪的托管规范、源码、测试与新散列资源，以及旧资源的删除记录。外部接口参考资料不随仓库分发。

## 6. 阻塞项与风险

本地验收无阻塞。真实 CLI 登录、MA 权限、模型行为、真实 IM 收发及部署环境长期稳定性尚未验证。启动外部底座会将所需消息与上下文交给对应服务。默认轮询，服务端环境变量 `TWINFORGE_MA_SSE=1` 可开启 SSE。上游撤回通知只在实时流提供，断线后不会重播。网络中断时远端取消结果可能需要人工核对。

切换目标未链接时保留旧实例。目标已链接但启动失败时，旧实例已停止，目标进入异常态，需手动重新启动可用底座。重启不会自动恢复外部进程或 MA 会话。

## 7. 流程签核记录

- [x] 已按托管规范 v1.1 实施
- [x] Codex 本地自测完成
- [ ] 维护者验收与合并
