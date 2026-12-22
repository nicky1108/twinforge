# TwinForge Agent 托管、协议链接（ACP / CLI / MA OpenAPI）与连接器独占绑定技术设计规范

> - 文档版本：v1.2（在 v1.1 本地 ACP/CLI + 千问办公 MA OpenAPI 托管体系上，增量引入**实时模型列表探测（禁止硬编码假列表）**与**双模型选择及运行态分流（`reply_model` / `graph_model`）**）
> - 适用范围：TwinForge 后端（FastAPI / Python 3.12 / SQLite）与前端控制台（React 19 / TypeScript / Vite）
> - 目标读者：实现工程师与自动化编码代理（可直接按本规范拆解实施并验收）

---

## v1.8 补充说明

下文的单运行实例限制及其冲突响应仅适用于历史版本。v1.8 使用 `runtime.db` v5，允许同工作区的多个 Agent 独立启停。每个连接器仍只有一个归属，单连接器 PUT 默认原子改绑。启动接口仅在显式传入 `switch: true` 时停止其他实例。健康检查和托管列表通过 `running_agents`、`running_count` 展示全部运行实例。

IM 消息只发往该连接器绑定且正在运行的实例。连接器的 `reply_policy` 控制静默、接管暂停和分身标签。配置、接口及回滚步骤见 [托管与连接器归属](../README.md#托管与连接器归属) 和 [各通道回复规则](../README.md#分别设置各通道的回复规则)。

## v1.7 补充说明

下文保留 v1.2 的协议和数据库设计供迁移对照。v1.7 使用 `runtime.db` v4，保留双模型与独占绑定约束。升级时重建 `agent_configs` 以支持 `app_server`，在探测快照中记录来源、登录状态、脱敏提示、已检查位置和启动命令，并执行外键检查。

Codex 优先使用可用的 App Server，保留 CLI 单次执行。验证链接只执行初始化握手。实际生成时启动独立的临时只读会话，拒绝反向工具请求，结束后回收进程组。已链接底座支持 `POST /api/agents/{id}/test`。[连接和测试步骤](../README.md#连接本机-codex)包括探测顺序和登录方式。

## 目录

1. [架构总览与模块划分](#1-架构总览与模块划分)
2. [SQLite 数据模型与唯一性约束（DDL + 迁移逻辑）](#2-sqlite-数据模型与唯一性约束ddl--迁移逻辑)
3. [Agent 探测、ACP/CLI 协议握手与千问办公 MA OpenAPI 接入细则](#3-agent-探测acpcli-协议握手与千问办公-ma-openapi-接入细则)
   - [3.7 实时模型列表探测、三协议采集细则与诚实兜底（v1.2 新增）](#37-实时模型列表探测三协议采集细则与诚实兜底v12-新增)
4. [生命周期状态机、托管器与硬约束 1](#4-生命周期状态机托管器与硬约束-1)
   - [4.5 运行态双模型分流、动态热更新与可观测性（v1.2 新增）](#45-运行态双模型分流动态热更新与可观测性v12-新增)
5. [连接器 1:N 独占绑定与运行时入站路由规则（硬约束 2）](#5-连接器-1n-独占绑定与运行时入站路由规则硬约束-2)
6. [完整 REST API 与 WebSocket 契约](#6-完整-rest-api-与-websocket-契约)
   - [6.5 双模型运行态触发与诊断接口（v1.2 新增）](#65-双模型运行态触发与诊断接口v12-新增)
7. [前端 UI 交互与组件设计](#7-前端-ui-交互与组件设计)
8. [自动化测试矩阵与验收清单](#8-自动化测试矩阵与验收清单)

---

## 1. 架构总览与模块划分

### 1.1 设计目标与核心不变量

Phase 1 已完成本地闭环（示例图谱、静默窗口、三段式真人介入检测、隐私审计与基础多底座探测）。本次升级将「静态主备路由配置」演进为**可观测、可托管、带强约束的统一 Agent 生命周期管理与连接器独占路由体系**，在不推翻原 ACP/CLI 设计的前提下，将**千问办公 MA（Managed Agent OpenAPI）**作为第三种接入协议无缝并入同一状态机、存储模型与控制面，核心落点如下：

1. **三类协议统一探测与接入**：
   - 自动识别本机 8 类主流本地 Agent（`agy`、`codex`、`claude-code`、`opencode`、`hermes`、`dsh`、`codebuddy`、`qoder`），真实探测并验证 **ACP（Agent Client Protocol, JSON-RPC 2.0 over stdio）** 与 **CLI（`stream_json_daemon` / `oneshot_exec`）** 协议。
   - 内置进程内 `mock` 演示底座（`protocol="mock"`）。
   - 原生并入云端托管智能体底座 **`qwenwork-ma`（显示名「千问办公 MA」）**，协议为 **`ma_openapi`（前端标签「MA OpenAPI」）**；它不依赖本机可执行文件扫描，而在 Agent 底座固定呈现为一个可配置接入项（默认始终 `detected`，直到通过真实只读 OpenAPI 校验完成首次链接）。
2. **显式首次链接、只读校验与安全边界**：
   - 统一复用五态生命周期（`uninstalled` / `detected` / `linked_stopped` / `running` / `error`）；首次链接必须执行真实协议校验（ACP `initialize` 握手 / CLI 可执行与模式验证 / MA OpenAPI `Authorization: Bearer` 只读校验）后方可持久化；无有效 Token 或校验失败时保持 `detected`/未链接，严禁伪造已链接态。
   - **Token 安全红线**：MA 的 Workspace Token / User API Key 仅由服务端受保护配置或环境变量读取，数据库与配置仅存**环境变量名**（如 `MA_WORKSPACE_TOKEN`），前端仅展示「已配置 / 未配置」状态位，绝不明文回显、绝不写入仓库、SQLite、URL 或普通日志。
3. **硬约束 1（分身单活 Agent）**：每个 Twin（与 TwinForge `Workspace` 1:1 映射，`twin_id == workspace_id`，默认 `"default"`）**同一时刻最多只能有 1 个 `running` 状态的 Agent**。该不变量对本地 `acp`/`cli`/`mock` 与远端 `ma_openapi` 无差别生效，由**并发锁 + 状态机守卫 + SQLite 部分唯一索引**三重保障；默认冲突返回 `409 Conflict`，支持显式 `switch: true` 原子切换。
4. **硬约束 2（连接器 1:N 独占绑定与显式路由）**：每个连接器至多归属 **1 个 Agent**（SQLite `UNIQUE(twin_id, connector_id)` 强制保障），单个 Agent（含 `qwenwork-ma`）可同时管理 **N 个连接器**（如 `dingtalk`、`feishu`、`simulator`）。运行时入站消息严格按绑定关系路由，未绑定返回 `UNBOUND_CONNECTOR`、绑定 Agent 未启动返回 `BOUND_AGENT_NOT_RUNNING`，严禁静默乱路由。
5. **硬约束 3（v1.2 双模型分工与实时真实模型列表）**：
   - **连接后双模型明确选择**：所有 Agent 连接/配置后均需明确配置两个独立模型槽位——① **消息回复生成与知识召回处理模型（`reply_model`）**（界面与文档明确提示「建议选择该 Agent 旗舰模型」）；② **个人图谱梳理模型（`graph_model`）**（界面与文档明确提示「建议选择最快速和便宜的模型」），且支持在 `linked_stopped` / `running` 状态下随时热更新并立即同步运行态。
   - **实时获取模型列表，严禁硬编码假列表伪装**：通过专用接口 `GET /api/agents/{agent_id}/models`（支持 `?refresh=true` 强制刷新）并在首次链接成功后自动拉取，按 ACP 协议载荷、CLI 真实命令/官方本地缓存、MA OpenAPI `/session-modes`（及 `/agents/{id}`）或 Mock 演示源真实获取；未获取到时诚实返回 `available_models: []`、`recommended_* = null` 及清晰中文原因，允许用户随时手动输入自定义模型 ID。
   - **运行态双模型可观测分流**：消息回复生成（`model_role="reply"`）与知识召回处理（`model_role="recall"`）严格读取当前运行中 Agent 的 `reply_model`，个人图谱梳理/抽取链路（`model_role="graph"`）严格读取 `graph_model`，透传至底层协议并在返回值与运行态诊断元数据中清晰记录实际使用的 `model` 与 `model_role`。

### 1.2 核心概念映射

| 概念 | 工程映射 | 说明 |
| :--- | :--- | :--- |
| **Twin（分身）** | `twin_id == workspace_id`（默认 `"default"`） | 每个工作区目录 `~/.twinforge/workspaces/<workspace_id>/` 对应一个独立分身实例；API 继续沿用 `?workspace=<id>` 查询参数并在响应体中显式返回 `twin_id` |
| **Canonical `agent_id`** | `"agy" \| "codex" \| "claude-code" \| "opencode" \| "hermes" \| "dsh" \| "codebuddy" \| "qoder" \| "mock" \| "qwenwork-ma"` | 共 10 个规范底座 ID（8 本地 + `mock` + `qwenwork-ma`）；`claude-code` 对应可执行文件 `claude`（路径解析层可将别名 `"claude"` 归一化为 `"claude-code"`）；`qwenwork-ma` 显示名为「千问办公 MA」，不查找本机二进制 |
| **接入协议枚举（`ProtocolType`）** | `"acp" \| "cli" \| "mock" \| "ma_openapi"` | 前端对应展示标签：`ACP`、`CLI (常驻 / 单次)`、`Mock`、`MA OpenAPI` |
| **运行态存储** | `<workspace_dir>/runtime.db` | 与隐私审计库 `audit.db`、派生图谱库 `context_index.db`、知识索引库 `knowledge.db` 物理分离，避免破坏 `audit.db` 隐私只追加契约 |
| **双模型槽位（v1.2）** | `reply_model` / `graph_model` | 持久化于 `runtime.db` 的 `agent_configs` 表（Schema v3）；`reply_model` 面向消息回复与知识召回（建议旗舰模型），`graph_model` 面向个人图谱梳理（建议最快速和便宜模型）；旧列 `model` 保留作向后兼容镜像（同步 `reply_model`） |
| **模型列表来源（`ModelListSource`）** | `"acp_protocol" \| "cli_command" \| "cli_local_cache" \| "ma_openapi_session_modes" \| "ma_openapi_agent" \| "mock_demo" \| "unavailable"` | 诚实标识 `available_models` 的真实数据来源，禁止用静态硬编码厂商清单伪装 |
| **运行态模型角色（`ModelRole`）** | `"reply" \| "recall" \| "graph"` | `"reply"` 与 `"recall"` 绑定 `reply_model`，`"graph"` 绑定 `graph_model`；随请求派发并落入响应诊断元数据 |

### 1.3 分层架构图

```mermaid
flowchart TB
    subgraph UI["前端控制台 (React 19 / Light Theme)"]
        DASH["Dashboard.tsx\n托管 Agent 与受管连接器总览"]
        AGUI["Agents.tsx\n运行横幅 / 卡片 / 首次链接与双模型选择(实时拉取)"]
        CNUI["Connectors.tsx\n模拟器路由提示 / 独占归属分配与换绑"]
    end

    subgraph API["控制面 API (FastAPI + WebSocket)"]
        REST["REST Endpoints\n/api/agents/* & /api/agents/{id}/models\n/api/connectors/* & /api/context/curate & /api/knowledge/recall"]
        WSEVT["/ws/events\nagent_state / agent_models_updated\nconnector_binding / agent_action_required"]
    end

    subgraph HOST["Agent 托管与绑定域 (Per-Twin Runtime)"]
        PROBE["CapabilityProbe & ModelCatalogProbe\n本机二进制/ACP/CLI/MA 探测 + 三协议实时模型列表采集"]
        MGR["AgentHostManager\nPer-Twin Lock + 五态状态机 + 双模型分流与热更新"]
        ACP["ACPClient\nstdio JSON-RPC 2.0 常驻会话"]
        CLI["CLIBackend\nstream_json_daemon / oneshot_exec"]
        MA["MAOpenAPIClient\nHTTPS Bearer OpenAPI 会话 / 轮询 / SSE / 取消"]
        MOCK["MockBackend\n进程内演示与测试底座"]
        STORE[("HostingStore (runtime.db v3)\nSQLite WAL + 部分唯一索引 + 独占约束 + 双模型列")]
    end

    subgraph PIPE["消息入站、知识召回与个人图谱编排管线"]
        CONNS["ConnectorRegistry\nsimulator / dingtalk / feishu"]
        SCHED["SilenceScheduler & KnowledgeRecall\n路由闸门 + 回复/召回链路 (reply_model)"]
        GRAPH["ContextEngine / GraphCurator\n个人图谱梳理与实体关系抽取 (graph_model)"]
        AUDIT[("Audit (audit.db)\nUNBOUND_CONNECTOR / BOUND_AGENT_NOT_RUNNING\nMA_ACTION_REQUIRED / MA_CONTENT_BLOCKED")]
    end

    UI <--> REST
    WSEVT --> UI
    REST --> MGR
    MGR --> PROBE
    MGR --> STORE
    MGR --> ACP & CLI & MA & MOCK
    MGR -.->|状态/双模型/可观测告警广播| WSEVT
    CONNS --> SCHED
    SCHED -->|resolve_route & reply_model| MGR
    GRAPH -->|graph_model| MGR
    SCHED --> AUDIT
```

### 1.4 文件变更清单（新增 / 修改 / 保持兼容）

#### 后端新增文件

| 文件路径 | 核心职责 |
| :--- | :--- |
| `backend/twinforge/storage/hosting.py` | 实现 `HostingStore(Database)`，封装 `runtime.db` Schema v2 DDL、幂等迁移（含 `v1 -> v2` 表重建与 `workspace.yaml` 平滑迁移）、`agent_configs`（含 MA 非敏感配置列，严禁 Token 明文列）/ `agent_probe_snapshots` / `connector_agent_bindings` 原子事务读写，以及强类型冲突异常类 |
| `backend/twinforge/agents/acp.py` | 实现 `ACPClient` 与 `probe_acp_initialize()`：基于 stdio NDJSON 的 JSON-RPC 2.0 客户端，涵盖 `initialize` 握手探测、常驻进程托管、`session/new`、`session/prompt`、`session/update` 聚合、`session/cancel`、安全拒绝服务端工具权限请求与进程组优雅回收 |
| `backend/twinforge/agents/ma_openapi.py` | 实现 `MAOpenAPIClient`、`MAVerifyResult`、`MAOpenAPIError`、`verify_ma_connection()`、`normalize_ma_base_url()` 与 `resolve_ma_token()`：基于 `httpx.AsyncClient`（零新增三方依赖）封装千问办公 MA OpenAPI 鉴权（仅从服务端环境变量名读取 Token）、只读链接校验（`GET /access`、`GET /agents?workspace_id=...`、`GET /agents/{agent_id}`）、会话创建与复用（`POST /sessions` 202、`POST /sessions/{id}/prompt` 202）、事件轮询（`GET /sessions/{id}/events` cursor 续读）与可选 SSE 流读取（`GET /sessions/{id}/events/stream`）、`action_required` 显式可观测处理与在途轮次取消（`POST /sessions/{id}/cancel`） |
| `backend/twinforge/agents/host.py` | 实现 `AgentHostManager`：统一编排五态状态机、每分身 `asyncio.Lock`、首次链接校验（ACP / CLI / Mock / MA OpenAPI）、编辑/解绑、托管启停（子进程看门狗 + 逻辑运行态与 MA 在途轮次取消）、硬约束 1（含 `switch=True` 原子切换）、硬约束 2（1:N 独占绑定/换绑/路由解析）、启动期脏状态回收与应用关闭全量资源清理 |
| `backend/tests/ma_openapi_stub.py` | 测试专用本地 HTTP 桩服务（基于标准库 `http.server.ThreadingHTTPServer` 绑定 `127.0.0.1:0` 随机空闲端口，零外网与零真实千问办公账号依赖），完整模拟千问办公 MA OpenAPI 路径（`/access`、`/agents`、`/agents/{id}`、`/sessions`、`/sessions/{id}`、`/prompt`、`/events`、`/events/stream`、`/cancel`、`/question-response`、`/turns`）及可控故障注入（鉴权失败、`allowed=false`、已归档、超时、分页游标、`action_required`、`content_blocked`） |
| `backend/tests/test_agent_hosting.py` | 全量自动化测试套件：覆盖本机探测与 ACP/CLI 握手、MA 固定识别/链接校验/失败保持未链接/会话轮询与 SSE/`action_required`/逻辑启停取消、托管回收、硬约束 1 并发与原子切换（含本地 ↔ MA 互切）、硬约束 2 独占绑定与路由状态码、API 409 契约与多工作区隔离 |

#### 后端修改文件

| 文件路径 | 修改要点 |
| :--- | :--- |
| `backend/twinforge/storage/__init__.py` | 导出 `HostingStore` 及 hosting 领域异常；保持 `Database`、`Audit`、`now_ms` 既有行为不变 |
| `backend/twinforge/config.py` | `AgentName` 新增 `"qwenwork-ma"`；`ProtocolType` 扩展为 `acp \| cli \| mock \| ma_openapi`；新增 `CLIMode`（`stream_json_daemon \| oneshot_exec`）、`AgentLifecycleStatus`、`EnvVarName`、`UUIDStr` 与 `AgentLinkInput`（支持 MA 配置字段 `base_url`、`workspace_id`、`remote_agent_id`、`token_env_var` 及无明文凭据校验器，`hide_input_in_errors=True`）；保留既有 `Routing`、`AgentSettings`、`Workspace` 完全兼容 |
| `backend/twinforge/agents/base.py` | 为 `AgentRequest` 增加可选字段 `agent_id: str | None = None`（用于严格定向分发）；为 `AgentResponse` 保留 `action="escalate_to_owner"` 并可选携带非敏感可观测诊断摘要（如 `reason_code` / `metadata`）供 `action_required` 审计 |
| `backend/twinforge/agents/templates.yaml` | 补充 8 类外部本地 Agent 的 `display_name`、`acp_candidates`、`cli_modes`、`env_passthrough_defaults` 声明式元数据 |
| `backend/twinforge/agents/probe.py` | 扩展 `Capability` 模型（新增 `installed`、`display_name`、`supported_protocols`、`supported_cli_modes`、`recommended_protocol`、`recommended_cli_mode`、`acp_command`、`acp_info`、`probed_at_ms`、`token_configured`）；注册 `qwenwork-ma`（`千问办公 MA`）作为固定可配置接入项（不查本机二进制、不发外网请求，始终 `detected`，返回只读 `token_configured` 状态位）；实现二段式 ACP 发现与真实 `initialize` 握手探测、`stream_json_daemon`/`oneshot_exec` 判定、支持按变量名透传环境变量的 `environment(folder, passthrough=...)`；保留 `available` 与 `protocol` 兼容字段 |
| `backend/twinforge/agents/runtime.py` | 扩展 `CLIBackend` 支持自定义 `binary_path`、`command_args`、`workdir`、`env_passthrough`、常驻进程 `start()`/`pid`/`wait_exit()` 托管接口与瞬态 oneshot 子进程集合跟踪；为 `AgentRouter` 增加可选 `host_manager` 依赖：当 `request.agent_id` 指定且存在 `host_manager` 时严格路由至 `host_manager.generate(agent_id, request)` 且**不做静默降级** |
| `backend/twinforge/agents/__init__.py` | 导出 `AgentHostManager`、`ACPClient`、`ACPHandshakeResult`、`MAOpenAPIClient`、`MAVerifyResult`、`MAOpenAPIError` |
| `backend/twinforge/runtime.py` | 初始化 `self.hosting_store = HostingStore(self.folder, ws.workspace_id)` 与 `self.hosting = AgentHostManager(...)`；注入 `AgentRouter` 与 `SilenceScheduler`；在 `start()` 中执行启动回收/初始化引导与探测；在 `stop()` 中先停连接器与调度器再停止并回收所有托管 Agent（含取消 MA 在途轮次与回收本地子进程）；扩展 `health()` 与 `agents()` 响应 |
| `backend/twinforge/silence.py` | 接入 `hosting` 路由解析器；在 `inbound()`（过过滤链后、入静默队列前）及 `_run()`（`generate` 阶段生成前）双点校验连接器绑定与 Agent 运行态，返回/落库 `UNBOUND_CONNECTOR` 或 `BOUND_AGENT_NOT_RUNNING`；将解析出的 `agent_id` 写入 `AgentRequest.agent_id`；在 `generate` 阶段处理 `MA_ACTION_REQUIRED`（`action="escalate_to_owner"`）与 `MA_CONTENT_BLOCKED`，落审计并零外发 |
| `backend/twinforge/api/__init__.py` | 注册结构化异常处理器（返回兼容 `detail` 且带 `code` 及冲突元数据的 JSON）；新增 Agent 探测/校验/链接/启停与双视角连接器绑定 REST API，全面支持 `qwenwork-ma` 与 `ma_openapi` 配置及只读 `token_configured` 标记；扩展 `GET /api/health`、`GET /api/agents`、`GET /api/connectors`；保留 `PUT /api/agents` 向后兼容 |
| `backend/tests/test_dws.py` | 在 `test_unread_to_read_aborts_before_reply` 中补充 1 行前置绑定 `runtime.hosting.bind_connector("dingtalk", "mock")`（详见 5.5 节兼容性说明） |
| `backend/tests/test_api.py` | 将 `GET /api/agents` 与 `POST /api/agents/probe` 的 `items` 长度断言从 `9` 更新为 `10`（因并入固定可配置底座 `qwenwork-ma`，详见 5.5 节） |

#### 前端修改文件

| 文件路径 | 修改要点 |
| :--- | :--- |
| `frontend/src/ui.tsx` | 新增 `ApiError` 类（携带 `status`、`code`、`payload`）；扩展 `Health`、`Connector` 类型并新增 `AgentItem`（含 `ma_openapi` 协议、`token_configured` 与 MA 配置字段）、`ActiveAgentSummary`、`ConnectorBinding`、`HandshakeResult` 类型；`api()` 在非 2xx 时抛出 `ApiError` |
| `frontend/src/Agents.tsx` | 升级为完整 Agent 托管台：顶部运行中 Agent 横幅（含 `MA OpenAPI` 逻辑托管展示与 `action_required` 告警提示）、重新探测按钮、Agent 卡片列表（含固定可配置的「千问办公 MA」卡片及 `Token 已配置/未配置` 只读徽标）、首次链接/编辑弹窗（支持 `ACP` / `CLI` / `MA OpenAPI` 第三种协议选项与实时只读验证）、切换运行中 Agent 确认弹窗、快捷连接器管理弹窗与强制解绑确认弹窗 |
| `frontend/src/Connectors.tsx` | 模拟器顶部增加当前绑定 Agent（含 `千问办公 MA`）与可路由态提示条；平台连接区展示各连接器独占归属 Agent、协议标签（含 `MA OpenAPI`）及运行态，支持分配/换绑/解绑与 `409 CONNECTOR_ALREADY_BOUND` 换绑确认弹窗 |
| `frontend/src/Dashboard.tsx` | 服务状态与流程节点同步展示当前运行中的托管 Agent 及接入协议（含 `MA OpenAPI` 与逻辑托管态）；新增受管连接器状态列表；在 `AuditLog` 中补充 `route` 阶段与 `UNBOUND_CONNECTOR`、`BOUND_AGENT_NOT_RUNNING`、`MA_ACTION_REQUIRED`、`MA_CONTENT_BLOCKED` 原因中文映射 |
| `frontend/src/style.css` | 沿用现有浅色 Design Token 新增运行横幅、Agent 卡片网格、协议标签（含 `MA OpenAPI` `.tag.teal`）、Token 状态胶囊、连接器归属芯片、内联告警条与确认弹窗样式 |

#### v1.2 增量文件清单（实时模型列表与双模型分流）

| 文件路径 | 变更类型 | v1.2 增量职责 |
| :--- | :---: | :--- |
| `backend/twinforge/agents/models.py` | 新增 | 实现三协议 + Mock 实时模型列表探测引擎（`discover_models()`、`ModelOption`、`ModelCatalogResult`、ACP 载荷提取、CLI `agy models` / `codex models_cache.json` / `opencode models` 及其他 CLI 探测、MA `GET /session-modes` + `GET /agents/{id}`、Mock `mock_demo` 与严格基于真实列表的推荐算法） |
| `backend/twinforge/context/curation.py` | 新增 | 实现个人图谱梳理/抽取服务（`GraphCurator` / `curate_graph()`），面向 `context/` 图谱实体、关系与洞察梳理，强制以 `model_role="graph"` 经 `AgentHostManager` 调用当前运行中 Agent 的 `graph_model`，并返回可观测诊断元数据 |
| `backend/twinforge/storage/hosting.py` | 修改 | 演进 `runtime.db` 至 Schema v3：幂等 `ALTER TABLE agent_configs ADD COLUMN` 新增 `reply_model`、`graph_model`、`model_catalog_json` 并回填旧 `model -> reply_model`；新增 `update_models()` 与 `save_model_catalog()` 事务方法 |
| `backend/twinforge/config.py` | 修改 | `AgentLinkInput` 新增 `reply_model`、`graph_model`（保留 `model` 兼容别名并同步）；新增 `AgentModelsUpdateInput`、`ModelRole`、`ModelListSource`、`ModelListStatus` 强类型校验 |
| `backend/twinforge/agents/base.py` | 修改 | `AgentRequest` 扩展 `role`（新增 `"graph_curation"`）、`model_role: ModelRole \| None` 与 `model_override: str`；`AgentResponse` 新增 `model_role` 与 `diagnostics`；`MockBackend` 支持透传与记录每次调用的实际 `model` 与 `model_role` |
| `backend/twinforge/agents/acp.py` | 修改 | 握手/建会话阶段动态提取 `models` / `availableModels` / `configOptions`；运行态按 `(session, effective_model)` 隔离会话并在 `session/prompt`（及可选 `session/set_model`）透传 `effective_model`，记录 `model_used` / `model_role` / `diagnostics` |
| `backend/twinforge/agents/runtime.py` | 修改 | `CLIBackend` 支持按单次请求 `effective_model` 透传 `--model`/`-m`（常驻 `stream_json_daemon` 主 worker 跑 `reply_model`，跨模型请求走受跟踪 `oneshot_exec` 且 `reply_model` 变更时受控 `rotate()`） |
| `backend/twinforge/agents/ma_openapi.py` | 修改 | 新增 `fetch_ma_session_modes()` 调用 `GET /session-modes` 与 `GET /agents/{id}` 真实拉取会话模式（零 Token 泄露）；`MAOpenAPIClient` 按 `(session, effective_model)` 隔离远端会话并在 `POST /sessions` 传入 `model: {"mode": effective_model}`，支持热更新运行态双模型 |
| `backend/twinforge/agents/host.py` | 修改 | 集成实时模型列表内存缓存与 `get_models(aid, refresh=False)`；`link()` 校验成功后自动实时拉取模型列表并返回 `model_catalog`；新增 `update_models(aid, reply_model, graph_model)` 支持 `linked_stopped`/`running`/`error` 即时落库并同步运行态；新增 `generate_for_role(role, request)` 双模型分流与 `_last_invocations` 诊断记录 |
| `backend/twinforge/agents/templates.yaml` | 修改 | 为各本地 Agent 补充声明式模型探测元信息（`models_command` / `models_parser` / `local_models_cache`），不包含任何静态模型名称列表 |
| `backend/twinforge/silence.py` & `backend/twinforge/runtime.py` | 修改 | `SilenceScheduler._run()` 显式标注 `model_role="reply"`；`Runtime` 暴露 `recall_knowledge()`（`model_role="recall"` → `reply_model`）与 `curate_graph()`（`model_role="graph"` → `graph_model`） |
| `backend/twinforge/api/__init__.py` | 修改 | 新增 `GET /api/agents/{agent_id}`、`GET /api/agents/{agent_id}/models`、`PATCH /api/agents/{agent_id}/models`、`POST /api/knowledge/recall`、`POST /api/context/curate`；扩展 `GET /api/agents`、`POST/PUT /api/agents/{agent_id}/link` 与 `/ws/events`（`agent_models_updated`） |
| `backend/tests/ma_openapi_stub.py` & `backend/tests/test_agent_hosting.py` | 修改 | 桩服务扩展 `GET /session-modes` 与 `POST /sessions` `model.mode` 录制；新增 v1.2 测试套件 T33–T42 |
| `frontend/src/ui.tsx`、`Agents.tsx`、`Dashboard.tsx`、`style.css` | 修改 | 新增双模型类型与组件：链接弹窗与独立「配置双模型」弹窗（来源/状态徽标、刷新按钮、旗舰/快速便宜提示、实时下拉 + 手动输入诚实兜底）、卡片与运行横幅双模型标签展示 |

---

## 2. SQLite 数据模型与唯一性约束（DDL + 迁移逻辑）

### 2.1 数据库位置与连接属性

- 路径：`<workspace_dir>/runtime.db`（权限 `0600`，复用 `backend/twinforge/storage/__init__.py` 的 `Database` 基类）。
- 强制开启：`PRAGMA journal_mode=WAL`、`PRAGMA foreign_keys=ON`、`timeout=10`。
- 所有写操作使用 `connect(write=True)`（`BEGIN IMMEDIATE`），防止并发读写升级死锁并保证检查-写入原子性。
- `HostingStore` 内部持有实例级 `threading.RLock`，配合 `AgentHostManager` 的每分身 `asyncio.Lock` 保护同步与异步调用边界。

### 2.2 完整 DDL（Schema Version 3，兼容 v1 / v2 增量演进）

> **v1.2 增量说明**：对齐仓库现有持久化表 **`agent_configs`**（不存在单独的 `agent_instances` 表）。Schema v3 在 v2 表结构基础上通过**幂等 `ALTER TABLE`** 新增 `reply_model`、`graph_model` 与 `model_catalog_json` 三列；原 `model` 列保留作向后兼容镜像（写入时同步等于 `reply_model`）。

```sql
-- ============================================================
-- runtime.db (Schema v3)
-- 每个工作区独立实例，所有业务表仍显式带 twin_id 以保持不变量自完备
-- 安全红线：agent_configs 严禁定义任何 token / api_key / secret 明文列
-- ============================================================

CREATE TABLE IF NOT EXISTS hosting_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- 1. Agent 链接配置与托管运行态表（覆盖本地 ACP/CLI、内置 Mock 与远端 MA OpenAPI）
CREATE TABLE IF NOT EXISTS agent_configs (
    twin_id              TEXT NOT NULL DEFAULT 'default',
    agent_id             TEXT NOT NULL,
    status               TEXT NOT NULL
                         CHECK (status IN (
                             'uninstalled',
                             'detected',
                             'linked_stopped',
                             'running',
                             'error'
                         )),
    protocol             TEXT
                         CHECK (protocol IS NULL OR protocol IN ('acp', 'cli', 'mock', 'ma_openapi')),
    cli_mode             TEXT
                         CHECK (cli_mode IS NULL OR cli_mode IN ('stream_json_daemon', 'oneshot_exec')),
    binary_path          TEXT NOT NULL DEFAULT '',
    command_args_json    TEXT NOT NULL DEFAULT '[]',
    model                TEXT NOT NULL DEFAULT '',       -- 向后兼容镜像列（v1.2 同步写入 reply_model）
    reply_model          TEXT NOT NULL DEFAULT '',       -- [v1.2] 消息回复生成与知识召回处理模型（建议旗舰模型）
    graph_model          TEXT NOT NULL DEFAULT '',       -- [v1.2] 个人图谱梳理模型（建议最快速和便宜的模型）
    model_catalog_json   TEXT NOT NULL DEFAULT '{}',     -- [v1.2] 最近一次真实模型探测的非敏感观测快照（非静态硬编码）
    reasoning_effort     TEXT NOT NULL DEFAULT '',
    workdir              TEXT NOT NULL DEFAULT '',
    env_passthrough_json TEXT NOT NULL DEFAULT '[]',
    -- 千问办公 MA OpenAPI 专用配置列（严禁新增明文 token 列，仅存环境变量名）
    ma_base_url          TEXT NOT NULL DEFAULT '',
    ma_workspace_id      TEXT NOT NULL DEFAULT '',
    ma_remote_agent_id   TEXT NOT NULL DEFAULT '',
    ma_token_env_var     TEXT NOT NULL DEFAULT '',
    ma_meta_json         TEXT NOT NULL DEFAULT '{}',
    max_turns            INTEGER NOT NULL DEFAULT 25
                         CHECK (max_turns >= 1 AND max_turns <= 500),
    timeout_sec          REAL NOT NULL DEFAULT 45.0
                         CHECK (timeout_sec > 0 AND timeout_sec <= 600),
    hosted_mode          TEXT
                         CHECK (hosted_mode IS NULL OR hosted_mode IN ('subprocess', 'logical', 'in_process')),
    pid                  INTEGER,
    started_at_ms        INTEGER,
    linked_at            INTEGER,              -- Unix epoch milliseconds
    last_probe_at        INTEGER,              -- Unix epoch milliseconds
    last_error           TEXT NOT NULL DEFAULT '',
    acp_meta_json        TEXT NOT NULL DEFAULT '{}',
    updated_at_ms        INTEGER NOT NULL,
    PRIMARY KEY (twin_id, agent_id),
    -- 业务完整性约束：running / linked_stopped 必须已完成链接且具备协议
    CHECK (
        status NOT IN ('linked_stopped', 'running')
        OR (linked_at IS NOT NULL AND protocol IS NOT NULL)
    ),
    -- 仅 CLI 协议必须且允许指定 cli_mode
    CHECK (
        protocol IS NULL
        OR (protocol = 'cli' AND cli_mode IS NOT NULL)
        OR (protocol != 'cli' AND cli_mode IS NULL)
    ),
    -- MA OpenAPI 协议必须配置非空 base_url / workspace_id / remote_agent_id / token_env_var
    CHECK (
        protocol IS NULL
        OR protocol != 'ma_openapi'
        OR (
            ma_base_url != ''
            AND ma_workspace_id != ''
            AND ma_remote_agent_id != ''
            AND ma_token_env_var != ''
        )
    )
);

-- [硬约束 1 - 数据库层] 每个 twin_id 同一时刻最多只能有 1 条 status='running' 记录（本地与 MA 共享单活槽位）
CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_configs_one_running_per_twin
    ON agent_configs(twin_id)
    WHERE status = 'running';

CREATE INDEX IF NOT EXISTS idx_agent_configs_twin_status
    ON agent_configs(twin_id, status);

-- 2. 最近一次探测快照表（支持控制台秒开与离线回显）
CREATE TABLE IF NOT EXISTS agent_probe_snapshots (
    twin_id                  TEXT NOT NULL DEFAULT 'default',
    agent_id                 TEXT NOT NULL,
    binary                   TEXT NOT NULL,
    display_name             TEXT NOT NULL,
    installed                INTEGER NOT NULL DEFAULT 0 CHECK (installed IN (0, 1)),
    binary_path              TEXT,
    version                  TEXT NOT NULL DEFAULT '',
    supported_protocols_json TEXT NOT NULL DEFAULT '[]',
    supported_cli_modes_json TEXT NOT NULL DEFAULT '[]',
    recommended_protocol     TEXT,
    recommended_cli_mode     TEXT,
    acp_command_json         TEXT NOT NULL DEFAULT '[]',
    acp_info_json            TEXT NOT NULL DEFAULT '{}',
    supports_json            INTEGER NOT NULL DEFAULT 0 CHECK (supports_json IN (0, 1)),
    supports_sandbox         INTEGER NOT NULL DEFAULT 0 CHECK (supports_sandbox IN (0, 1)),
    reason                   TEXT NOT NULL DEFAULT '',
    probed_at_ms             INTEGER NOT NULL,
    PRIMARY KEY (twin_id, agent_id)
);

-- 3. 连接器与 Agent 的 1:N 独占绑定表
CREATE TABLE IF NOT EXISTS connector_agent_bindings (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    twin_id       TEXT NOT NULL DEFAULT 'default',
    connector_id  TEXT NOT NULL,
    agent_id      TEXT NOT NULL,
    bound_at_ms   INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    -- [硬约束 2 - 数据库层] 每个连接器在单个分身内至多被 1 个 Agent 管理
    UNIQUE (twin_id, connector_id),
    -- 引用完整性：只能绑定已写入 agent_configs 的 Agent，且存在绑定时禁止直接删行
    FOREIGN KEY (twin_id, agent_id)
        REFERENCES agent_configs(twin_id, agent_id)
        ON DELETE RESTRICT
);

-- 加速按 Agent 视角反查其管理的连接器列表（1:N）
CREATE INDEX IF NOT EXISTS idx_connector_bindings_twin_agent
    ON connector_agent_bindings(twin_id, agent_id);
```

### 2.3 字段映射与隐私边界

| 表字段 | API 字段映射 | 业务语义 | 安全红线 |
| :--- | :--- | :--- | :--- |
| `env_passthrough_json` | `env_passthrough` | JSON 字符串数组，如 `["OPENAI_API_KEY", "HTTP_PROXY"]` | **仅存储环境变量名**（正则 `^[A-Z_][A-Z0-9_]{0,63}$`），严禁存储 `KEY=VALUE` 或任何密钥明文 |
| `command_args_json` | `command_args` | 附加启动参数 JSON 数组 | 逐项执行 `redact(arg) == arg` 与敏感标志拦截，拒绝 `--token`、`--api-key`、`sk-...` 等 |
| `model` / `reasoning_effort` | `model` / `reasoning_effort` | 历史单模型兼容镜像列与思考强度（v1.2 写入 `reply_model` 时自动同步 `model = reply_model`） | 沿用 `config.py` `Param` 正则与 `redact()` 校验 |
| `reply_model` | `reply_model` | **[v1.2]** 消息回复生成与知识召回处理模型 ID（或 MA `mode`），建议选择旗舰模型 | 遵循 `Param` 正则（`^[a-zA-Z0-9][a-zA-Z0-9._:/@+-]{0,119}$\|^$`）、`redact(val) == val` 及非明文 Token 校验 |
| `graph_model` | `graph_model` | **[v1.2]** 个人图谱梳理模型 ID（或 MA `mode`），建议选择最快速和便宜的模型 | 同上，严禁写入密钥或环境变量值 |
| `model_catalog_json` | `model_catalog` | **[v1.2]** 最近一次真实探测的模型列表非敏感摘要快照（含 `available_models`、`model_list_source`、`model_list_status`、`model_list_message`、`fetched_at`、`recommended_reply_model`、`recommended_graph_model`） | 仅记录真实探测结果（从未探测时为空对象 `{}`），严禁写入静态猜测模型或 Token/凭据；文本字段入库前均经 `redact()` 脱敏 |
| `workdir` | `workdir` | 本地 Agent 工作目录绝对路径；为空时运行于隔离沙箱目录 `<workspace>/runtime/<agent_id>/im_reply` | 禁止包含密钥片段；配置时必须存在且为目录 |
| `ma_base_url` | `base_url` | 千问办公 MA OpenAPI 基础地址，默认 `https://managed-agent.qwenwork.cn/v1/managed-agent` | 仅允许 `https://`（及本地测试桩回环 `http://127.0.0.1` / `http://localhost` / `http://[::1]`）；禁止内嵌 `userinfo`、查询参数或 fragment；须满足 `redact(url) == url` |
| `ma_workspace_id` | `workspace_id` | 千问办公 MA 目标工作空间 UUID | 严格校验 UUID 格式（非 TwinForge 本地 `twin_id`） |
| `ma_remote_agent_id` | `remote_agent_id` | 千问办公 MA 远端 Agent UUID | 严格校验 UUID 格式 |
| `ma_token_env_var` | `token_env_var` | 服务端承载 MA Token 的环境变量名称，例如 `MA_WORKSPACE_TOKEN` | **仅存储环境变量名**（`EnvVarName` 正则 `^[A-Z_][A-Z0-9_]{0,63}$`）；**严禁建明文 token 列，严禁接受 `KEY=VALUE` 或 Token 原值**；API 仅返回实时计算的只读布尔位 `token_configured`，绝不回显密钥值 |
| `ma_meta_json` | `ma_info` | 校验通过后缓存的远端非敏感元信息（如远端 Agent 名称、`version`、`agent_version_id`、`model_mode`、`access_allowed`、最近可观测 `action_required` 摘要） | 严禁写入任何 Token、原始请求头或未脱敏会话正文 |
| `last_error` | `last_error` | 最近一次握手/校验/启动/退出错误摘要 | 落库前强制执行 `redact(msg)[:400]`，防止子进程 stderr 或 HTTP 错误体泄露环境变量或凭据 |

### 2.4 版本迁移与平滑升级逻辑

`HostingStore.__init__` 与 `bootstrap_from_workspace(ws)` 执行以下幂等步骤：

1. **Schema 版本检查与增量迁移（`PRAGMA user_version`）**：
   - `user_version == 0`（全新工作区）：在单一 `BEGIN IMMEDIATE` 事务内直接建 v3 Schema（即包含 `reply_model`、`graph_model`、`model_catalog_json` 列）并将 `PRAGMA user_version` 置为 `3`。
   - `user_version == 1`（由 v1.0 升级至 v1.1 → v1.2）：依次执行 `_migrate_v2` 与 `_migrate_v3`。由于 SQLite 不支持 `ALTER TABLE ... MODIFY CHECK`，`_migrate_v2` 采用**安全表重建迁移**：
     1. 在事务外先设置 `PRAGMA foreign_keys = OFF`（SQLite 仅允许在事务外切换该标志），避免外键 `connector_agent_bindings` 阻塞重建 `agent_configs`。
     2. 开启 `BEGIN IMMEDIATE` 事务：创建新表 `agent_configs_v2`（含 v2 `protocol` CHECK 与 `ma_base_url` / `ma_workspace_id` / `ma_remote_agent_id` / `ma_token_env_var` / `ma_meta_json` 列，均默认空串 / `'{}'`）→ 将原 `agent_configs` 全部行按列无损拷贝至 `agent_configs_v2` → `DROP TABLE agent_configs` → `ALTER TABLE agent_configs_v2 RENAME TO agent_configs` → 重建 `uq_agent_configs_one_running_per_twin` 与 `idx_agent_configs_twin_status`。
     3. 继续顺序执行 `_migrate_v3`。
   - `user_version == 2`（由 v1.1 升级至 v1.2，`_migrate_v3` **幂等 `ALTER TABLE` 迁移**）：
     1. 读取 `PRAGMA table_info(agent_configs)` 获取已有列名集合 `existing`，逐列判断是否缺失，确保重复运行完全幂等、不因 `duplicate column name` 报错：
        - 若 `"reply_model" not in existing`：`ALTER TABLE agent_configs ADD COLUMN reply_model TEXT NOT NULL DEFAULT ''`
        - 若 `"graph_model" not in existing`：`ALTER TABLE agent_configs ADD COLUMN graph_model TEXT NOT NULL DEFAULT ''`
        - 若 `"model_catalog_json" not in existing`：`ALTER TABLE agent_configs ADD COLUMN model_catalog_json TEXT NOT NULL DEFAULT '{}'`
     2. 存量单模型平滑回填：`UPDATE agent_configs SET reply_model = model WHERE reply_model = '' AND model != ''`（保留原有 `model` 不变；`graph_model` 留空等待用户配置或默认透传，绝不写入任何猜测模型 ID）。
     3. 执行 `PRAGMA foreign_key_check` 确认无悬空引用，写入 `PRAGMA user_version = 3` 并提交事务，随后恢复 `PRAGMA foreign_keys = ON`。
   - **缓存与持久化边界说明（v1.2）**：
     - 实时探测结果在运行期优先缓存在 `AgentHostManager._model_catalog_cache`（内存 TTL 默认 `300s`，按 `(agent_id, cache_fingerprint)` 索引；`link` / `probe` / `unlink` / `refresh=true` 立即失效）。
     - `agent_configs.model_catalog_json` 仅作为最近一次真实探测的**只读观测快照**，用于 `GET /api/agents` / `GET /api/agents/{agent_id}` 列表页首屏快速回显最近状态与来源；调用 `GET /api/agents/{agent_id}/models` 时，若内存缓存未命中（如进程重启后）或 TTL 过期或传 `?refresh=true`，均触发实时重新探测并刷新内存缓存与 `model_catalog_json`。
   - 后续版本升级继续按 `MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]]` 顺序递增执行；若 `user_version > max(MIGRATIONS)` 则快速失败拒绝降级损坏数据。
2. **Phase 1 `workspace.yaml` 首次迁移引导（仅当 `hosting_meta['bootstrapped'] != '1'`）**：
   - **场景 A（全新默认工作区，`ws.agents.primary == "mock"`）**：
     - 在 `agent_configs` 插入 `mock`：`status='linked_stopped'`、`protocol='mock'`、`hosted_mode='in_process'`、`linked_at=now_ms()`。
     - 在 `connector_agent_bindings` 写入默认演示绑定：`simulator -> mock`（确保控制台本地模拟器与现有测试开箱即用）。
     - 若 `ws.dingtalk.enabled == True`（旧配置已启用钉钉），自动绑定 `dingtalk -> mock`；若为 `False`（默认未启用），保持 `dingtalk` **未绑定**，避免首次配置真实 Agent 时触发多余的换绑冲突。`feishu` 同理。
     - 写入 `hosting_meta['bootstrap_autostart_agent'] = 'mock'`，供 `Runtime.start()` 首次启动时将 `mock` 置为 `running`。
   - **场景 B（旧工作区升级，`ws.agents.primary != "mock"`）**：
     - 读取 `ws.agents.primary` 及 `ws.agents.profiles.get(primary)`，迁移为 `agent_configs` 中的已链接记录（`status='linked_stopped'`、`protocol='cli'`、`cli_mode='stream_json_daemon'` 若为 `agy` 且未强制 `oneshot_exec`，否则 `'oneshot_exec'`、`model`/`reasoning_effort`/`max_turns`/`timeout_sec` 照搬、`linked_at=now_ms()`）。
     - 同步将 `simulator` 及所有 `enabled=True` 的连接器绑定至该 `primary` Agent，保障升级不丢归属关系。
     - 不在无交互情况下盲目拉起外部 CLI 子进程，保留 `linked_stopped` 待用户在控制台确认启动或切换为 ACP。
   - 提交 `hosting_meta['bootstrapped'] = '1'`。
3. **守护进程重启后的脏 `running` 态回收（`reconcile_on_startup`）**：
   - 每次 `Runtime.start()` 启动时，当前进程内不存在前一次进程拉起的子进程句柄或远端会话客户端实例。
   - 查询 `agent_configs` 中 `twin_id = ? AND status = 'running'`：
     - 若该记录为 `protocol == 'mock'`：标记需在本次启动重新激活进程内 `mock` 运行态（先清 `pid=NULL`，再走 `start("mock")`）。
     - 若该记录为外部 Agent（`acp`、`cli` 或 `ma_openapi`）：统一重置为 `status='linked_stopped'`、`pid=NULL`、`started_at_ms=NULL`、`last_error='服务重启后已回收上次托管会话，请重新启动'`，确保数据库状态与真实运行态一致、不残留孤儿 PID 且不未经确认自动恢复云端 MA 会话。
   - 若消费了 `hosting_meta['bootstrap_autostart_agent']`（仅首次引导有效），执行自动启动 `mock` 后清除该键，确保用户后续手动停止 `mock` 并在重启服务后，不会违背用户意愿被重新拉起。

---

## 3. Agent 探测、ACP/CLI 协议握手与千问办公 MA OpenAPI 接入细则

### 3.1 8 + 1 + 1 Agent 目录与协议能力矩阵

| Canonical `agent_id` | 可执行文件名 / 接入形态 | 展示名 | ACP 探测候选命令 | CLI `stream_json_daemon` 判定 | CLI `oneshot_exec` / 远程接入说明 | 默认可透传环境变量名白名单 / Token 变量名 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `agy` | `agy` | `agy` | `["acp", "--stdio", "--sandbox"]`（按 `acp --help` 裁剪） | `--help` 同时含 `--input-format` 与 `stream-json` | `agy --mode plan --sandbox --disable-slash-commands --no-server --output-format json --print` | `["GEMINI_API_KEY"]` |
| `codex` | `codex` | `Codex` | 若 `--help` 含 `acp` 子命令则 `["acp"]`，若含 `--acp` 则 `["--acp"]` | 否（默认仅 `oneshot_exec`） | `codex exec --json --sandbox read-only --skip-git-repo-check --ephemeral -c approval_policy="never" -` | `["OPENAI_API_KEY", "CODEX_API_KEY"]` |
| `claude-code` | `claude` | `Claude Code` | 若 `--help` 含 `acp` 或 `--acp` 则探测 | `--help` 同时含 `--input-format`、`--output-format` 与 `stream-json` | `claude -p --output-format json --tools "" --strict-mcp-config --no-session-persistence` | `["ANTHROPIC_API_KEY"]` |
| `opencode` | `opencode` | `OpenCode` | `["acp"]`（若 `--help` 含 `acp` 子命令） | 否 | `opencode run --format json` | `["OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"]` |
| `hermes` | `hermes` | `Hermes` | 若 `--help` 含 `acp` 或 `--acp` 则探测 | 否 | `hermes chat -q "{prompt}"` | `["OPENAI_API_KEY", "ANTHROPIC_API_KEY"]` |
| `dsh` | `dsh` | `dsh` | 若 `--help` 含 `acp` 或 `--acp` 则探测 | 否 | `dsh -p "{prompt}"` | `[]` |
| `codebuddy` | `codebuddy` | `CodeBuddy` | 若 `--help` 含 `acp` 或 `--acp` 则探测 | 否 | `codebuddy -p --output-format json` | `[]` |
| `qoder` | `qoder` | `Qoder` | 若 `--help` 含 `acp` 或 `--acp` 则探测 | 否 | `qoder -p "{prompt}"` | `[]` |
| `mock` | `内置` | `Mock` | 不适用 | 不适用 | 进程内 `MockBackend`（`protocol="mock"`） | `[]` |
| `qwenwork-ma` | `云端 OpenAPI` | `千问办公 MA` | 不适用 | 不适用 | 远端 HTTPS OpenAPI 托管会话（`protocol="ma_openapi"`；固定出现为可配置项，始终 `detected` 直到首次链接成功） | 默认 `token_env_var`: `"MA_WORKSPACE_TOKEN"`（仅存变量名） |

> **关键测试隔离红线**：
> 1. `CapabilityProbe` 解析本地可执行文件时**必须仅使用 `shutil.which(binary)`**（读取当前进程 `PATH`），绝不可绕过 `PATH` 硬编码扫描系统目录（除非该 Agent 已持久化了用户显式指定的 `binary_path`）。这保证了 `backend/tests/conftest.py` 中 `monkeypatch.setenv("PATH", str(tmp_path))` 的沙箱隔离完全有效。
> 2. `qwenwork-ma` 在被动探测阶段（`CapabilityProbe.run()` / `POST /api/agents/probe`）**绝不查找本机二进制，也绝不发起任何真实外网 HTTP 请求**；仅产出固定可配置能力项并按服务端环境计算只读布尔位 `token_configured`。

### 3.2 二段式本地探测流程与 MA 固定接入项

对 8 类本地外部 Agent 并行执行探测（`asyncio.gather`），并固定合并 `mock` 与 `qwenwork-ma` 共 10 项；单本地 Agent 总耗时受严格超时上限约束：

1. **可执行文件定位**：
   - 优先使用 `agent_configs` 中已持久化的 `binary_path`（仅当其存在且可执行）；否则调用 `shutil.which(binary)`。
   - 未找到：返回 `installed=False`、`available=False`、`supported_protocols=[]`、`supported_cli_modes=[]`、`recommended_protocol=None`、`reason="未安装"`。
2. **基础探测（并发，单命令超时 `4.0s`）**：
   - `[exe, "--version"]` 与 `[exe, "--help"]`，运行在独立探针目录 `<workspace>/runtime/<agent_id>/probe/`，设置 `start_new_session=True`、`stdin=DEVNULL`、受控最小环境变量（仅透传 `PATH`/`LANG`/`LC_ALL`/`HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY`/`SSL_CERT_FILE` 及隔离 `HOME`/`CODEX_HOME`/`XDG_CONFIG_HOME`/`CLAUDE_CONFIG_DIR`/`HERMES_HOME`）。
   - 解析版本号：`re.search(r"\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z.-]+)?", version_output)`。
   - 若 `--version` 返回码非 0 且无法解析输出，标记 `installed=True`、`available=False`、`reason="版本探测失败"`，不再继续握手。
3. **CLI 协议判定**：
   - 检测 `stream_json_daemon`：
     - `agy`：`"--input-format" in help_text and "stream-json" in help_text`（同时兼容现有测试中简化 `--help` 仅输出 `"--input-format stream-json"` 的桩脚本）。
     - `claude-code`：`"--input-format" in help_text and "--output-format" in help_text and "stream-json" in help_text`。
   - 检测 `oneshot_exec`：`--version` 成功即具备 `oneshot_exec` 基础能力。
   - 汇总 `supported_cli_modes`（有序去重，优先 `stream_json_daemon`，其次 `oneshot_exec`）。若非空，则 `"cli"` 加入 `supported_protocols`。
4. **ACP 协议候选发现与真实握手探测**：
   - **静态候选判定**：
     - 规则 A（子命令模式）：`help_text` 中存在独立子命令 `acp`（正则 `(?m)^\s+acp(?:\s|$)` 或 `\bacp\b` 搭配 `Agent Client Protocol` / `Available subcommands` / `Commands` 段）。命中后执行 `[exe, "acp", "--help"]`（超时 `3.0s`），按输出决定是否追加 `--stdio`（若帮助中存在 `--stdio`）及 `--sandbox`（若帮助中存在 `--sandbox`）。
     - 规则 B（标志位模式）：若未命中子命令但 `help_text` 含 `--acp`（正则 `(?:^|\s)--acp(?:\s|,|=|$)`），候选命令为 `[exe, "--acp"]`。
     - 若均未命中：跳过 ACP 握手（不会误启动交互式 TUI 导致卡死）。
   - **真实 JSON-RPC `initialize` 握手探测**（超时 `5.0s`）：
     - 启动候选命令子进程（`stdin=PIPE, stdout=PIPE, stderr=PIPE, start_new_session=True`）。
     - 写入单行 NDJSON 并 `flush`：
       ```json
       {"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":1,"clientCapabilities":{},"clientInfo":{"name":"twinforge","version":"1.7.0"}}}
       ```
     - 异步逐行读取 `stdout`（单行上限 `1 MiB`，跳过最多 64 行非 JSON 启动横幅），匹配 `jsonrpc == "2.0"` 且 `id == 1`（或单响应帧含 `result`/`error`）：
       - 命中且存在 `result` 对象、无 `error` 字段、且包含 `protocolVersion` 或 `agentCapabilities` 或 `agentInfo`：判定 **ACP 可用**，将 `"acp"` 置于 `supported_protocols` 首位，并记录 `acp_command`、`acp_info`（`protocol_version`、`agent_info`、`agent_capabilities`、`auth_methods`、`latency_ms`）。
       - 超时、进程退出或返回 JSON-RPC `error`：判定 ACP 不可用，记录降级原因到 `acp_info.error`，保留已探测到的 CLI 能力。
5. **协议推荐优先级与兼容字段计算**：
   - `recommended_protocol`：`"acp"`（若 ACP 握手通过）> `"cli"`（若 CLI 可用）> `"ma_openapi"`（仅 `qwenwork-ma`）> `"mock"`（仅 `mock` 底座）> `None`。
   - `recommended_cli_mode`：`"stream_json_daemon"`（若支持）> `"oneshot_exec"`（若支持）> `None`。
   - 兼容 Phase 1 字段 `protocol`：若推荐 `"acp"` 则为 `"acp"`；若推荐 `"cli"` 则为 `recommended_cli_mode`（即 `"stream_json_daemon"` 或 `"oneshot_exec"`）；`ma_openapi` 为 `"ma_openapi"`；`mock` 为 `"in_process"`。
   - `available`：`bool(supported_protocols)`（`mock` 与 `qwenwork-ma` 恒为 `True`）。
6. **`qwenwork-ma` 固定可配置接入项产出**：
   - `CapabilityProbe.run()` 固定附加一项：`id="qwenwork-ma"`、`display_name="千问办公 MA"`、`binary="云端 OpenAPI"`、`path=None`、`installed=True`、`supported_protocols=["ma_openapi"]`、`supported_cli_modes=[]`、`recommended_protocol="ma_openapi"`、`protocol="ma_openapi"`、`available=True`。
   - 其初始生命周期状态恒为 **`detected`**（即使环境变量中尚未配置 Token 也保持 `detected`，永远不退回 `uninstalled`，也不会未经链接校验就伪造为 `linked_stopped`）。
   - 计算只读 `token_configured`：优先取 `agent_configs` 中已保存的 `ma_token_env_var`（未链接时默认检查 `"MA_WORKSPACE_TOKEN"`），返回 `bool(os.environ.get(env_var, "").strip())`。该布尔值仅供 UI 展示「已配置 / 未配置」，绝不返回或落盘 Token 原值。

### 3.3 防挂起与零孤儿进程清理规范

所有探测子进程与握手子进程**必须**遵守以下统一资源回收协议（封装于 `probe.py` / `acp.py` 的 `try ... finally` 中）：

```python
# 1. 创建子进程时强制新进程组（POSIX）
proc = await asyncio.create_subprocess_exec(
    *argv,
    env=env,
    cwd=cwd,
    stdin=stdin_mode,
    stdout=asyncio.subprocess.PIPE,
    stderr=stderr_mode,
    start_new_session=True,
    limit=2**20,
)

# 2. 退出清理顺序（即使遭遇 TimeoutError 或 CancelledError 也必须完成回收）
# Step A: 若 stdin 为 PIPE，先关闭 stdin 发送 EOF，等待最多 1.0s 优雅自退
# Step B: 若仍未退出，向整个进程组发送 SIGTERM (os.killpg(proc.pid, signal.SIGTERM))，等待 2.0s
# Step C: 若仍未退出，向整个进程组发送 SIGKILL (os.killpg(proc.pid, signal.SIGKILL))，并 await proc.wait()
# Step D: 捕获 ProcessLookupError 后仍调用 await proc.wait() 防止僵尸进程
```

- **stderr 防死锁**：探测/握手阶段若使用 `stderr=PIPE`，必须并发读取并截断（最多保留尾部 `8 KiB` 供错误诊断），绝不允许在未排空 `stderr` 的情况下阻塞等待进程退出；常驻托管进程可附加独立轻量 `stderr` 环形缓冲读取协程（仅保留最近 20 行脱敏诊断文本）。

### 3.4 ACP 运行时对话协议（`ACPClient`）

当托管 Agent 以 `protocol="acp"` 运行时，`ACPClient` 维护单一常驻子进程并实现如下 JSON-RPC 2.0 交互：

1. **启动握手**：进程拉起后立即执行 `initialize`（超时 `8.0s`），校验 `result` 并缓存 `agentCapabilities`；**[v1.2]** 同时从 `initialize` 返回载荷中提取可选模型字段（`models` / `availableModels` / `configOptions`）缓存供模型目录探测复用。
2. **会话管理**：按 `(request.session, effective_model)`（会话哈希 + 本次生效模型，v1.2 防止回复模型与图谱模型混用同一会话上下文）复用 `acp_session_id`；当会话或模型变更或达到 `max_turns` 上限时，若 `sessionCapabilities.close` 可用则发送 `session/close`，随后调用 `session/new`：
   ```json
   {"jsonrpc":"2.0","id":2,"method":"session/new","params":{"cwd":"/path/to/workdir","mcpServers":[]}}
   ```
   从 `result.sessionId` 读取会话 ID（**[v1.2]** 若 `session/new` 响应携带 `models` / `availableModels` / `configOptions`，同步提取缓存）。若 `effective_model` 非空且服务端能力支持 `session/set_model` 或 `session/set_config_option`（模型维度），建会话后立即调用对应方法设置该会话模型（若服务端返回 `-32601` 则优雅忽略，继续在 `session/prompt` 透传）。
3. **单轮推理**：发送 `session/prompt`（**[v1.2]** 当 `effective_model` 非空时透传 `"model": "<effective_model>"`）：
   ```json
   {
     "jsonrpc":"2.0",
     "id":3,
     "method":"session/prompt",
     "params":{
       "sessionId":"<acp_session_id>",
       "model":"<effective_model>",
       "prompt":[{"type":"text","text":"<request.prompt()>"}]
     }
   }
   ```
   （当 `effective_model` 为空字符串时省略 `"model"` 键，沿用服务端默认模型。）
4. **流式通知聚合与权限安全拦截**：
   - 循环读取 NDJSON 行直至收到 `id == 3` 的响应帧（受 `settings.timeout_sec` 控制）：
     - 通知 `method == "session/update"`：提取 `params.update` 中 `sessionUpdate == "agent_message_chunk"`（或兼容字段 `type == "agent_message_chunk"`）的文本块 `content.text` 追加至缓冲。
     - **服务端反调请求拦截（防挂起 + 最小权限）**：
       - 若收到带 `id` 的 `session/request_permission` 请求：在 `tool_policy == "none"` 下立即回复取消决策 `{"jsonrpc":"2.0","id":req_id,"result":{"outcome":{"outcome":"cancelled"}}}`，防止服务端无限阻塞等待交互授权，同时守住代回只读安全红线。
       - 若收到任何其他未声明能力的服务端请求（如 `fs/write_text_file`、`terminal/create`）：立即回复 JSON-RPC 错误 `{"jsonrpc":"2.0","id":req_id,"error":{"code":-32601,"message":"Method not supported by TwinForge host"}}`。
   - 收到 `id == 3` 的 `result` 后，将聚合文本按现有 `decode()` 逻辑解析为结构化 `AgentResponse` JSON（兼容纯 JSON 或 ```json 代码块）。
   - 超时发生时：发送通知 `{"jsonrpc":"2.0","method":"session/cancel","params":{"sessionId":"<acp_session_id>"}}`，若 `2.0s` 内未收尾则重置子进程（触发看门狗或受控重启）并向上抛出 `TimeoutError`。

### 3.5 首次链接与编辑时的协议握手校验

调用 `POST /api/agents/{agent_id}/verify`、`POST /api/agents/{agent_id}/link` 或 `PUT /api/agents/{agent_id}/link` 时执行以下确定性校验：

1. **入参合法性与安全校验**：
   - `protocol` 与 `agent_id` 兼容性校验：`qwenwork-ma` 仅允许 `protocol="ma_openapi"`，`mock` 仅允许 `protocol="mock"`，其余 8 类本地 Agent 仅允许 `protocol in ("acp", "cli")`；不匹配直接返回 `400 UNSUPPORTED_PROTOCOL`。
   - **本地协议（`acp` / `cli`）专属校验**：
     - `command_args`：每项禁止含敏感凭据（`redact(a) != a`），禁止传入危险标志（`{"-c", "--continue", "--remote-control", "--dangerously-skip-permissions"}`）。
     - `env_passthrough`：每项必须匹配 `^[A-Z_][A-Z0-9_]{0,63}$`（仅变量名，禁止值）。
     - `workdir`：若非空，必须为已存在的真实目录（`Path(workdir).expanduser().resolve().is_dir()`）；为空时默认使用隔离目录 `<workspace_dir>/runtime/<agent_id>/im_reply`。
     - `binary_path`：若显式提供则验证文件存在且具备可执行权限（`os.access(p, os.X_OK)`）；若省略则取最新探测路径或 `shutil.which(binary)`。
   - **MA OpenAPI（`ma_openapi`）专属校验**：
     - `cli_mode` 必须为 `None`。
     - `base_url`：默认 `"https://managed-agent.qwenwork.cn/v1/managed-agent"`；规范化去除末尾 `/`，并检测禁止重复拼接 `/v1/managed-agent`；仅允许 `https://` 或测试用本机回环地址（`http://127.0.0.1[:port]/...`、`http://localhost[:port]/...`、`http://[::1][:port]/...`）；拒绝内嵌 `userinfo`、查询参数或 fragment，且须通过 `redact(base_url) == base_url`。
     - `workspace_id`：必填合法 UUID（`^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$`）。
     - `remote_agent_id`：`POST/PUT /link` 时必填合法 UUID；`POST /verify` 时可选（填写时定向校验该远端 Agent，省略时校验 Workspace 列表可读性并返回可选 Agent 摘要）。
     - `token_env_var`：默认 `"MA_WORKSPACE_TOKEN"`，必须满足 `EnvVarName`（正则 `^[A-Z_][A-Z0-9_]{0,63}$`）；严禁填入 `KEY=VALUE`、`Bearer ...` 或任何 Token 原值；依赖 `ConfigDict(hide_input_in_errors=True)` 确保 `422` 报错绝不回显误填内容。
2. **分协议握手 / 连通性校验执行**：
   - **`protocol == "acp"`**：构造 `[binary_path, *acp_base_args, *command_args]`，在 `workdir` + 透传白名单环境下执行 `probe_acp_initialize(timeout=8.0s)`。成功则返回 `agent_info`、`protocol_version`、`agent_capabilities`、`latency_ms` 并优雅退出；失败返回 `400 HANDSHAKE_FAILED`（附脱敏 `reason` 与 `stderr_tail`）。
   - **`protocol == "cli"`**：要求必填 `cli_mode`（`stream_json_daemon` 或 `oneshot_exec`）。在 `workdir` + 透传环境下执行 `[binary_path, "--version"]` 与 `[binary_path, "--help"]`（各 `4.0s` 超时），校验返回码为 0 且若选择 `stream_json_daemon` 则 `--help` 必须确认支持 `stream-json`；成功返回版本、模式与耗时，失败返回 `400 HANDSHAKE_FAILED` 或 `400 UNSUPPORTED_PROTOCOL`。
   - **`protocol == "ma_openapi"`**：执行 `verify_ma_connection(...)`（详见 3.6.2 节），从服务端环境变量 `token_env_var` 读取 Bearer Token，调用千问办公 MA 只读接口校验准入与目标 Agent；未配置环境变量、鉴权失败、`allowed=false`、Agent 已归档或超时均返回 `400 HANDSHAKE_FAILED`，**绝不落库为已链接**，保持 `detected`（首次链接时）或原状态。
   - **`protocol == "mock"`**：零外部依赖进程内校验，恒返回成功（`latency_ms: 0`）。
3. **持久化落库与自动拉取模型列表（v1.2 增量）**：
   - 仅在 `link`（POST/PUT）且校验成功后写入 `agent_configs`：保存对应协议配置列（本地协议保存 `binary_path`/`command_args_json`/`workdir`/`env_passthrough_json`/`acp_meta_json`；MA 协议保存 `ma_base_url`/`ma_workspace_id`/`ma_remote_agent_id`/`ma_token_env_var`/`ma_meta_json`，**绝不保存 Token 原值**）以及公共字段 `protocol`、`cli_mode`、`reply_model`、`graph_model`、`model`（镜像同步 `reply_model`）、`reasoning_effort`、`max_turns`、`timeout_sec`、`hosted_mode`、`linked_at`、`last_probe_at`，置 `status='linked_stopped'`、清空 `last_error`。
   - 兼容规则：`AgentLinkInput` 中 `reply_model`、`graph_model` 均为可选（默认 `""`）；若调用方仅传历史字段 `model` 且 `reply_model` 为空，自动归一化 `reply_model = model`；均须通过 `Param` 正则、`redact()` 与非明文凭据校验。
   - **首次链接后自动实时获取模型列表**：`POST /api/agents/{agent_id}/link`（及 `PUT /link`）校验通过后，服务端必须立即触发一次实时模型探测（等价于 `refresh=true`，详见 3.7 节），刷新内存缓存并写入 `model_catalog_json`，在响应体中同时返回 `model_catalog` 供前端在连接成功后直接选择 `reply_model` 与 `graph_model`（未获取到时诚实返回空列表与原因，不阻塞链接成功本身）。

### 3.6 千问办公 MA（Managed Agent OpenAPI）接入、校验与运行时闭环

本节严格对照千问办公托管智能体 OpenAPI 1.0.0 规范设计 `backend/twinforge/agents/ma_openapi.py`，使用项目既有 `httpx.AsyncClient` 实现，不引入额外运行时依赖。

#### 3.6.1 基础地址、鉴权与凭据隔离边界

- **基础地址（`base_url`）**：中国区默认 `https://managed-agent.qwenwork.cn/v1/managed-agent`；所有接口路径（如 `/access`、`/agents`、`/sessions`）均直接拼接于 `base_url` 之后（先去除尾部 `/`），**禁止重复拼接 `/v1/managed-agent`**。
- **鉴权头**：所有请求统一发送 `Authorization: Bearer <token>` 与 `Content-Type: application/json`（SSE 流读取发送 `Accept: text/event-stream`）。
- **Token 隔离铁律**：
  1. Token 仅通过 `resolve_ma_token(token_env_var)` 在服务端执行 HTTP 请求时从 `os.environ.get(token_env_var)` 即时读取。
  2. 数据库、YAML、前端状态、URL Query、HTTP 响应体、异常 `detail`、审计记录与普通日志中**严禁出现 Token 明文**；异常包装统一通过 `redact()` 过滤且剥离请求头。
  3. 前端仅通过只读布尔字段 `token_configured` 感知「已配置 / 未配置」。
- **凭据适用范围（区分 Workspace Token 与 User API Key / JWT）**：
  - 按 OpenAPI 规范，访问 Workspace 及其资源要求当前组织已获 Managed Agents 产品准入且绑定用户仍具该空间成员资格。
  - `GET /access` 用于查询当前用户的产品准入（使用用户 JWT 或 User API Key，返回 `org_id`、`actor_user_id`、`allowed`，依赖不可用返回 `503`；不代替空间成员校验）。
  - `GET /agents?workspace_id=...`、`GET /agents/{agent_id}?workspace_id=...`、`POST /sessions`、`GET /sessions/{id}`、`POST /sessions/{id}/prompt`、`GET /sessions/{id}/events`、`GET /sessions/{id}/events/stream`、`POST /sessions/{id}/cancel`、`POST /sessions/{id}/question-response`、`DELETE /sessions/{id}` 均支持 Workspace Token（作用于其绑定空间与授权范围）及具备相应权限的用户凭据。

#### 3.6.2 链接校验（只读接口与受控超时）

`verify_ma_connection(base_url, workspace_id, remote_agent_id, token_env_var, timeout_sec)` 执行严格只读、可控超时的三步校验（单次请求超时取 `min(timeout_sec, 8.0)s`，连接超时 `5.0s`）：

1. **Token 存在性检查**：读取 `os.environ.get(token_env_var, "").strip()`。若为空，立即返回失败（`ok=False`、`error_kind="token_missing"`、`reason="服务端环境变量 <token_env_var> 未配置"`、`token_configured=False`），不发起任何网络请求，Agent 保持 `detected`/未链接。
2. **准入预检（`GET /access`）**：
   - 使用 `Authorization: Bearer <token>` 请求 `GET {base_url}/access`：
     - `200 OK`：解析 `org_id`、`actor_user_id`、`allowed`。若 `allowed is False`，立即判定校验失败（`reason="当前账号未获千问办公 Managed Agents 产品准入"`）；若 `allowed is True`，记录 `access_checked=True, access_allowed=True`。
     - `401 Unauthorized`：直接判定凭据无效失败。
     - `503 Service Unavailable`：判定上游准入依赖暂不可用失败。
     - `403` / `404`：按凭据适用范围说明，Workspace Token 可能不适用于用户级 `GET /access` 端点；此时记录 `access_checked=False, access_allowed=None`，**不误判失败**，继续以第 3 步必检的 Workspace/Agent 只读接口作权威鉴权判定。
3. **目标空间与 Agent 只读校验（必检）**：
   - **当提供 `remote_agent_id` 时**（`POST/PUT /link` 必选）：调用 `GET {base_url}/agents/{remote_agent_id}?workspace_id={workspace_id}`（注意：按 OpenAPI 规范，即使 Token 已绑定空间，Agent 读接口也**必须显式传入 `workspace_id` 查询参数**）：
     - `200 OK`：校验响应中 `id == remote_agent_id`，且 `archived_at is None`（若 `archived_at` 非空，因归档 Agent 建会话将返回 `409 AGENT_ARCHIVED`，必须拒绝链接并提示「远端 Agent 已归档」）；提取安全元信息 `name`、`version`、`agent_version_id`、`model.mode` 返回并缓存于 `ma_meta_json`。
     - 非 `200`（`401`/`403`/`404`/`422`/`5xx`）或超时/网络错误：解析通用错误结构（`code`、`message`、`trace_id`），脱敏记录并返回 `400 HANDSHAKE_FAILED`。
   - **当省略 `remote_agent_id` 时**（仅允许在 `POST /verify` 探测空间连通性时使用）：调用 `GET {base_url}/agents?workspace_id={workspace_id}&limit=20`，校验 `200 OK` 并返回脱敏的远端 Agent 摘要列表（`items[].{id, name, version, archived_at}`）供操作者核对。

> **严禁伪造已链接**：任何一步失败（包括无真实 Token、网络不可达、超时、401/403/404、`allowed=false`、Agent 已归档）均必须返回 `400 HANDSHAKE_FAILED`，不得写入 `linked_at`，`qwenwork-ma` 保持 `detected`/未链接。

#### 3.6.3 运行时最小闭环（会话创建、后续轮次、事件读取与取消）

`MAOpenAPIClient` 为每个本地对话哈希 `request.session` 维护内存映射 `session_key -> MASessionState(session_id, cursor, turns, archived)`，并在实例级维护 `_active_turns: set[tuple[str, str]]`（记录在途 `(session_id, turn_id)` 以支持 `stop()` 取消）：

```mermaid
sequenceDiagram
    autonumber
    participant Mgr as AgentHostManager (qwenwork-ma)
    participant MA as MAOpenAPIClient
    participant API as 千问办公 MA OpenAPI

    alt 首次会话或旧会话已 terminated / 达 max_turns
        MA->>API: POST /sessions (Bearer + Idempotency-Key)<br/>{workspace_id, agent_id, locale, timezone, initial_prompt:{text}}
        API-->>MA: 202 Accepted {session_id, first_turn_id}
        Note over MA: 记录 (session_id, first_turn_id) 至 _active_turns
    else 复用已有活跃 session_id
        MA->>API: POST /sessions/{session_id}/prompt (Bearer + Idempotency-Key)<br/>{text}
        API-->>MA: 202 Accepted {prompt_id, turn_id, status:"queued"}
        Note over MA: 记录 (session_id, turn_id) 至 _active_turns
    end

    loop timeout_sec 预算内轮询（主路径）或 SSE events/stream（可选）
        MA->>API: GET /sessions/{session_id}
        API-->>MA: {status, current_turn, pending_action, end_reason, error, runtime_notice}
        MA->>API: GET /sessions/{session_id}/events?cursor={cursor}&limit=100
        API-->>MA: {items:[Event...], has_more, next_cursor}
        Note over MA: 按 turn_id 过滤 + (type,method,sub_type) 聚合消息；next_cursor==0 时保留原游标
    end

    alt 正常结束（收到 prompt_response 且会话/轮次终态非失败）
        MA-->>Mgr: AgentResponse (decode 聚合结果)
    else status == "action_required"
        Note over MA: 详见 3.6.4：记录可观测告警 + 审计 + 取消问题与轮次（严禁静默吞掉）
        MA-->>Mgr: AgentResponse(action="escalate_to_owner", reason_code="MA_ACTION_REQUIRED")
    else 超时 / 真人介入取消 / stop() 停止
        MA->>API: POST /sessions/{session_id}/cancel {turn_id}
        API-->>MA: 202 Accepted 或 200 noop
    end
```

各环节严格遵循 OpenAPI 1.0.0 契约细节：

1. **创建会话（`POST /sessions` → HTTP `202`）**：
   - 生成符合规则的 `Idempotency-Key`（UUID，长度 16–128，正则 `^[A-Za-z0-9._:-]+$`）；网络超时重试时**沿用原键和完全相同请求体**，绝不盲目换键重发。
   - **[v1.2 双模型会话隔离与 `model.mode` 透传]**：`MAOpenAPIClient` 将本地会话缓存键从 `request.session` 升级为 `(request.session, effective_model)`，确保同一对话或工作区内 `reply_model` 与 `graph_model` 互不串话。请求体仅提交规范允许字段（`extra=forbid`；**仍禁止传裸顶层 `mode`、`parent_session_id` 或已弃用的 `ttl_seconds`**；当本次请求解析出的 `effective_model` 非空时，通过嵌套对象 `"model": {"mode": "<effective_model>"}` 透传至远端会话）：
     ```json
     {
       "workspace_id": "<ma_workspace_id>",
       "agent_id": "<ma_remote_agent_id>",
       "locale": "zh-CN",
       "timezone": "Asia/Shanghai",
       "model": {
         "mode": "<effective_model>"
       },
       "initial_prompt": {
         "text": "<request.prompt()>"
       }
     }
     ```
     （当 `effective_model` 为空字符串时省略 `"model"` 字段，沿用远端 Agent 默认配置。）
   - 保存响应中的 `session_id` 与 `first_turn_id`（首轮事件关联标识）；若响应包含 `runtime_notice == "creation_unconfirmed"`，继续查询原会话状态，**不得重复创建或重发首条任务**。
   - 冲突与错误处理：
     - `409 CONCURRENT_OPERATION` / `409 IDEMPOTENCY_IN_PROGRESS`（遵循 `Retry-After: 1`）：在剩余预算内短暂退避后以相同幂等键重试。
     - `409 IDEMPOTENCY_OUTCOME_UNKNOWN`：先查询原会话或中止本次自动代回，避免重复提交。
     - `409 AGENT_ARCHIVED`：立即失败，更新脱敏 `last_error` 提示远端 Agent 已归档。
2. **复用会话发送后续任务（`POST /sessions/{session_id}/prompt` → HTTP `202`）**：
   - 同一 `request.session` 已有未结束的 `session_id` 且轮次数 `< max_turns` 时，发送 `{"text": "<request.prompt()>"}` 与新 `Idempotency-Key`。
   - 读取 `202` 响应中的 `prompt_id`、`turn_id`（状态 `queued`），以 `turn_id` 关联本轮全部事件与结果。
   - 若旧会话已 `terminated` 或达到 `max_turns`，丢弃旧映射并走步骤 1 新建会话。
3. **主路径：轮询会话状态与事件（`GET /sessions/{id}` + `GET /sessions/{id}/events`）**：
   - 在 `timeout_sec` 预算内以短退避周期（如 `0.3s -> 1.0s`）轮询：
     - **`GET /sessions/{session_id}`**：
       - 初始化阶段等待 `status` 离开 `starting`（不要只等 `idle`，携带 `initial_prompt` 时可能从 `starting` 直接进入 `running` 或失败进入 `terminated`）。
       - 若 `status == "terminated"`：读取 `end_reason`（如 `provision_failed`）与脱敏 `error`，清除本地会话缓存并向上报错。
       - 若 `status == "action_required"`：立即进入 3.6.4 可观测处理流程。
     - **`GET /sessions/{session_id}/events?cursor={cursor}&limit=100`**（`limit` 默认 100，最大 500）：
       - 持续翻页直到 `has_more == false`；每处理完一整页保存 `next_cursor`，**收到 `next_cursor == 0` 时保留已有游标不归零**。
       - 按外层公开字段 `id`、`session_id`、`turn_id`、`seq_id`、`seq_ids`、`type`、`method`、`sub_type`、`raw`、`created_at` 过滤当前目标 `turn_id`；忽略未知事件类型，不依赖私有 `_meta`，不把 `raw` 中的运行时 `sessionId` 当作公开 `session_id`。
       - 按 `(type, method, sub_type)` 提取载荷：`method == "session/update"` 读取 `raw.params.update`；其他 `method` 读取 `raw.params`；`result` 读取 `raw.result`；`error` 读取 `raw.error`。
       - 按消息 `id` 聚合文本内容：`len(seq_ids) == 1` 时追加片段，`len(seq_ids) > 1` 时以整段聚合内容替换此前该消息 `id` 的缓存。
     - **轮次结束判定**：收到当前 `turn_id` 的 `prompt_response` 结果帧（检查 `stopReason`）且会话状态离开 `starting`/`running`（或通过 `GET /sessions/{session_id}/turns?pagination=keyset&limit=3` 确认该轮 `status` 为成功终态；**不以流暂时安静、`session/publish` 单独判定完成，也不以可能截断的 `final_message` 替代事件拼装文本**）。
     - 将拼装的完整助手文本交由 `decode()` 解析为 `AgentResponse` JSON（若远端 Agent 配置了自定义提示未严格包裹 JSON，仅在明确 `reply` 场景按 `redact()` 脱敏校验后回退或标记 `skip`，严禁把工具事件或错误帧当作回复）。
4. **可选实时路径：SSE 事件流（`GET /sessions/{session_id}/events/stream`）**：
   - 客户端可选启用 SSE 监听（Query `cursor={cursor}&include_status=true`，请求头 `Authorization: Bearer <token>`、`Accept: text/event-stream`；断线续传使用 `Last-Event-ID` 或 `cursor` 二选一，绝不同时提交不同值）。
   - 严格按规范处理五类 SSE 事件：
     - `session_event`（`Event`）：同轮询聚合规则；仅在消息边界保存服务端 SSE `id` 并原样续传（不自行 `+1`，不把跳号视为丢失）。
     - `session_status`（`StreamStatusFrame`：`session_id`、`status`、`status_info`）：实时感知 `action_required` 或 `terminated`。
     - `done`（`StreamDoneFrame`：`final_seq_id`、`reason`）：`session_terminated` 停止重连和轮询；`idle_timeout` / `server_shutdown` 及未知枚举值按可重连处理。
     - `error`（`StreamErrorFrame`：`code`、`message`、`poll_url`、`resume_from`）：遇 `resync_required` 使用返回的同主机绝对路径 `poll_url` 补齐缺失事件后从 `resume_from` 重连（`resume_from == 0` 时保留已有游标）；遇 `client_too_slow` 或连接异常关闭时回退轮询追平并重连。
     - **`content_blocked`**（`StreamContentBlockedFrame`：`reason`、`session_id`、`turn_id`）：立即丢弃该 `turn_id` 全部已缓冲内容，中止本轮外发，在 `audit.decisions` 落库 `stage="generate", outcome="SKIPPED", reason_code="MA_CONTENT_BLOCKED"`（注：该帧断线不重播且轮询不提供，因此外发前仍须通过 `redact()` 终检）。
5. **在途取消（`POST /sessions/{session_id}/cancel`）**：
   - 轮次超时、静默期真人介入取消任务或操作者点击「停止」时，立即调用 `POST {base_url}/sessions/{session_id}/cancel`，请求体传 `{"turn_id": "<turn_id>"}` 定向取消该轮次（包括排队或准备中任务；若无特定 `turn_id` 则传空体取消当前活跃轮次）。
   - 响应 `202` 表示受理取消；响应 `200` 且返回 `noop` 表示当前无活跃可取消任务（按 `reason` 记录并视为幂等成功）。
   - 解除链接（`DELETE /api/agents/qwenwork-ma/link`）或显式会话重置时，可尽力对已缓存的活跃 `session_id` 调用 `DELETE /sessions/{session_id}` 软归档释放远端环境（重复调用幂等安全；遇 `503` 记录脱敏告警不阻塞本地解绑）。

#### 3.6.4 `action_required` 显式可观测处理（禁止静默吞掉）

当会话进入 `status == "action_required"` 时，远端 Agent 正在等待人类回答问题或确认操作（`pending_action` 含 `tool_call_id` 与问题内容；`session/request_permission` 是否需要回复亦以会话详情中的 `pending_action` 为准）。在 TwinForge 自动代回场景下，**严禁静默吞掉 `action_required`、严禁伪造用户答案、严禁将空文本外发给外部 IM 联系人**，必须执行如下确定性可观测闭环：

1. **提取并脱敏可观测上下文**：读取 `GET /sessions/{session_id}` 返回的 `pending_action`（`tool_call_id` 及经 `redact()` 脱敏并截断至 240 字符的问题摘要）。
2. **落可观测运行态与实时告警**：
   - 更新 `agent_configs.ma_meta_json` 中的 `last_action_required`（`{session_id, turn_id, tool_call_id, summary, at_ms}`）并同步记录脱敏摘要至可观测状态。
   - 通过 `/ws/events` 广播 `{"type": "agent_action_required", "twin_id": ..., "agent_id": "qwenwork-ma", "session_id": ..., "turn_id": ..., "tool_call_id": ..., "summary": ..., "trace_id": ...}`，前端运行横幅与提示区立即呈现。
3. **显式拒绝无人值守提问并收尾轮次**：
   - 调用 `POST /sessions/{session_id}/question-response`，提交 `{"tool_call_id": "<tool_call_id>", "outcome": "cancelled"}`（明确拒绝自动回答；按 OpenAPI 规范，`202` 表示转发成功，且取消本次问题回答**不等同于停止整个轮次**）。
   - 紧接调用 `POST /sessions/{session_id}/cancel` 传 `{"turn_id": "<turn_id>"}` 结束本轮，防止远端会话队列挂死。
4. **审计落库与零外发**：
   - 返回 `AgentResponse(action="escalate_to_owner", reply_text="", backend="qwenwork-ma", model_used=...)` 并标注 `reason_code="MA_ACTION_REQUIRED"`。
   - `SilenceScheduler._run()` 识别后在 `audit.decisions` 落库 `stage="generate"`、`outcome="SKIPPED"`、`reason_code="MA_ACTION_REQUIRED"`，**绝不外发消息**，控制台「运行总览 → 审计日志」清晰可查。

> **排错与日志红线**：所有 MA OpenAPI 排错日志与诊断记录仅保留 HTTP 方法、路径、时间、状态码、通用错误响应的 `code` 与 `trace_id`，绝不记录 `Authorization` 请求头、Token 原值或签名下载链接。外部协议参考文档仅供设计核对，严禁提交进公开仓库。

### 3.7 实时模型列表探测、三协议采集细则与诚实兜底（v1.2 新增）

本节在 `backend/twinforge/agents/models.py` 中落地**硬需求 B（模型列表必须从对应 Agent 实时获取，严禁用硬编码静态假列表伪装）**，服务于 `GET /api/agents/{agent_id}/models`、`POST/PUT /api/agents/{agent_id}/link` 及 `POST /api/agents/{agent_id}/verify`。

#### 3.7.1 模型目录数据结构、来源/状态枚举与推荐规则

1. **枚举定义**：
   - `ModelListSource`（诚实标注本次模型清单的唯一真实来源）：
     - `"acp_protocol"`：从 ACP JSON-RPC 2.0 协议载荷（`initialize` / `session/new` / 扩展方法）直接提取
     - `"cli_command"`：调用本机 CLI 自身模型查询命令（如 `agy models`、`opencode models`）实时解析
     - `"cli_local_cache"`：只读解析本机 CLI 官方本地模型缓存文件（如 `{CODEX_HOME:-~/.codex}/models_cache.json`）
     - `"ma_openapi_session_modes"`：调用千问办公 MA OpenAPI `GET {base_url}/session-modes` 实时获取
     - `"ma_openapi_agent"`：从千问办公 MA OpenAPI `GET {base_url}/agents/{agent_id}` 的 `model.mode` 提取（当 `/session-modes` 不可用或为空时的真实回退）
     - `"mock_demo"`：本地 `mock` 演示底座内置演示模型项（仅允许用于 `agent_id == "mock"`）
     - `"unavailable"`：未能从任何真实协议/命令/官方缓存获取到模型列表
   - `ModelListStatus`：
     - `"ok"`：真实探测成功且 `len(available_models) > 0`
     - `"empty"`：真实探测接口/命令/缓存执行成功，但返回 0 个模型项
     - `"error"`：探测过程中发生超时、鉴权失败、Token 未配置、缓存 JSON 损坏、网络错误或非预期执行异常
     - `"unsupported"`：目标 CLI/协议未暴露模型列表查询能力，且不存在对应官方本地模型缓存

2. **统一数据结构（`ModelOption` & `ModelCatalogResult`）**：

   | 字段 | 类型 | 说明 |
   | :--- | :--- | :--- |
   | `available_models` | `list[ModelOption]` | 真实获取的模型项列表；未获取到时严格为 `[]` |
   | `available_models[].id` | `str` | 真实透传给底层的模型 ID（或 MA `mode` 值），须满足 `Param` 校验 |
   | `available_models[].label` | `str` | 展示名称（如 `display_name`；缺失时回退为 `id`） |
   | `available_models[].description` | `str` | 模型说明文本（默认 `""`，脱敏截断至 240 字） |
   | `available_models[].tier_hint` | `"flagship" \| "balanced" \| "fast" \| "unknown" \| null` | 可选层级提示（仅用于对**真实返回项**排序推荐与 UI 标注，绝不凭空生成新模型） |
   | `available_models[].is_default` | `bool \| null` | 可选默认标记（依据上游 `default` / `currentModelId` / `model.mode` 等真实字段） |
   | `available_models[].raw_source` | `ModelListSource` | 单条记录的真实来源（便于 MA 合并 `session-modes` 与 `agent.model.mode` 时逐项溯源） |
   | `model_list_source` | `ModelListSource` | 整体来源枚举 |
   | `model_list_status` | `ModelListStatus` | `"ok" \| "empty" \| "error" \| "unsupported"` |
   | `model_list_message` | `str` | 面向用户的中文状态/原因说明（脱敏，绝不含密钥/Token）；例如 `"未从该 Agent 获取到模型列表（当前 CLI 未提供模型查询接口），请手动输入模型 ID 或点击重新获取"` |
   | `fetched_at` | `int` | 获取时间戳（Unix epoch milliseconds，与 `linked_at` / `probed_at_ms` 保持一致） |
   | `recommended_reply_model` | `str \| null` | 建议用于消息回复与知识召回的模型 ID（旗舰优先） |
   | `recommended_graph_model` | `str \| null` | 建议用于个人图谱梳理的模型 ID（最快最便宜优先） |

3. **推荐默认值计算规则（绝对诚实不变量）**：
   - **当 `available_models` 为空时**：`recommended_reply_model` 与 `recommended_graph_model` **必须严格返回 `null`**，严禁塞入任何硬编码模型 ID 伪装！
   - **仅当 `available_models` 非空时**：在真实返回列表内按确定性规则挑选（保证结果必属于 `{m.id for m in available_models}`）：
     1. 若上游未提供 `tier_hint`，按模型 `id` / `label` 词法特征轻量打标：
        - 命中 `(?i)(?:^|[-_./\s])(mini|flash|lite|haiku|nano|fast|economy|turbo|small|quick|spark|7b|8b)(?:$|[-_./\s])`（或 MA `mode` 属于 `{"fast", "economy", "lite", "speed"}`）→ `"fast"`；
        - 否则命中 `(?i)(?:^|[-_./\s])(opus|pro|max|ultra|xhigh|flagship|performance|codex|sonnet|reasoning|o1|o3|gpt-5|neon)(?:$|[-_./\s])`（或 MA `mode` 属于 `{"performance", "flagship", "pro", "max"}`）→ `"flagship"`；
        - MA `mode` 属于 `{"balanced", "standard", "auto"}` → `"balanced"`；其余 `"unknown"`。
     2. **`recommended_reply_model`（旗舰优先）**：优先取 `is_default == True` 且 `tier_hint != "fast"` 的首项 → 其次取 `tier_hint == "flagship"` 的首项（保留上游 `priority`/返回序）→ 其次取 `is_default == True` 的首项 → 兜底取 `available_models[0].id`。
     3. **`recommended_graph_model`（最快最便宜优先）**：优先取 `tier_hint == "fast"` 的首项（若存在多项优先匹配 `lite`/`mini`/`nano`/`flash`/`haiku`/`fast`/`economy`）→ 其次取与 `recommended_reply_model` 不同的 `"balanced"` 项 → 若列表长度 `> 1` 且上游按能力从高到低排列，取末项，否则取 `available_models[0].id`。

#### 3.7.2 三协议与 Mock 实时探测顺序及解析细则

本地模型探测保留 TwinForge 进程的 `HOME` 以及已设置的 `XDG_CONFIG_HOME`、`XDG_DATA_HOME`、`XDG_CACHE_HOME`、`CODEX_HOME`、`CLAUDE_CONFIG_DIR`、`HERMES_HOME` 等路径，沿用现有的 `PATH`、代理和显式透传变量白名单。测试连接和保存链接时，复用的临时 ACP 进程也使用该环境。常规能力探针和实际任务仍使用各自的隔离目录。

CLI 查询默认每条命令 20 秒，ACP 模型查询默认 12 秒。可设置 `TWINFORGE_MODEL_DISCOVERY_TIMEOUT` 统一覆盖，或设置优先级更高的 `TWINFORGE_CLI_MODEL_DISCOVERY_TIMEOUT`、`TWINFORGE_ACP_MODEL_DISCOVERY_TIMEOUT`。取值须为有限正数，单位为秒，非法值回退到对应默认值。ACP 和 CLI 均失败时，`model_list_message` 分别说明超时、认证失败、不支持或执行失败等原因，不回显原始错误。

| 协议 / Agent | 真实探测顺序与采集实现 | 解析与过滤规范 | 成功来源枚举 | 无结果时的诚实状态 |
| :--- | :--- | :--- | :--- | :--- |
| **ACP (`acp`)** | 1) 复用测试连接或链接时刚握手的临时 ACP 进程，或启动独立的模型探针（默认超时 12 秒，严格按 3.3 节回收进程组）。优先检查 `initialize` 响应与（当 `initialize` 未含模型时）一次轻量 `session/new`（及服务端能力显式声明时的 `models/list`）载荷。<br>2) 若 ACP 查询失败或未返回可用模型，自动回退到该 `agent_id` 对应的 **CLI 真实探测方式**。 | 依次识别真实协议字段：<br>• `result.models`（数组或 `{availableModels, currentModelId}`）<br>• `result.availableModels[]`（提取 `modelId`/`id`、`name`/`label`、`description`、`isDefault`）<br>• `result.configOptions[]` 中 `category == "model"` 或 `id == "model"` 的 `options[]`（提取 `value`→`id`、`name`→`label`、`description`、`currentValue`→`is_default`）。<br>回退 CLI 命中时**必须如实标注** CLI 真实来源，禁止伪标 `acp_protocol`。 | `"acp_protocol"`（或回退命中时的 `"cli_command"` / `"cli_local_cache"`） | `"empty"` / `"unsupported"` / `"error"`，`source="unavailable"` |
| **CLI · `agy`** | 执行 `[binary_path, "models"]`（默认超时 20 秒，`stdin=DEVNULL`，`start_new_session=True`，退出必按 3.3 节回收进程组）。 | 去除 ANSI 控制码后逐行解析 **TSV**：<br>• 跳过空行、进度提示行（如 `Fetching available models...`、`Loading...`）、纯 JSON 噪声及不含 `\t` 的行；<br>• 按 `\t` 拆分为 `model_id\tdisplay_name[\tdescription]`，校验 `model_id` 符合 `Param` 规则并保序去重。 | `"cli_command"` | 退出码非 0 → `"error"`；命令成功但解析 0 项 → `"empty"`（若 `--help` 无 `models` 子命令且返回未知命令则 `"unsupported"`） |
| **CLI · `codex`** | 1) **优先读取官方本地缓存**：按 `TWINFORGE_CODEX_MODELS_CACHE`（测试注入点）→ `{CODEX_HOME:-~/.codex}/models_cache.json`（读进程原始 `CODEX_HOME`/`HOME`，上限 `2 MiB`）只读解析。<br>2) 若缓存文件不存在或解析为空，再尝试执行 `[binary_path, "models"]`（或 `["models", "--json"]`，默认超时 20 秒）。 | 读取 `models[]` 数组：<br>• 优先保留 `visibility != "hide"`（且 `supported_in_api != false`）的可见项；<br>• 按整数 `priority` 升序排序（缺失 `priority` 排在末尾，同值保原序）；<br>• 提取 `id = slug`、`label = display_name or slug`、`description = description or ""`、`is_default = bool(is_default)`（若均未标则首项可作默认参考）。 | `"cli_local_cache"`（缓存命中）或 `"cli_command"`（命令回退命中） | 缓存 JSON 损坏 → `"error"`；缓存存在但可见模型为空 → `"empty"`；无缓存且 CLI 不支持模型命令 → `"unsupported"` |
| **CLI · `opencode`** | 执行 `[binary_path, "models"]`（默认超时 20 秒，进程组回收）。 | 去除 ANSI 控制码，兼容解析 JSON（数组或 `{models/items}`）、TSV（`id\tlabel`）或每行单个模型 ID（如 `provider/model-id`），跳过进度与表头提示行，过滤不符合 `Param` 的杂行并去重。 | `"cli_command"` | 退出码非 0 → `"error"` / `"unsupported"`；0 项 → `"empty"` |
| **CLI · `claude-code` / `hermes` / `dsh` / `codebuddy` / `qoder`** | 1) 检查该 CLI `--help` 或 `templates.yaml` 声明的模型查询命令（如 `models` 子命令或 `--list-models` 标志）；仅当真实声明时执行并解析（JSON / TSV / 逐行 ID）。<br>2) 其次检查各自官方非凭据本地模型清单缓存（严禁读取或回显含 API Key / OAuth Token 的登录凭据文件）。<br>3) 若两者皆无，**绝不编造或硬编码静态列表**。 | 与上述解析规则一致；所有字符串经 `sanitize()` + `redact()` 脱敏。 | `"cli_command"` / `"cli_local_cache"` | 诚实返回 `available_models: []`、`model_list_source: "unavailable"`、`model_list_status: "unsupported"`（无查询接口）或 `"empty"`，并提示用户手动输入模型 ID |
| **MA OpenAPI (`qwenwork-ma`)** | 校验服务端 `token_env_var` 已配置非空 Bearer Token 后：<br>1) 调用 `GET {base_url}/session-modes`（超时 `min(timeout_sec, 8.0)s`）；<br>2) 若已配置 `remote_agent_id` 与 `workspace_id`，结合 `GET {base_url}/agents/{remote_agent_id}?workspace_id={workspace_id}`（或复用刚校验的 `remote_agent.model_mode`）中的 `model.mode`。 | 1) 从 `/session-modes` 提取 `items[]`：`id = item["mode"]`、`label = item.get("name") or item.get("label") or item["mode"]`、`description = item.get("description", "")`、`is_default = bool(item.get("default") or item.get("is_default"))`、`raw_source = "ma_openapi_session_modes"`。<br>2) 若 `agent.model.mode` 存在：在已有项中标 `is_default=True`，或当 `/session-modes` 未包含该项时以 `raw_source = "ma_openapi_agent"` 追加。<br>3) 若 `/session-modes` 返回 `404`/`405` 或空，但 `agent.model.mode` 非空，则返回仅含该项的列表并标整体 `model_list_source = "ma_openapi_agent"`。<br>**安全红线**：严禁在响应、缓存或日志中泄露 Bearer Token。 | `"ma_openapi_session_modes"` 或 `"ma_openapi_agent"` | Token 缺失 / 401 / 403 / 超时 / 5xx → `"error"`；接口 `200` 但均为空 → `"empty"`；`source="unavailable"` |
| **Mock (`mock`)** | 进程内演示源，无外部 IO。 | 固定返回本地演示项：`mock-flagship`（`label="Mock 旗舰演示模型"`, `tier_hint="flagship"`, `is_default=True`）与 `mock-fast`（`label="Mock 轻量高速演示模型"`, `tier_hint="fast"`, `is_default=False`）。 | `"mock_demo"` | 不适用（恒 `"ok"`） |

#### 3.7.3 缓存策略、测试隔离与诚实兜底红线

1. **缓存与刷新契约**：
   - `AgentHostManager` 维护内存缓存 `_model_catalog_cache: dict[str, tuple[str, int, ModelCatalogResult]]`（键为 `agent_id`，存 `(config_fingerprint, cached_at_ms, result)`，默认 TTL `300s`）。
   - `GET /api/agents/{agent_id}/models?refresh=false`：仅当内存缓存存在、未过 TTL 且配置指纹（`protocol` / `binary_path` / `base_url` / `workspace_id` / `remote_agent_id` / `token_env_var`）未变化时返回缓存（响应标记 `cached: true`）；否则实时重新探测。
   - `GET /api/agents/{agent_id}/models?refresh=true` 或 `POST/PUT /api/agents/{agent_id}/link` 成功后：**强制跳过缓存执行实时探测**，并更新内存缓存与 `agent_configs.model_catalog_json`。
   - `DELETE /api/agents/{agent_id}/link` 或 `POST /api/agents/probe` 清除对应内存缓存。
2. **测试隔离边界**：
   - 本地命令探测沿用 `CapabilityProbe` 的 `PATH` 隔离与 `process_factory` 注入点；`codex` 缓存路径优先读取 `TWINFORGE_CODEX_MODELS_CACHE` 或当前进程环境变量 `CODEX_HOME` / `HOME`，确保 `pytest` 沙箱（`monkeypatch.setenv("HOME", ...)` / `monkeypatch.setenv("CODEX_HOME", ...)`）绝不误读宿主机真实用户目录。
   - 本地模型探测只向 Agent 查询目录，不发送推理请求。命令输出与 stderr 均经 `sanitize()` 和 `redact()` 脱敏，严格按 3.3 节回收进程组。
3. **绝对诚实红线（反伪造）**：
   - 代码库（含 `templates.yaml`、`models.py`、前端 `Agents.tsx` / `ui.tsx`）**禁止内嵌任何第三方模型厂商的静态硬编码模型清单**（如硬编码 `["gpt-5", "claude-...", "gemini-..."]`）充当探测兜底。
   - 任何时候界面与 API 都允许用户为 `reply_model` 与 `graph_model` 手动输入自定义模型 ID，并随时点击「重新获取模型列表」重试探测。

---

## 4. 生命周期状态机、托管器与硬约束 1

### 4.1 五态生命周期状态机

本地 Agent（`acp` / `cli`）、内置 `mock` 与云端「千问办公 MA」（`ma_openapi`）**完全复用同一五态状态机**；其中 `qwenwork-ma` 作为固定可配置接入项，初始直接处于 `detected`（永远不进入 `uninstalled`），首次只读校验失败仍保持 `detected`，解绑 `DELETE /link` 后亦回退至 `detected`：

```mermaid
stateDiagram-v2
    [*] --> uninstalled: 初始探测未找到本地可执行文件
    [*] --> detected: 初始探测找到可执行文件 / 内置 mock / 固定接入项 qwenwork-ma

    uninstalled --> detected: POST /probe 发现可执行文件
    detected --> uninstalled: POST /probe 本地可执行文件消失（qwenwork-ma 不适用）

    detected --> linked_stopped: POST /link 协议握手或 MA 只读校验通过并持久化
    linked_stopped --> linked_stopped: PUT /link 重新校验并保存
    linked_stopped --> detected: DELETE /link 解绑成功（二进制存在或 qwenwork-ma）
    linked_stopped --> uninstalled: DELETE /link 解绑成功（本地二进制缺失）

    linked_stopped --> running: POST /start 启动成功（满足硬约束 1）
    linked_stopped --> error: POST /start 启动、握手或 MA 就绪校验失败

    running --> linked_stopped: POST /stop 优雅停止（含取消 MA 在途轮次） / switch=true 被切换停止
    running --> error: 看门狗检测到托管子进程异常退出 / 托管致命错误

    error --> running: POST /start 重试启动成功
    error --> linked_stopped: PUT /link 修复并校验成功 / POST /stop 重置异常态
    error --> detected: DELETE /link 解绑成功（二进制存在或 qwenwork-ma）
    error --> uninstalled: DELETE /link 解绑成功（本地二进制缺失）
```

### 4.2 状态转移与拒绝规则矩阵

| 当前状态 | 操作 | 允许? | 目标状态 | HTTP 状态 / 错误码 |
| :--- | :--- | :---: | :--- | :--- |
| `uninstalled` | `start` | 否 | `uninstalled` | `409 AGENT_NOT_LINKED` |
| `uninstalled` | `link`（提供有效自定义 `binary_path` 且握手通过） | 是 | `linked_stopped` | `200 OK` |
| `uninstalled` | `link`（无有效路径） | 否 | `uninstalled` | `400 HANDSHAKE_FAILED` |
| `detected` | `link`（ACP/CLI 握手或 MA 只读校验通过） | 是 | `linked_stopped` | `200 OK` |
| `detected` | `link`（校验失败，含 MA 无真实 Token / `allowed=false` / 超时） | 否 | `detected`（严禁伪造已链接） | `400 HANDSHAKE_FAILED` |
| `detected` | `start` | 否 | `detected` | `409 AGENT_NOT_LINKED` |
| `linked_stopped` | `start`（无其他运行中 Agent） | 是 | `running`（失败则 `error`） | `200 OK` / `502 AGENT_START_FAILED` |
| `linked_stopped` | `start`（有其他运行中 Agent，`switch=false`） | 否 | `linked_stopped` | `409 TWIN_AGENT_ALREADY_RUNNING` |
| `linked_stopped` | `start`（有其他运行中 Agent，`switch=true`） | 是 | 旧→`linked_stopped`，新→`running`（失败则新→`error`） | `200 OK` / `502 AGENT_START_FAILED` |
| `linked_stopped` | `edit_link`（重新校验通过） | 是 | `linked_stopped` | `200 OK` |
| `linked_stopped` | `unlink`（无绑定连接器，或 `force=true`） | 是 | `detected`（`qwenwork-ma` 恒回退 `detected`）/ `uninstalled` | `200 OK` |
| `linked_stopped` | `unlink`（有绑定连接器且 `force=false`） | 否 | `linked_stopped` | `409 AGENT_HAS_BOUND_CONNECTORS` |
| `running` | `start`（对同一 Agent 幂等调用） | 是 | `running` | `200 OK`（`already_running: true`） |
| `running` | `stop` | 是 | `linked_stopped` | `200 OK` |
| `running` | `edit_link` / `unlink` | 否 | `running` | `409 AGENT_RUNNING_MUST_STOP` |
| `linked_stopped` / `running` / `error` | `update_models`（`PATCH /models`，v1.2） | 是 | 保持原状态（`running` 态立即同步至运行态） | `200 OK` |
| `uninstalled` / `detected` | `update_models`（`PATCH /models`，v1.2） | 否 | 保持原状态 | `409 AGENT_NOT_LINKED` |
| `error` | `start` / `edit_link` / `stop` / `unlink` | 是 | `running` / `linked_stopped` / `detected` | 同 `linked_stopped` 对应规则 |

### 4.3 `AgentHostManager` 托管机制

`AgentHostManager` 归属单个 `Runtime`（即单个 Twin），内部维护：

- `_lifecycle_lock: asyncio.Lock`：串行化该 Twin 内所有状态变更操作（`start`、`stop`、`switch`、`link`、`edit_link`、`unlink`、看门狗异常转 `error`）。
- `_handles: dict[str, HostedHandle]`：当前内存中存活的托管句柄，包含：
  - `agent_id: str`
  - `protocol: Literal["acp", "cli", "mock", "ma_openapi"]`
  - `cli_mode: Literal["stream_json_daemon", "oneshot_exec"] | None`
  - `hosted_mode: Literal["subprocess", "logical", "in_process"]`
  - `transport: ACPClient | CLIBackend | MockBackend | MAOpenAPIClient`
  - `pid: int | None`
  - `started_at_ms: int`
  - `monitor_task: asyncio.Task | None`
- `_process_factory`（可选注入点）：默认 `asyncio.create_subprocess_exec`，测试环境可注入假子进程工厂或配合 `tmp_path` 假可执行脚本；MA 协议则通过配置 `base_url` 指向本地测试 HTTP 桩 `backend/tests/ma_openapi_stub.py`，共同确保无外部依赖且零孤儿泄露。

各模式托管行为如下：

| 协议与模式 | `hosted_mode` | `start()` 行为 | 运行期健康监控 | `stop()` 与应用退出回收 |
| :--- | :--- | :--- | :--- | :--- |
| `acp` | `subprocess` | 启动常驻 ACP 子进程并完成 JSON-RPC `initialize` 握手（`8s` 超时），记录真实 `pid` 与 `started_at_ms` | 启动 `monitor_task` 监听子进程退出；非预期退出时获取 `_lifecycle_lock`，若仍标记 `running` 则落库 `status='error'`、`pid=NULL`、记录退出码并推送 WS `agent_state` 事件 | 取消 `monitor_task` → 关闭 stdin 等 `1s` → `os.killpg(SIGTERM)` 等 `2s` → `SIGKILL` → `wait()` |
| `cli` (`stream_json_daemon`) | `subprocess` | 预热并拉起常驻双向 NDJSON Worker 子进程，等待 `0.2s` 确认未秒退，记录真实 `pid` | `monitor_task` 监听子进程退出；达到 `max_turns` 正常轮换重启时由内部标志抑制误报并同步更新 SQLite `pid`；非预期崩溃则转 `error` | 同上，进程组优雅退出与全量回收 |
| `cli` (`oneshot_exec`) | `logical` | 校验可执行文件存在且 `workdir` 可访问，置 `status='running'`、`pid=NULL`、`started_at_ms=now_ms()` | 跟踪 `active_subprocesses: set[Process]`，单轮推理创建短生命周期子进程并在 `finally` 中必回收 | 置 `linked_stopped`，立即对所有在途 `active_subprocesses` 发送 `SIGTERM` → `SIGKILL` 并等待回收 |
| `ma_openapi` | `logical` | 逻辑运行态：检查服务端 `ma_token_env_var` 已设置且非空，并执行受控超时只读就绪校验（`GET /agents/{remote_agent_id}?workspace_id=...`，确认 `200` 且未归档）；校验通过后创建 `MAOpenAPIClient` 逻辑句柄，置 `status='running'`、`pid=NULL`、`started_at_ms=now_ms()`；任一校验失败则落 `error` 并返回 `502 AGENT_START_FAILED` | 无本地子进程看门狗；维护内存会话映射与 `_active_turns`（在途 `(session_id, turn_id)` 集合）；发生 `action_required` 时实时落可观测态、广播 WS 与写审计（详见 3.6.4）；若运行期出现凭据吊销（401）或远端归档（409 `AGENT_ARCHIVED`）则记录脱敏 `last_error` | 置停止标记阻断新轮次 → 并发对所有 `_active_turns` 发送 `POST /sessions/{session_id}/cancel`（携带 `{"turn_id": ...}`，受控超时 `3.0s`，`202` 与 `200 noop` 均视为完成）→ 取消本地轮询/SSE 任务并关闭 `httpx.AsyncClient` → 置 `linked_stopped` |
| `mock` | `in_process` | 激活 `MockBackend`，置 `status='running'`、`pid=NULL`、`started_at_ms=now_ms()` | 无子进程 | 置 `linked_stopped` |

### 4.4 硬约束 1：三重不变量守卫与原子切换

**硬约束 1**：每个 Twin（`twin_id`）同一时刻最多只能有 1 个 `running` 状态的 Agent。该不变量对本地 Agent（`acp` / `cli` / `mock`）与云端「千问办公 MA」（`ma_openapi`）**完全同等适用**：例如当 `agy` 处于 `running` 时尝试启动 `qwenwork-ma`（`switch=false`）必然返回 `409 TWIN_AGENT_ALREADY_RUNNING`，传入 `switch=true` 时先优雅停止 `agy` 再启动 `qwenwork-ma`；反之当 `qwenwork-ma` 处于 `running` 时切换至本地 Agent，会先取消 `qwenwork-ma` 的在途远端轮次并释放逻辑句柄，再启动目标本地 Agent。

#### 三重防线

1. **第一重（并发锁）**：`AgentHostManager._lifecycle_lock`（`asyncio.Lock`）+ `HostingStore._lock`（`threading.RLock`）+ SQLite `BEGIN IMMEDIATE`，保证同一 Twin 内并发到达的多个 `start()` 请求严格串行。
2. **第二重（状态机检查）**：锁内查询当前 `running` Agent：
   - 若 `running.agent_id == target_id`：幂等返回当前运行态（`200 OK`），不重复拉起进程。
   - 若 `running.agent_id != target_id` 且 `switch=False`：立即抛出 `TwinAgentAlreadyRunningError`，API 返回 `409 Conflict`（`code: "TWIN_AGENT_ALREADY_RUNNING"`）。
3. **第三重（SQLite 唯一性索引）**：`uq_agent_configs_one_running_per_twin ON agent_configs(twin_id) WHERE status = 'running'`。即便绕过应用层直接写库，SQLite 也会以 `IntegrityError` 拒绝第二条 `running` 记录；`HostingStore` 捕获后统一转译为 `TwinAgentAlreadyRunningError`。

#### 显式 `switch: true` 原子切换时序

```mermaid
sequenceDiagram
    autonumber
    participant Client as 控制台 / API
    participant Mgr as AgentHostManager (持 _lifecycle_lock)
    participant Old as 旧运行中 Agent (A)
    participant New as 目标 Agent (B)
    participant DB as HostingStore (runtime.db)

    Client->>Mgr: POST /api/agents/B/start {switch: true}
    Mgr->>DB: 读取 B 配置（校验 B 必须已链接）
    alt B 未链接 (uninstalled / detected)
        Mgr-->>Client: 409 AGENT_NOT_LINKED（不停止 A！）
    else B 已链接
        Mgr->>Old: 优雅停止 A (stdin EOF -> SIGTERM -> SIGKILL -> wait)
        Mgr->>DB: BEGIN IMMEDIATE; UPDATE A SET status='linked_stopped', pid=NULL; COMMIT
        Mgr->>New: 启动 B（拉起进程 / 握手验证）
        alt B 启动成功
            Mgr->>DB: BEGIN IMMEDIATE; UPDATE B SET status='running', pid=..., last_error=''; COMMIT
            Mgr-->>Client: 200 OK {agent: B, switched_from: "A"}
        else B 启动失败
            Mgr->>New: 回收任何残留子进程
            Mgr->>DB: BEGIN IMMEDIATE; UPDATE B SET status='error', pid=NULL, last_error=...; COMMIT
            Note over DB: 此时 A=linked_stopped, B=error, COUNT(running)=0（不变量未被破坏）
            Mgr-->>Client: 502 AGENT_START_FAILED {agent_status: "error", previous_agent_id: "A", previous_agent_status: "linked_stopped"}
        end
    end
```

### 4.5 运行态双模型分流、动态热更新与可观测性（v1.2 新增）

本节落地**硬需求 A（双模型选择）**与**运行态双模型分流可观测要求**，确保消息回复/知识召回链路与个人图谱梳理链路在运行态严格隔离模型，并可被自动化测试直接断言。

#### 4.5.1 双模型角色映射与业务链路划分

| 业务链路 | `model_role` | `AgentRequest.role` | 读取配置槽位 | 产品与界面选型指引 | 典型代码入口 |
| :--- | :---: | :---: | :---: | :--- | :--- |
| **消息回复生成** | `"reply"` | `"im_reply"` | `reply_model` | **建议选择该 Agent 旗舰模型** | `SilenceScheduler._run()` → `AgentRouter.generate()` → `AgentHostManager.generate()` |
| **知识召回处理**（重排 / 总结 / 问答合成） | `"recall"` | `"knowledge_qa"` | `reply_model` | **建议选择该 Agent 旗舰模型** | `Runtime.recall_knowledge()` / `POST /api/knowledge/recall` → `AgentHostManager.generate_for_role("recall", ...)` |
| **个人图谱梳理**（实体 / 关系 / 洞察抽取） | `"graph"` | `"graph_curation"` | `graph_model` | **建议选择最快速和便宜的模型** | `ContextEngine` / `context/curation.py` (`GraphCurator.curate()`) / `Runtime.curate_graph()` / `POST /api/context/curate` → `AgentHostManager.generate_for_role("graph", ...)` |

```mermaid
flowchart LR
    REPLY["消息回复生成\nSilenceScheduler._run()\nmodel_role='reply'"] --> DISPATCH["AgentHostManager\nresolve_model(agent_id, model_role)"]
    RECALL["知识召回处理\nRuntime.recall_knowledge()\nmodel_role='recall'"] --> DISPATCH
    GRAPH["个人图谱梳理\ncontext/curation.py (GraphCurator)\nmodel_role='graph'"] --> DISPATCH

    DISPATCH -->|"reply / recall -> reply_model"| SLOT1["effective_model = row.reply_model"]
    DISPATCH -->|"graph -> graph_model"| SLOT2["effective_model = row.graph_model"]

    SLOT1 & SLOT2 --> TRANS["当前运行中 Agent 传输层\n• CLI: --model / -m <effective_model>\n• ACP: session/prompt model + (session, model) 会话键\n• MA OpenAPI: POST /sessions model.mode\n• Mock: 记录并回传 effective_model"]
    TRANS --> OBS["返回值 & 诊断元数据\nAgentResponse.model_used / model_role / diagnostics\n+ audit.outbound.model_used\n+ host._last_invocations[model_role]"]
```

- **解析规则（`resolve_model_for_role(row, model_role)`）**：
  - `model_role` 若请求未显式传，按 `AgentRequest.role` 自动推导：`"im_reply" -> "reply"`、`"knowledge_qa" -> "recall"`、`"graph_curation" -> "graph"`。
  - `model_role in ("reply", "recall")` → 槽位 `"reply_model"`，读取 `row["reply_model"] or row["model"]`；
  - `model_role == "graph"` → 槽位 `"graph_model"`，读取 `row["graph_model"]`（**严禁把 `graph_model` 静默混读成 `reply_model`**；若 `graph_model` 为空字符串，则不传 `--model`/`model.mode`，由底层 Agent 默认模型兜底，并在 `diagnostics.configured_model` 如实记录 `""`）。
- **Fail-Closed 路由守卫**：
  - 消息回复链路仍受第 5 章连接器独占绑定双闸门保护（须解析到绑定且 `running` 的 Agent）。
  - 知识召回处理（`Runtime.recall_knowledge`）与个人图谱梳理（`Runtime.curate_graph`）不绑定 IM 连接器，直接查找当前分身唯一 `running` 的 Agent（硬约束 1 保证至多 1 个）；若当前无 `running` Agent，立即 fail-closed 抛出 `HostingError(409, "NO_RUNNING_AGENT", "当前分身暂无运行中的 Agent，请先启动已链接的 Agent")`，绝不私自拉起停止态 Agent 或静默降级至 Mock。
  - **个人图谱梳理安全边界（沿用 Markdown 权威原则）**：`context/curation.py` 提取实体/关系/洞察提案时，入参文本须先经 `redact()` 脱敏并受上下文长度上限约束，输出结果仅作为结构化梳理建议返回（不未经主人确认直接覆写权威 Markdown 文件）。

#### 4.5.2 四种传输层的单请求模型透传与热更新机制

1. **单请求透传（`AgentHostManager.generate` 注入解析后的 `effective_model` 与 `effective_role`）**：
   - **CLI（`CLIBackend`）**：
     - `oneshot_exec`：每次 `spawn(prompt, model=effective_model)` 动态构造参数，当 `effective_model` 非空时精确追加 `[model_flag, effective_model]`（`codex` 为 `["-m", effective_model]`，其余 7 类本地 CLI 为 `["--model", effective_model]`）。
     - `stream_json_daemon`：常驻主 worker 进程以 `reply_model` 启动（保持 `pid` 连续性与看门狗行为，兼容既有 T10 `max_turns` 轮换测试）；若某次请求（例如 `model_role="graph"`）解析出的 `effective_model` 与当前常驻 worker 的 `worker_model` 一致（或为空），直接复用常驻 worker；若 `effective_model != worker_model`（典型场景：`graph_model != reply_model`），该请求通过受 `active_subprocesses` 跟踪的单次子进程执行并显式传入 `[model_flag, effective_model]`，确保不破坏主 worker 的 `pid` 稳定性，且 `stop()` 时全量回收。
   - **ACP（`ACPClient`）**：
     - 会话复用键为 `(request.session, effective_model)`；新建会话后若服务端能力支持则调用 `session/set_model` / `session/set_config_option`，并在 `session/prompt` 参数中传入 `"model": effective_model`（非空时）。
   - **千问办公 MA（`MAOpenAPIClient`）**：
     - 会话复用键为 `(request.session, effective_model)`；新建远端会话 `POST /sessions` 时当 `effective_model` 非空传入 `"model": {"mode": effective_model}`（兼容远端 `session-modes` 中的模式值）。
   - **Mock（`MockBackend`）**：
     - 读取 `effective_model`（未配置时按角色取演示默认：`reply`/`recall` → `"mock-flagship"`，`graph` → `"mock-fast"`，或兼容空配置回落 `"mock"` 时在 `diagnostics` 如实标明），将每次调用的 `{trace_id, model_role, model, model_slot, at_ms}` 追加至内存列表 `MockBackend.invocations` 并在响应中返回，便于端到端与单元测试精确断言。

2. **运行态动态热更新（`PATCH /api/agents/{agent_id}/models`）**：
   - 在 `AgentHostManager._lifecycle_lock` 内执行：校验 Agent 已链接（否则 `409 AGENT_NOT_LINKED`），将新的 `reply_model` / `graph_model`（及镜像 `model = reply_model`）原子持久化至 `agent_configs`。
   - 若该 Agent 当前处于 `running`（内存 `_handles[agent_id]` 存在）：
     - 立即更新 `HostedHandle` 上缓存的 `reply_model` 与 `graph_model`（下一次调用立即生效）；
     - 若为 `cli` (`stream_json_daemon`) 且 `reply_model` 较当前常驻 worker 发生变化，同步更新 `CLIBackend.settings.model = reply_model` 并触发受控 `rotate()`（平滑重启主 worker 使用新 `--model`，同步更新 SQLite `pid` 且不触发看门狗误报 `error`）；
     - 若为 `acp` / `ma_openapi` / `oneshot_exec` / `mock`，无需重启进程或断开连接，下一次对应角色调用因会话键/参数携带新 `effective_model` 即刻生效。
   - 通过 `/ws/events` 广播 `agent_models_updated` 事件，通知控制台立即刷新卡片与横幅。

#### 4.5.3 返回值与运行态诊断元数据契约（可观测性）

- **`AgentResponse` 扩展字段（向后兼容）**：
  - `model_used: str`：本次调用实际透传到底层的有效模型 ID/模式（为空配置时回落为 `backend` 默认标识，与 `audit.outbound.model_used` 保持一致）。
  - `model_role: Literal["reply", "recall", "graph", ""] = ""`：本次调用的模型角色。
  - `diagnostics: dict = Field(default_factory=dict)`：非敏感诊断字典，固定包含：
    ```json
    {
      "agent_id": "agy",
      "protocol": "cli",
      "model": "gemini-3-flash",
      "model_role": "graph",
      "model_slot": "graph_model",
      "configured_model": "gemini-3-flash",
      "trace_id": "trace-xxx",
      "latency_ms": 128
    }
    ```
- **运行态最近调用记录（`AgentHostManager._last_invocations`）**：
  - 内存中按 `model_role`（`"reply"` / `"recall"` / `"graph"`）保留最近一次调用的非敏感诊断摘要（绝不存储消息原文或凭据），通过 `active_agent.last_models_used` 暴露给观测接口与自动化测试。
  - `audit.outbound` 表的 `model_used` 字段自动记录消息回复实际使用的 `reply_model`，确保外部代回与审计记录完全一致。

---

## 5. 连接器 1:N 独占绑定与运行时入站路由规则（硬约束 2）

### 5.1 关系模型与独占不变量

```mermaid
erDiagram
    TWIN ||--o{ AGENT_CONFIG : "owns (<=1 running)"
    AGENT_CONFIG ||--o{ CONNECTOR_BINDING : "manages (1:N)"
    CONNECTOR ||--o| CONNECTOR_BINDING : "exclusive owner (1:0..1)"
```

- **独占不变量**：每个 `(twin_id, connector_id)` 在 `connector_agent_bindings` 中受 `UNIQUE(twin_id, connector_id)` 约束，任意时刻至多归属 1 个 `agent_id`。
- **1:N 能力**：同一个 `agent_id`（无论本地 `acp`/`cli`/`mock` 还是云端 `qwenwork-ma`）均可同时拥有多条绑定记录（例如 `agy` 或 `qwenwork-ma` 同时管理 `dingtalk`、`feishu`、`simulator`）。
- **前置条件**：
  - `connector_id` 必须已注册于 `runtime.connectors`（当前为 `simulator`、`dingtalk`、`feishu`），否则返回 `404 UNKNOWN_CONNECTOR`。
  - 目标 `agent_id` 必须已完成链接（`linked_at IS NOT NULL`，即状态为 `linked_stopped`、`running` 或 `error`），若为 `uninstalled` 或 `detected`（含尚未完成首次链接的 `qwenwork-ma`）则返回 `409 AGENT_NOT_LINKED`。

### 5.2 绑定、原子换绑与解绑规则

所有绑定写操作在 `AgentHostManager._lifecycle_lock` + SQLite `BEGIN IMMEDIATE` 事务内执行：

1. **单连接器绑定**（`PUT /api/connectors/{connector_id}/binding` 或 `POST /api/agents/{agent_id}/connectors`）：
   - 若该连接器当前未绑定：`INSERT` 新记录，广播 WS `connector_binding` 事件，返回 `200 OK`。
   - 若该连接器已绑定到**同一** `agent_id`：幂等返回 `200 OK`（`changed: false`）。
   - 若该连接器已绑定到**其他** `current_agent_id`：
     - `reassign == False`（默认）：抛出 `ConnectorAlreadyBoundError` → **HTTP `409 Conflict`**（`code: "CONNECTOR_ALREADY_BOUND"`，携带 `connector_id`、`current_agent_id`、`current_agent_name`）。
     - `reassign == True`：在单事务内原子 `UPDATE connector_agent_bindings SET agent_id=?, updated_at_ms=? WHERE twin_id=? AND connector_id=?`，广播 WS 事件，返回 `200 OK`（附 `previous_agent_id`）。
2. **批量绑定（Agent 视角 `POST /api/agents/{agent_id}/connectors` 传 `connector_ids[]`）**：
   - 采用**全成功或全回滚（All-or-Nothing）**语义。
   - 在单一 `BEGIN IMMEDIATE` 事务中先扫描全部目标 `connector_ids`：若 `reassign=False` 且存在任意已被其他 Agent 占用的连接器，立即中止并回滚，返回 `409 CONNECTOR_ALREADY_BOUND`（顶层包含首个冲突的 `connector_id`/`current_agent_id`/`current_agent_name`，并附完整 `conflicts[]` 列表）；绝不产生部分绑定脏状态。
3. **解绑操作**：
   - Connector 视角 `DELETE /api/connectors/{connector_id}/binding`：删除该连接器的绑定记录（若已未绑定则幂等返回 `200 OK`）。
   - Agent 视角 `DELETE /api/agents/{agent_id}/connectors/{connector_id}`：校验该连接器当前确实归属 `agent_id` 后删除；若当前归属其他 Agent，返回 `409 CONNECTOR_ALREADY_BOUND` 拒绝越权解绑。
4. **解除 Agent 链接时的绑定保护**：
   - `DELETE /api/agents/{agent_id}/link` 默认检查该 Agent 是否仍管理连接器：
     - 若存在绑定且 `force=False`：返回 `409 AGENT_HAS_BOUND_CONNECTORS`（含 `bound_connector_ids`）。
     - 若 `force=True`（且 Agent 非 `running`）：在同一事务中先删除该 Agent 的全部绑定记录，再重置/删除 `agent_configs` 链接记录。

### 5.3 运行时入站消息路由规则（双闸门 Fail-Closed）

```mermaid
flowchart TD
    IN["入站 EventEnvelope\n(simulator / dingtalk / feishu)"] --> DEDUP["1. 审计入库与去重\naudit.inbound(e)"]
    DEDUP --> SIGNAL["2. 自循环检查 / 脱敏 / observe\n处理撤回、本人回复、已读信号"]
    SIGNAL --> FILTER["3. 过滤规则链\n官方号 / 黑白名单 / 工作时段 / 群@"]
    FILTER -->|被过滤| SKIP1["SKIPPED (既有原因码)"]
    FILTER -->|通过过滤| GATE1{"4. 路由闸门 #1 (inbound)\nresolve_route(e.connector_id)"}

    GATE1 -->|无绑定记录| UNBOUND1["audit.decision(stage='route', outcome='SKIPPED',\nreason_code='UNBOUND_CONNECTOR')\n立即返回结构化响应，不入静默队列"]
    GATE1 -->|绑定 Agent 非 running| NOTRUN1["audit.decision(stage='route', outcome='SKIPPED',\nreason_code='BOUND_AGENT_NOT_RUNNING')\n立即返回结构化响应，不入静默队列"]
    GATE1 -->|绑定 Agent 为 running| SILENCE["5. 进入静默窗口\n批次合并 + 媒体预处理 + 预取 + 三段式复检"]

    SILENCE -->|静默到期且无真人介入| GATE2{"6. 路由闸门 #2 (generate 前复检)\nresolve_route(e.connector_id)"}
    GATE2 -->|静默期被解绑| UNBOUND2["audit.decision(stage='route', outcome='SKIPPED',\nreason_code='UNBOUND_CONNECTOR')\n中止发送"]
    GATE2 -->|静默期停止/切换/崩溃| NOTRUN2["audit.decision(stage='route', outcome='SKIPPED',\nreason_code='BOUND_AGENT_NOT_RUNNING')\n中止发送"]
    GATE2 -->|绑定 Agent 仍 running| EXEC["7. 严格定向调用 bound_agent_id\nAgentRequest(agent_id=bound_agent_id, model_role='reply')\n读取 reply_model，禁止静默降级至其他 Agent"]
    EXEC --> SEND["8. 终检并安全外发（audit.outbound 记录 model_used）"]
```

### 5.4 各入口的可观测反馈约定

| 入口 | 当 `UNBOUND_CONNECTOR` 或 `BOUND_AGENT_NOT_RUNNING` 触发时 |
| :--- | :--- |
| **本地模拟器 (`POST /api/simulator/inbound`)** | HTTP `200 OK`，返回 `{"status": "skipped", "reason": "<CODE>", "code": "<CODE>", "connector_id": "simulator", "agent_id": "<id|null>", "agent_status": "<status|null>", "message": "<中文指引>", "trace_id": "<trace_id>"}`；写入 `audit.decisions` 并通过 `/ws/events` 推送；前端弹窗/提示条清晰展示，不进入倒计时 |
| **Webhook (`POST /api/webhooks/{platform}`)** | 返回平台 `{"code": 0}`（避免平台因非 2xx 持续重推风暴）；同时在 `audit.decisions` 落库 `stage="route"`、`outcome="SKIPPED"`、`reason_code="UNBOUND_CONNECTOR" \| "BOUND_AGENT_NOT_RUNNING"` 并推送 `/ws/events`，在控制台实时可见 |
| **长连接流 (`dws` / `feishu_ws`)** | `scheduler.inbound(event)` 同样落库 `decisions` 并推送 `/ws/events`，记录 `UNBOUND_CONNECTOR` / `BOUND_AGENT_NOT_RUNNING`，绝不静默丢弃或错投给其他运行中 Agent |

> **MA 推理期特例可观测反馈**：当绑定并运行中的 `qwenwork-ma` 在 `generate` 阶段遇到远端 `action_required` 或 SSE `content_blocked` 时，`SilenceScheduler._run()` 落库 `stage="generate"`、`outcome="SKIPPED"`、`reason_code="MA_ACTION_REQUIRED" | "MA_CONTENT_BLOCKED"`，并推送 `/ws/events`；零外发，且绝不静默降级至其他本地 Agent。

### 5.5 现有测试兼容性与平滑迁移策略

为保证既有 104 项自动化测试平滑兼容且不弱化任何硬约束，采用以下五项精准兼容设计：

1. **默认工作区引导**：新建工作区初始化 `runtime.db` 时自动链接并启动 `mock`（`status='running'`）且默认绑定 `simulator -> mock`。因此 `test_api.py` 的模拟器端到端测试与 `test_pipeline.py`（全部 15 项模拟器管线测试）**零修改全部通过**。
2. **`AgentRouter.generate` 兼容接缝**：
   - `SilenceScheduler._run()` 经 `resolve_route()` 校验绑定与运行态后，把 `bound_agent_id` 写入 `AgentRequest.agent_id`，仍通过 `await self.router.generate(request)` 发起调用。
   - `AgentRouter.generate(request)` 在绑定了 `host_manager` 且 `request.agent_id` 非空时，**仅**调用 `host_manager.generate(request.agent_id, request)`（不走 `fallback`）；在无 `host_manager`（如 `test_agents.py` 直接实例化 `AgentRouter` 的单元测试）时，维持原有主备与熔断行为。
   - 因此 `test_agents.py` 与 `test_pipeline.py` 中直接 monkeypatch `r.router.generate = AsyncMock(...)` 的测试（`test_guards`、`test_during_inference`、`test_sensitive_response_is_blocked`）**零修改全部通过**。
3. **保留既有 API 响应字段与 `PUT /api/agents`**：
   - `GET /api/agents` / `POST /api/agents/probe` 保留顶层 `items` 与 `routing` 字段，并在其上增量扩展 `twin_id`、`active_agent` 与每项托管/协议/绑定字段；并入 `qwenwork-ma` 后 `items` 总数由 `9` 项增至 `10` 项（8 本地 + `mock` + `qwenwork-ma`）。
   - `PUT /api/agents` 保留为兼容接口（更新 `workspace.yaml` 的 `ws.agents` 并将 profile 参数同步到已链接的 `agent_configs`），保障 `test_api.py::test_isolation_and_routes` 通过。
4. **`test_dws.py` 显式前置适配**：
   - `backend/tests/test_dws.py::test_unread_to_read_aborts_before_reply` 在全新工作区上直接向默认未启用的 `dingtalk` 连接器注入入站事件并断言走到 `silence_expire`。
   - 因硬约束 2 明确禁止对未绑定连接器放行路由（且全新安装下未启用的 `dingtalk` 不应预绑 `mock` 造成真实配置阻力），实现时需在该测试中补充 1 行前置绑定：`runtime.hosting.bind_connector("dingtalk", "mock")`。同时在 `test_agent_hosting.py` 中独立验证未绑定的 `dingtalk` 必然返回 `UNBOUND_CONNECTOR`。
5. **`test_api.py` 底座数量断言同步更新**：
   - `backend/tests/test_api.py` 中对 `GET /api/agents` 与 `POST /api/agents/probe` 的 `len(items)` 断言同步由 `9` 更新为 `10`（反映固定可配置底座 `qwenwork-ma` 的原生并入）。
6. **v1.2 双模型与实时拉取向后兼容（保障既有 162 项测试零回归）**：
   - `AgentLinkInput` 中 `reply_model` 与 `graph_model` 均为可选字段（默认 `""`）；v1.1 已有测试调用 `POST /api/agents/{id}/link` 不传双模型时完全兼容通过，且仅在校验成功后执行异步/受控超时的真实模型探测（若假脚本未实现 `models` 子命令则诚实返回 `available_models: []`，绝不导致 `/link` 失败或挂起）。
   - `runtime.db` Schema v2 → v3 使用幂等 `ALTER TABLE` 迁移，不破坏 `SCHEMA_V1` → `SCHEMA_V2` → `SCHEMA_V3` 升级链测试；`GET /api/agents` 在保留全部 v1.1 顶层与单卡片字段的前提下增量追加 `reply_model`、`graph_model` 与 `model_catalog`。

---

## 6. 完整 REST API 与 WebSocket 契约

所有 `/api/*` 接口继续支持 `?workspace=<id>` 查询参数（省略时默认 `settings.config.default_workspace`，即 `"default"`），并受现有同源校验、Host 白名单与 JSON Content-Type 中间件保护。

### 6.1 统一错误响应与错误码表

所有业务错误返回 JSON 均**同时包含 `detail`（兼容前端通用 Toast）与 `code`、`message` 及结构化上下文字段**：

| HTTP | `code` | 触发场景 | 附加字段 |
| :---: | :--- | :--- | :--- |
| `409` | `TWIN_AGENT_ALREADY_RUNNING` | 尝试启动 Agent，但当前分身已有另一 Agent 处于 `running` 且未传 `switch: true` | `twin_id`, `running_agent_id`, `running_agent_name`, `requested_agent_id`, `message` |
| `409` | `CONNECTOR_ALREADY_BOUND` | 尝试绑定已被其他 Agent 占用的连接器且未传 `reassign: true`（或 Agent 视角解绑非己方连接器） | `twin_id`, `connector_id`, `current_agent_id`, `current_agent_name`, `requested_agent_id`, `conflicts` (批量时), `message` |
| `409` | `AGENT_RUNNING_MUST_STOP` | 对处于 `running` 状态的 Agent 执行编辑链接或解除链接 | `twin_id`, `agent_id`, `status`, `message` |
| `409` | `AGENT_NOT_LINKED` | 尝试启动未链接的 Agent，或尝试将连接器绑定至未链接的 Agent | `twin_id`, `agent_id`, `status`, `message` |
| `409` | `AGENT_HAS_BOUND_CONNECTORS` | 尝试解除仍管理着连接器的 Agent 且未传 `force: true` | `twin_id`, `agent_id`, `bound_connector_ids`, `message` |
| `409` | `NO_RUNNING_AGENT` | **[v1.2]** 触发知识召回处理（`POST /api/knowledge/recall`）或个人图谱梳理（`POST /api/context/curate`）时，当前分身无处于 `running` 状态的 Agent | `twin_id`, `model_role`, `message` |
| `400` | `UNSUPPORTED_PROTOCOL` | 选择了该 Agent 不支持的 `protocol` 或 `cli_mode` | `agent_id`, `protocol`, `supported_protocols`, `supported_cli_modes`, `message` |
| `400` | `HANDSHAKE_FAILED` | 首次链接 / 编辑 / 测试校验时：ACP `initialize` 失败、CLI 连通性校验失败，或 MA OpenAPI 校验失败（环境变量未配置、401/403/404、`allowed=false`、远端 Agent 已归档、请求超时） | `agent_id`, `protocol`, `reason`, `stderr_tail` (本地), `token_configured` (MA), `upstream_code` / `upstream_trace_id` (MA，可选且已脱敏), `message` |
| `502` | `AGENT_START_FAILED` | 启动托管进程或 MA 逻辑运行态就绪校验失败（含 Token 环境变量缺失、目标归档/不可达及 `switch: true` 切换后新 Agent 启动失败，新 Agent 已落 `error` 态） | `twin_id`, `agent_id`, `agent_status` (`"error"`), `previous_agent_id`, `previous_agent_status`, `reason`, `message` |
| `404` | `UNKNOWN_AGENT` / `UNKNOWN_CONNECTOR` / `UNKNOWN_WORKSPACE` | 路径或参数中的 ID 不存在 | `resource_id`, `message` |

#### 409 错误响应示例

**1) 硬约束 1 冲突（`TWIN_AGENT_ALREADY_RUNNING`）**：
```json
{
  "detail": "当前分身已有运行中的 Agent（agy），请先停止或传入 switch=true 进行切换",
  "code": "TWIN_AGENT_ALREADY_RUNNING",
  "twin_id": "default",
  "running_agent_id": "agy",
  "running_agent_name": "agy",
  "requested_agent_id": "codex",
  "message": "当前分身已有运行中的 Agent（agy），请先停止或确认切换"
}
```

**2) 硬约束 2 冲突（`CONNECTOR_ALREADY_BOUND`）**：
```json
{
  "detail": "连接器 dingtalk 已被 Agent agy 独占绑定，如需换绑请传入 reassign=true",
  "code": "CONNECTOR_ALREADY_BOUND",
  "twin_id": "default",
  "connector_id": "dingtalk",
  "current_agent_id": "agy",
  "current_agent_name": "agy",
  "requested_agent_id": "codex",
  "conflicts": [
    {
      "connector_id": "dingtalk",
      "current_agent_id": "agy",
      "current_agent_name": "agy"
    }
  ],
  "message": "连接器 dingtalk 当前由 agy 管理，确认后可原子换绑至 Codex"
}
```

### 6.2 Agent 探测、链接与托管控制接口

#### 1. `GET /api/agents`、`GET /api/agents/{agent_id}`（v1.2 新增）& `POST /api/agents/probe`

- `GET /api/agents`：返回当前分身的完整 Agent 视图（共 10 项：8 本地 + `mock` + `qwenwork-ma`，融合探测快照、持久化链接配置、实时托管态、只读 `token_configured` 状态位、**[v1.2] 当前 `reply_model` / `graph_model`、最近探测的 `model_catalog` 摘要状态**与已管理连接器）。
- **`GET /api/agents/{agent_id}`（v1.2 新增）**：返回单个 Agent 的完整状态对象（结构同 `GET /api/agents` 的单项，顶层附 `twin_id`，含当前 `reply_model`、`graph_model`、`link_config`、`model_catalog` 摘要/状态、`runtime` 与 `bound_connectors`）；未知 ID 返回 `404 UNKNOWN_AGENT`。
- `POST /api/agents/probe`：主动触发全量本机重新探测（含 ACP `initialize` 握手探测与 CLI 模式判定），更新 `agent_probe_snapshots`、失效内存模型列表缓存并同步本地 Agent 的 `uninstalled <-> detected` 状态；`qwenwork-ma` 固定保持 `detected`（未链接时）且不发起任何外网请求，仅刷新只读 `token_configured` 状态位。返回与 `GET /api/agents` 相同结构。

响应 `200 OK`（示例同时展示本地已运行 Agent 与固定可配置项 `qwenwork-ma`；**所有接口严禁返回 MA Token 原值，且从未探测时不捏造静态模型列表**）：
```json
{
  "twin_id": "default",
  "active_agent": {
    "id": "agy",
    "display_name": "agy",
    "status": "running",
    "protocol": "acp",
    "cli_mode": null,
    "hosted_mode": "subprocess",
    "pid": 48210,
    "started_at_ms": 1797820000000,
    "uptime_sec": 342,
    "reply_model": "gemini-3-pro",
    "graph_model": "gemini-3-flash",
    "last_models_used": {
      "reply": { "model": "gemini-3-pro", "model_role": "reply", "at_ms": 1797820210000 },
      "graph": { "model": "gemini-3-flash", "model_role": "graph", "at_ms": 1797820280000 }
    },
    "bound_connectors": ["dingtalk", "feishu"]
  },
  "items": [
    {
      "id": "agy",
      "display_name": "agy",
      "binary": "agy",
      "installed": true,
      "available": true,
      "path": "/usr/local/bin/agy",
      "version": "1.6.1",
      "protocol": "acp",
      "template": false,
      "reason": "",
      "supports_json": true,
      "supports_sandbox": true,
      "supported_protocols": ["acp", "cli"],
      "supported_cli_modes": ["stream_json_daemon", "oneshot_exec"],
      "recommended_protocol": "acp",
      "recommended_cli_mode": "stream_json_daemon",
      "acp_command": ["/usr/local/bin/agy", "acp", "--stdio", "--sandbox"],
      "acp_info": {
        "protocol_version": 1,
        "agent_info": { "name": "ACP Server", "version": "1.6.1" },
        "capabilities": { "loadSession": true, "promptImage": true }
      },
      "token_configured": null,
      "ma_info": {},
      "status": "running",
      "linked": true,
      "reply_model": "gemini-3-pro",
      "graph_model": "gemini-3-flash",
      "model_catalog": {
        "available_models_count": 2,
        "model_list_source": "cli_command",
        "model_list_status": "ok",
        "model_list_message": "已通过 agy models 实时获取到 2 个可用模型",
        "fetched_at": 1797819801000,
        "recommended_reply_model": "gemini-3-pro",
        "recommended_graph_model": "gemini-3-flash"
      },
      "link_config": {
        "protocol": "acp",
        "cli_mode": null,
        "binary_path": "/usr/local/bin/agy",
        "command_args": [],
        "model": "gemini-3-pro",
        "reply_model": "gemini-3-pro",
        "graph_model": "gemini-3-flash",
        "reasoning_effort": "high",
        "workdir": "",
        "env_passthrough": ["GEMINI_API_KEY"],
        "base_url": "",
        "workspace_id": "",
        "remote_agent_id": "",
        "token_env_var": "",
        "token_configured": null,
        "max_turns": 25,
        "timeout_sec": 45.0,
        "linked_at": 1797819800000,
        "last_probe_at": 1797819900000,
        "last_error": ""
      },
      "runtime": {
        "hosted_mode": "subprocess",
        "pid": 48210,
        "started_at_ms": 1797820000000,
        "uptime_sec": 342
      },
      "bound_connectors": ["dingtalk", "feishu"]
    },
    {
      "id": "qwenwork-ma",
      "display_name": "千问办公 MA",
      "binary": "云端 OpenAPI",
      "installed": true,
      "available": true,
      "path": null,
      "version": "",
      "protocol": "ma_openapi",
      "template": false,
      "reason": "",
      "supports_json": true,
      "supports_sandbox": false,
      "supported_protocols": ["ma_openapi"],
      "supported_cli_modes": [],
      "recommended_protocol": "ma_openapi",
      "recommended_cli_mode": null,
      "acp_command": [],
      "acp_info": {},
      "token_configured": false,
      "ma_info": {
        "default_base_url": "https://managed-agent.qwenwork.cn/v1/managed-agent",
        "default_token_env_var": "MA_WORKSPACE_TOKEN"
      },
      "status": "detected",
      "linked": false,
      "reply_model": "",
      "graph_model": "",
      "model_catalog": null,
      "link_config": null,
      "runtime": null,
      "bound_connectors": []
    }
  ],
  "routing": {
    "primary": "mock",
    "fallback": null,
    "profiles": {}
  }
}
```
> 当 `qwenwork-ma` 完成首次链接后，`status` 变为 `"linked_stopped"`（启动后为 `"running"`，`runtime` 为 `{"hosted_mode": "logical", "pid": null, "started_at_ms": ..., "uptime_sec": ...}`），`link_config` 返回 `{"protocol": "ma_openapi", "cli_mode": null, "base_url": "...", "workspace_id": "...", "remote_agent_id": "...", "token_env_var": "MA_WORKSPACE_TOKEN", "token_configured": true, "max_turns": 25, "timeout_sec": 45.0, ...}`；`token_configured` 由服务端按当前环境实时计算，**严禁包含明文 Token**。

#### 2. `POST /api/agents/{agent_id}/verify`（握手 / 连通性预检，不落库）

请求体（与 `link` 共用 `AgentLinkInput` Schema）：

- **本地 ACP / CLI 请求示例**：
```json
{
  "protocol": "acp",
  "cli_mode": null,
  "binary_path": "/usr/local/bin/agy",
  "command_args": [],
  "model": "",
  "reasoning_effort": "high",
  "workdir": "/path/to/demo-project",
  "env_passthrough": ["GEMINI_API_KEY"],
  "max_turns": 25,
  "timeout_sec": 45
}
```

- **千问办公 MA OpenAPI 请求示例**（`agent_id = "qwenwork-ma"`）：
```json
{
  "protocol": "ma_openapi",
  "base_url": "https://managed-agent.qwenwork.cn/v1/managed-agent",
  "workspace_id": "8a6d5c30-1e77-4a2b-9f04-15ce7b2d9a61",
  "remote_agent_id": "7f0d2c3e-91ab-4d5e-8c17-2b6a4f9e0d31",
  "token_env_var": "MA_WORKSPACE_TOKEN",
  "max_turns": 25,
  "timeout_sec": 45
}
```

响应 `200 OK`（ACP 示例）：
```json
{
  "ok": true,
  "agent_id": "agy",
  "protocol": "acp",
  "cli_mode": null,
  "binary_path": "/usr/local/bin/agy",
  "version": "1.6.1",
  "latency_ms": 184,
  "handshake": {
    "protocol_version": 1,
    "agent_info": { "name": "ACP Server", "version": "1.6.1" },
    "agent_capabilities": { "loadSession": true }
  }
}
```

响应 `200 OK`（MA OpenAPI 示例）：
```json
{
  "ok": true,
  "agent_id": "qwenwork-ma",
  "protocol": "ma_openapi",
  "cli_mode": null,
  "binary_path": "",
  "version": "1",
  "latency_ms": 215,
  "token_configured": true,
  "handshake": {
    "base_url": "https://managed-agent.qwenwork.cn/v1/managed-agent",
    "workspace_id": "8a6d5c30-1e77-4a2b-9f04-15ce7b2d9a61",
    "access_checked": true,
    "access_allowed": true,
    "remote_agent": {
      "id": "7f0d2c3e-91ab-4d5e-8c17-2b6a4f9e0d31",
      "name": "经营分析助手",
      "version": 1,
      "agent_version_id": "6b8c3e41-2206-48de-a465-178ef71c906f",
      "model_mode": "performance",
      "archived": false
    }
  }
}
```
> 若 `/verify` 省略 `remote_agent_id`，则通过 `GET /agents?workspace_id=...` 校验空间可读性并在 `handshake.available_agents` 返回摘要列表；但 `POST/PUT /link` 时 `remote_agent_id` 必填。任何失败（含无真实 Token、401/403/404、`allowed=false`、Agent 已归档或超时）均返回 `400 HANDSHAKE_FAILED`、`400 UNSUPPORTED_PROTOCOL` 或 `422`，且**绝不回显 Token**。

#### 3. `POST /api/agents/{agent_id}/link`（首次配置链接）

- 请求体：`AgentLinkInput`（同上；`qwenwork-ma` 必填 `base_url`、`workspace_id`、`remote_agent_id`、`token_env_var`；**[v1.2]** 可选传入 `reply_model` 与 `graph_model`，兼容保留旧字段 `model`）。
- 行为：执行真实协议握手或 MA 只读校验，成功后持久化配置并置状态为 `linked_stopped`；**[v1.2] 紧接自动执行一次实时模型列表探测（等价 `?refresh=true`），刷新内存缓存并写入 `model_catalog_json`**，返回完整 `model_catalog` 供前端在连接成功后直接选择 `reply_model` 与 `graph_model`；校验失败不落库（`qwenwork-ma` 保持 `detected`）；若该 Agent 当前为 `running`，返回 `409 AGENT_RUNNING_MUST_STOP`。
- 响应 `200 OK`：`{"agent": <AgentItem>, "handshake": <HandshakeResult>, "model_catalog": <ModelCatalogResult>}`。
  > 说明：`POST /api/agents/{agent_id}/verify` 校验通过时亦可附带返回 `model_catalog`（通过当次传入的连接参数实时探测，不落库），便于首次链接弹窗在点击「测试握手/测试连接」后即时预览真实模型下拉选项。

#### 4. `PUT /api/agents/{agent_id}/link`（编辑链接配置）

- 请求体：`AgentLinkInput`（含可选 `reply_model`、`graph_model`）。
- 行为：若状态为 `running` 返回 `409 AGENT_RUNNING_MUST_STOP`（仅修改双模型时请改用无需停机的 `PATCH /api/agents/{agent_id}/models`）；否则重新执行协议握手或 MA 只读校验，成功后更新持久化配置并刷新实时模型列表，若原状态为 `error` 则恢复为 `linked_stopped` 并清空 `last_error`。
- 响应 `200 OK`：`{"agent": <AgentItem>, "handshake": <HandshakeResult>, "model_catalog": <ModelCatalogResult>}`。

#### 5. `DELETE /api/agents/{agent_id}/link`（解除链接）

- 查询参数：`?force=false`（默认 `false`）。
- 行为：
  - 若 `running` → `409 AGENT_RUNNING_MUST_STOP`。
  - 若仍绑定连接器且 `force=false` → `409 AGENT_HAS_BOUND_CONNECTORS`。
  - 否则（若 `force=true` 则原子解绑其全部连接器）删除持久化链接配置（含 MA 配置列与可选远端会话软归档清理），按探测态回退至 `detected`（`qwenwork-ma` 恒回退至 `detected`，绝不退回 `uninstalled`）或 `uninstalled`。
- 响应 `200 OK`：
```json
{
  "ok": true,
  "agent_id": "agy",
  "status": "detected",
  "unbound_connectors": ["dingtalk"]
}
```

#### 6. `POST /api/agents/{agent_id}/start`（启动托管 / 原子切换）

请求体（可省略或传空体，后端声明 `body: StartRequest | None = None`，默认 `{"switch": false}`）：
```json
{
  "switch": false
}
```

- 响应 `200 OK`：
```json
{
  "ok": true,
  "twin_id": "default",
  "already_running": false,
  "switched_from": null,
  "agent": { "...": "AgentItem (status=running)" }
}
```
- 冲突返回 `409 TWIN_AGENT_ALREADY_RUNNING`（`switch=false` 且已有其他运行中 Agent，本地与 `qwenwork-ma` 均受同一硬约束 1 保护）或 `409 AGENT_NOT_LINKED`；启动失败返回 `502 AGENT_START_FAILED`（同时该 Agent 已落库 `status="error"`）。

#### 7. `POST /api/agents/{agent_id}/stop`（停止托管）

- 请求体：无需请求体（允许空体或 `{}`）。
- 行为：优雅停止托管子进程或逻辑运行态（`running -> linked_stopped`），或清理异常态（`error -> linked_stopped`）；若已是 `linked_stopped` 则幂等返回 `200 OK`。对 `qwenwork-ma` 停止时立即向所有在途轮次调用 `POST /sessions/{session_id}/cancel` 并关闭 HTTP 客户端。已进入 IM `send_reply` 外发阶段的回复不依赖 Agent 且继续完成投递；处于 `generate` 推理阶段的请求将被安全取消且不外发。
- 响应 `200 OK`：`{"ok": true, "twin_id": "default", "agent": <AgentItem>}`。

#### 8. `GET /api/agents/{agent_id}/models`（v1.2 实时获取 / 刷新可用模型列表）

- 查询参数：
  - `refresh: bool = false`：`false` 时优先命中未过期的内存缓存（且配置指纹未变更），未命中则实时探测；`true` 时强制跳过缓存重新实时探测。
  - `workspace: str | None = None`（全站统一工作区参数）。
- 行为：严格按 3.7 节三协议/Mock 顺序从目标 Agent 实时获取真实模型清单，刷新内存缓存并在已链接时同步写入 `agent_configs.model_catalog_json`。未知 `agent_id` 返回 `404 UNKNOWN_AGENT`。**严禁在探测为空或失败时填充硬编码模型列表伪装成功。**
- 响应 `200 OK`（场景 A：成功实时获取，以 `agy` CLI 为例）：
  ```json
  {
    "twin_id": "default",
    "agent_id": "agy",
    "reply_model": "gemini-3-pro",
    "graph_model": "gemini-3-flash",
    "available_models": [
      {
        "id": "gemini-3-pro",
        "label": "Gemini 3 Pro",
        "description": "",
        "tier_hint": "flagship",
        "is_default": true,
        "raw_source": "cli_command"
      },
      {
        "id": "gemini-3-flash",
        "label": "Gemini 3 Flash",
        "description": "",
        "tier_hint": "fast",
        "is_default": false,
        "raw_source": "cli_command"
      }
    ],
    "model_list_source": "cli_command",
    "model_list_status": "ok",
    "model_list_message": "已通过 agy models 实时获取到 2 个可用模型",
    "fetched_at": 1797820500000,
    "cached": false,
    "recommended_reply_model": "gemini-3-pro",
    "recommended_graph_model": "gemini-3-flash"
  }
  ```
- 响应 `200 OK`（场景 B：该 CLI 未提供模型查询接口，诚实返回空列表与 `null` 推荐）：
  ```json
  {
    "twin_id": "default",
    "agent_id": "dsh",
    "reply_model": "",
    "graph_model": "",
    "available_models": [],
    "model_list_source": "unavailable",
    "model_list_status": "unsupported",
    "model_list_message": "未从该 Agent 获取到模型列表（当前 CLI 未提供模型查询接口），请手动输入模型 ID 或点击重新获取",
    "fetched_at": 1797820510000,
    "cached": false,
    "recommended_reply_model": null,
    "recommended_graph_model": null
  }
  ```
  > 注：千问办公 MA 成功调用 `GET /session-modes` 时返回 `model_list_source: "ma_openapi_session_modes"`（仅命中 `GET /agents/{id}` 的 `model.mode` 时返回 `"ma_openapi_agent"`）；`mock` 返回内置演示项并诚实标记 `model_list_source: "mock_demo"`。

#### 9. `PATCH /api/agents/{agent_id}/models`（v1.2 更新双模型配置并同步运行态）

- 请求体（`AgentModelsUpdateInput`，至少传入 `reply_model` 或 `graph_model` 之一；支持传空串 `""` 重置为底层默认；支持从下拉列表点选或任意手动输入的合法 `Param` 模型 ID）：
  ```json
  {
    "reply_model": "gemini-3-pro",
    "graph_model": "gemini-3-flash"
  }
  ```
- 行为：
  - 允许在 `linked_stopped`、`running` 与 `error` 状态下随时调用；未链接（`uninstalled` / `detected`）返回 `409 AGENT_NOT_LINKED`；含明文 Token 或非法字符返回 `422` 且不回显输入。
  - 在 `_lifecycle_lock` 与 SQLite 事务内原子更新 `agent_configs`（`reply_model`、`graph_model` 及兼容镜像列 `model = reply_model`）。
  - 若当前处于 `running`，立即按 4.5.2 节同步至内存运行态（`stream_json_daemon` 在 `reply_model` 变化时执行受控 `rotate()`；`acp` / `ma_openapi` / `oneshot_exec` / `mock` 即刻在下次请求生效），并广播 WS `agent_models_updated`。
- 响应 `200 OK`：
  ```json
  {
    "ok": true,
    "twin_id": "default",
    "agent_id": "agy",
    "reply_model": "gemini-3-pro",
    "graph_model": "gemini-3-flash",
    "synced_to_runtime": true,
    "agent": { "...": "AgentItem (含更新后的 reply_model / graph_model)" }
  }
  ```

### 6.3 连接器 1:N 独占绑定接口（双视角）

#### A. Connector 视角

1. **`GET /api/connectors`**（兼容扩展）
   响应 `200 OK`（JSON 数组）：
   ```json
   [
     {
       "id": "dingtalk",
       "available": true,
       "capabilities": {
         "personal_identity": true,
         "bot_identity": false,
         "supports_read_status": true,
         "supports_unread_safe_history": true,
         "supports_quote_reply": true,
         "supports_recall_event": true,
         "supports_interactive_card": false,
         "supports_media_download": true
       },
       "config": { "enabled": true, "mode": "dws" },
       "binding": {
         "connector_id": "dingtalk",
         "agent_id": "agy",
         "agent_name": "agy",
         "agent_status": "running",
         "agent_protocol": "acp",
         "bound_at_ms": 1797820100000,
         "routable": true,
         "route_block_reason": null
       }
     },
     {
       "id": "feishu",
       "available": false,
       "capabilities": { "...": "..." },
       "config": { "enabled": false, "mode": "webhook" },
       "binding": {
         "connector_id": "feishu",
         "agent_id": null,
         "agent_name": null,
         "agent_status": null,
         "agent_protocol": null,
         "bound_at_ms": null,
         "routable": false,
         "route_block_reason": "UNBOUND_CONNECTOR"
       }
     }
   ]
   ```
   > 说明：`binding.agent_protocol` 覆盖全部四种协议（`"acp" | "cli" | "mock" | "ma_openapi"`）；当连接器绑定至 `qwenwork-ma` 时，`agent_name` 为 `"千问办公 MA"`、`agent_protocol` 为 `"ma_openapi"`。

2. **`GET /api/connectors/{connector_id}/binding`**
   响应 `200 OK`：返回上述单个 `binding` 对象（未绑定时 `agent_id: null`、`route_block_reason: "UNBOUND_CONNECTOR"`）。

3. **`PUT /api/connectors/{connector_id}/binding`**（绑定 / 换绑）
   请求体：
   ```json
   {
     "agent_id": "codex",
     "reassign": false
   }
   ```
   响应 `200 OK`：
   ```json
   {
     "ok": true,
     "twin_id": "default",
     "changed": true,
     "previous_agent_id": null,
     "binding": {
       "connector_id": "dingtalk",
       "agent_id": "codex",
       "agent_name": "Codex",
       "agent_status": "linked_stopped",
       "agent_protocol": "cli",
       "bound_at_ms": 1797820200000,
       "routable": false,
       "route_block_reason": "BOUND_AGENT_NOT_RUNNING"
     }
   }
   ```
   冲突返回 `409 CONNECTOR_ALREADY_BOUND` 或 `409 AGENT_NOT_LINKED`。

4. **`DELETE /api/connectors/{connector_id}/binding`**（解绑）
   响应 `200 OK`：
   ```json
   {
     "ok": true,
     "twin_id": "default",
     "connector_id": "dingtalk",
     "previous_agent_id": "codex"
   }
   ```

#### B. Agent 视角

1. **`GET /api/agents/{agent_id}/connectors`**
   响应 `200 OK`：
   ```json
   {
     "twin_id": "default",
     "agent_id": "agy",
     "agent_status": "running",
     "items": [
       {
         "connector_id": "dingtalk",
         "available": true,
         "bound_at_ms": 1797820100000,
         "routable": true,
         "route_block_reason": null
       }
     ]
   }
   ```

2. **`POST /api/agents/{agent_id}/connectors`**（单个或批量原子绑定）
   请求体（`connector_id` 与 `connector_ids` 二选一，至少传一个）：
   ```json
   {
     "connector_ids": ["dingtalk", "feishu"],
     "reassign": false
   }
   ```
   响应 `200 OK`：
   ```json
   {
     "ok": true,
     "twin_id": "default",
     "agent_id": "agy",
     "bound_connectors": ["dingtalk", "feishu"],
     "reassigned": [
       { "connector_id": "dingtalk", "previous_agent_id": "codex" }
     ]
   }
   ```
   冲突返回 `409 CONNECTOR_ALREADY_BOUND`（整个批次原子回滚）或 `409 AGENT_NOT_LINKED`。

3. **`DELETE /api/agents/{agent_id}/connectors/{connector_id}`**（解绑指定连接器）
   响应 `200 OK`：`{"ok": true, "twin_id": "default", "agent_id": "agy", "connector_id": "dingtalk"}`；若该连接器归属其他 Agent 则返回 `409 CONNECTOR_ALREADY_BOUND`。

### 6.4 健康总览与 WebSocket 事件扩展

- **`GET /api/health` 新增字段**（保留全部既有字段）：
  ```json
  {
    "status": "ok",
    "workspace_id": "default",
    "twin_id": "default",
    "display_name": "默认工作区",
    "primary": "mock",
    "active_agent": {
      "id": "agy",
      "display_name": "agy",
      "status": "running",
      "protocol": "acp",
      "cli_mode": null,
      "hosted_mode": "subprocess",
      "pid": 48210,
      "started_at_ms": 1797820000000,
      "uptime_sec": 342,
      "reply_model": "gemini-3-pro",
      "graph_model": "gemini-3-flash",
      "last_models_used": {}
    },
    "managed_connectors": [
      {
        "connector_id": "dingtalk",
        "available": true,
        "agent_id": "agy",
        "agent_name": "agy",
        "agent_protocol": "acp",
        "agent_status": "running",
        "routable": true,
        "route_block_reason": null
      }
    ],
    "pending": 0,
    "counts": { "events": 0, "decisions": 0, "sent": 0, "aborted": 0, "skipped": 0, "feedback": 0 },
    "graph": { "entities": 19, "relationships": 12, "warnings": [] },
    "vault_path": "/path/to/vault"
  }
  ```
  > 当运行中 Agent 为 `qwenwork-ma` 时，`active_agent` 返回 `{"id": "qwenwork-ma", "display_name": "千问办公 MA", "status": "running", "protocol": "ma_openapi", "cli_mode": null, "hosted_mode": "logical", "pid": null, "started_at_ms": ..., "uptime_sec": ...}`。
- **`/ws/events` 新增实时事件类型**（由 `runtime.publish()` 广播，前端 `useEvents()` 收到后自动触发页面数据刷新）：
  - `{"type": "agent_state", "twin_id": "default", "agent_id": "agy", "status": "running", "protocol": "acp", "pid": 48210, "last_error": ""}`（`qwenwork-ma` 启动时 `protocol: "ma_openapi", pid: null`）
  - `{"type": "connector_binding", "twin_id": "default", "connector_id": "dingtalk", "agent_id": "agy", "previous_agent_id": null}`
  - `{"type": "agent_action_required", "twin_id": "default", "agent_id": "qwenwork-ma", "session_id": "...", "turn_id": "...", "tool_call_id": "...", "summary": "<脱敏摘要>", "trace_id": "..."}`（MA 触发 `action_required` 时实时推送，严禁静默吞掉）
  - `{"type": "agent_models_updated", "twin_id": "default", "agent_id": "agy", "reply_model": "gemini-3-pro", "graph_model": "gemini-3-flash", "synced_to_runtime": true}`（**[v1.2]** 双模型更新并同步运行态后实时推送）

### 6.5 双模型运行态触发与诊断接口（v1.2 新增）

为使知识召回处理与个人图谱梳理两条核心业务链路具备明确可控的运行态入口与可观测诊断契约（可直接被前端工作台与自动化测试调用断言），新增以下两个受同源与 JSON 校验保护的接口：

1. **`POST /api/knowledge/recall`**（知识召回/重排/总结处理 → 严格使用 `reply_model`）
   - 请求体：`{"query": "季度交付边界", "zone": "owner_self", "limit": 5}`
   - 行为：先经 `KnowledgeIndex.search(query, zone, limit)` 检索允许披露域的片段，再以 `AgentRequest(role="knowledge_qa", model_role="recall", ...)` 调用当前分身运行中 Agent 的 **`reply_model`** 进行召回重排与总结；无运行中 Agent 返回 `409 NO_RUNNING_AGENT`。
   - 响应 `200 OK`：
     ```json
     {
       "ok": true,
       "twin_id": "default",
       "answer": "...",
       "citations": ["chunk-1"],
       "items": [{ "...": "召回片段摘要" }],
       "agent_id": "agy",
       "protocol": "acp",
       "model": "gemini-3-pro",
       "model_role": "recall",
       "model_slot": "reply_model",
       "diagnostics": {
         "agent_id": "agy",
         "protocol": "acp",
         "model": "gemini-3-pro",
         "model_role": "recall",
         "model_slot": "reply_model",
         "configured_model": "gemini-3-pro",
         "trace_id": "...",
         "latency_ms": 140
       }
     }
     ```

2. **`POST /api/context/curate`**（个人图谱梳理/实体与关系洞察抽取 → 严格使用 `graph_model`）
   - 请求体：`{"source_text": "本周与张伟确认了 Q3 试点里程碑...", "focus": "entities_and_relations"}`（`source_text` 入参经 `redact()` 脱敏并受长度上限限制）
   - 行为：调用 `context/curation.py`（`GraphCurator.curate()`），结合当前图谱上下文构造 `AgentRequest(role="graph_curation", model_role="graph", ...)`，强制读取当前分身运行中 Agent 的 **`graph_model`** 并透传至底层协议（CLI `--model`/`-m`、ACP `session/prompt` `model`、MA `POST /sessions` `model.mode`、Mock 记录），仅返回结构化梳理建议（不自动改写权威 Markdown）；无运行中 Agent 返回 `409 NO_RUNNING_AGENT`。
   - 响应 `200 OK`：
     ```json
     {
       "ok": true,
       "twin_id": "default",
       "summary": "...",
       "proposals": {
         "entities": [],
         "relationships": [],
         "insights": []
       },
       "agent_id": "agy",
       "protocol": "acp",
       "model": "gemini-3-flash",
       "model_role": "graph",
       "model_slot": "graph_model",
       "diagnostics": {
         "agent_id": "agy",
         "protocol": "acp",
         "model": "gemini-3-flash",
         "model_role": "graph",
         "model_slot": "graph_model",
         "configured_model": "gemini-3-flash",
         "trace_id": "...",
         "latency_ms": 92
       }
     }
     ```

---

## 7. 前端 UI 交互与组件设计

### 7.1 视觉规范与 Design System 继承

严格沿用 `frontend/src/style.css` 既有浅色设计语言，不引入第三方重型组件库：
- **画布与卡片**：画布 `#f6f7fb`（`--back`），白色卡片 `#ffffff`，细描边 `1px solid #e5e8f0`（`--line`），圆角 `14px`。
- **语义色标**：
  - `running`（运行中）：`.tag.green` + 呼吸圆点 `.dot`
  - `linked_stopped`（已链接·已停止）：`.tag.purple`
  - `detected`（已识别未链接）：`.tag.blue`（补充 `.tag.blue { color: var(--accent); background: var(--tint); }`）
  - `error`（异常）：`.tag.red`
  - `uninstalled`（未识别）：默认浅灰 `.tag`
  - 协议标签：`ACP` 用 `.tag.purple`，`CLI (常驻)` / `CLI (单次)` 用 `.tag.blue`，`MA OpenAPI` 用 `.tag.teal`（新增 `.tag.teal { color: #0f766e; background: #e6f7f5; }`），`Mock` 用默认 `.tag`。
  - Token 状态胶囊（仅 MA）：`Token 已配置` 用 `.tag.green`，`Token 未配置` 用 `.tag.amber`（或默认灰），**绝不展示明文输入框或明文密钥回显**。
  - **[v1.2] 双模型与模型来源徽标**：沿用浅色工作台语义（白色底卡 `#ffffff`、`1px solid var(--line)`、`14px` 圆角）：`回复/召回模型` 芯片采用 `.tag.purple`（旗舰标识），`图谱模型` 芯片采用 `.tag.teal`（快速经济标识）；模型列表来源徽标按真实来源诚实标注（如 `ACP 协议`、`CLI 命令`、`本地缓存`、`MA Session Modes`、`Mock 演示`、`未获取到`），异常/空列表提示条沿用 `.host-note` 浅琥珀/浅灰柔和底色。
- **结构化错误处理（`frontend/src/ui.tsx`）**：
  ```ts
  export class ApiError extends Error {
    status: number;
    code: string;
    payload: Record<string, unknown>;
    constructor(status: number, payload: Record<string, unknown>) {
      super(String(payload.detail || payload.message || "请求失败"));
      this.status = status;
      this.code = String(payload.code || "");
      this.payload = payload;
    }
  }
  ```
  `api()` 遇到 `!res.ok` 时抛出 `new ApiError(res.status, body)`。由于继承 `Error`，既有 `catch (e) { notify(e); }` 全部无缝兼容，同时业务弹窗可直接判断 `e instanceof ApiError && e.code === "TWIN_AGENT_ALREADY_RUNNING"` 等 409 冲突码。

### 7.2 Agent 底座页（`frontend/src/Agents.tsx`）

页面自上而下分为三大区域与三个交互弹窗：

1. **页头（`Heading`）**：
   - 标题「Agent 底座」，副标题「统一托管本机 CLI/ACP 与千问办公 MA（OpenAPI）底座；每个分身同时仅允许启动 1 个 Agent。」
   - 右上角操作：`重新探测` 按钮（带旋转图标，调用 `POST /api/agents/probe`）。

2. **当前分身运行中 Agent 横幅（`section.card.host-banner`）**：
   - **有运行中 Agent 时**：
     - 左侧：状态圆点 + Agent 名称 + 协议标签（`ACP` / `CLI · 常驻` / `CLI · 单次` / `MA OpenAPI` / `Mock`）+ 托管信息（`PID 48210 · 运行 05:42`、`逻辑托管 · 云端会话 · 运行 05:42` 或 `进程内托管`）+ **[v1.2] 当前双模型胶囊**（`回复/召回：{reply_model || "默认"}` 与 `图谱：{graph_model || "默认"}`）。
     - 中部：「已管理连接器」芯片组（如 `钉钉`、`飞书`、`本地模拟器`；若为 0 显示提醒「暂未绑定任何连接器」）；当运行中的 `qwenwork-ma` 收到最新 `agent_action_required` 时附带琥珀色可观测提示芯片「最近轮次触发人工确认（未外发），详见审计日志」。
     - 右侧：**[v1.2] `配置双模型` 按钮（无需停机即刻生效）** + `管理连接器` 按钮 + `停止运行` 按钮（`POST /api/agents/{id}/stop`）。
   - **无运行中 Agent 时**：
     - 浅琥珀提示条：「当前分身暂无运行中的 Agent，所有入站消息将暂停代回（`BOUND_AGENT_NOT_RUNNING`）。」+ 快捷引导提示。

3. **Agent 卡片列表（`.agent-grid`，桌面 2~3 列自适应，移动 1 列，共 10 项）**：
   - 排序优先级：`running` → `linked_stopped` / `error` → `detected` → `uninstalled`（`mock` 带「内置演示底座」标记，`qwenwork-ma` 固定出现且带「云端 OpenAPI」标记）。
   - 单张卡片（`.card.agent-card`）结构：
     - **头部**：图标（本地用终端图标、云端 MA 用云图标）+ Agent 名称（如「千问办公 MA」）+ 生命周期状态 Tag。
     - **路径 / 接入摘要行**：
       - 本地 Agent：等宽小字展示可执行路径（超长省略 + `title` 悬浮完整路径）与版本号（如 `v1.6.1`）。
       - 千问办公 MA（`qwenwork-ma`）：不展示本机二进制路径，展示接入形态 `云端 OpenAPI`、Token 只读状态徽标（`Token 已配置` / `Token 未配置`，不展示任何明文值）；已链接时额外展示脱敏后的远端 Agent 名称与版本号（如 `经营分析助手 · v1`）及环境变量名（如 `MA_WORKSPACE_TOKEN`）。
     - **支持协议行**：展示支持的协议标签（如本地展示 `ACP` / `CLI (常驻 / 单次)`，`qwenwork-ma` 展示 `MA OpenAPI`；已链接协议高亮边框/勾选图标）。
     - **受管连接器行**（已链接时显示）：展示当前归属该 Agent 的连接器 Tag 列表 + `+ 绑定连接器` 快捷链接按钮。
     - **双模型摘要行（v1.2，已链接时显示）**：清晰展示当前配置的两个模型标签——`回复/召回模型：{reply_model || "未指定（默认）"}` 与 `图谱模型：{graph_model || "未指定（默认）"}`，右侧附快捷 `配置模型` 链接按钮（`linked_stopped` / `running` / `error` 状态均可直接点击打开弹窗 4）。
     - **异常条**（仅 `status === "error"` 时）：红色浅底展示 `link_config.last_error`。
     - **底部操作栏**（严格按状态机渲染）：
       - `uninstalled`：灰色说明「未在本机 PATH 中识别」，提供次级按钮 `手动指定路径`（可打开链接弹窗填写自定义 `binary_path`）。
       - `detected`：主按钮 `配置链接`（对 `qwenwork-ma` 直接打开含 `MA OpenAPI` 表单的链接弹窗）。
       - `linked_stopped`：主按钮 `启动` + 次按钮 `配置模型` + `编辑` + `解绑`。
       - `running`：描边警示按钮 `停止` + `配置模型`（无需停机） + `管理连接器`（`编辑` 与 `解绑` 禁用并提示「需先停止」）。
       - `error`：主按钮 `重新启动` + `配置模型` + `编辑配置` + `解绑`。

4. **弹窗 1：首次链接 / 编辑配置弹窗（`LinkAgentModal`，v1.2 增强双模型实时选择）**：
   - 协议选择采用单选卡片组，完整覆盖三种外部协议 + 内置 Mock：
     - **`ACP`（本地推荐）**：说明「标准 JSON-RPC 2.0 常驻会话协议，支持流式交互与精细取消」（若未探测支持则禁用并提示未检测到）。
     - **`CLI`**：展开 `运行模式` 下拉框，仅开放该 Agent 真实支持的模式（`stream_json_daemon` 常驻守护 / `oneshot_exec` 单次执行）。
     - **`MA OpenAPI`（第三种协议，用于「千问办公 MA」）**：说明「千问办公托管智能体 OpenAPI，服务端 Bearer 鉴权 + 逻辑运行态托管」（仅 `qwenwork-ma` 可选并默认选中）。
     - **`Mock`**（仅 `mock` 底座）：进程内零依赖模式。
   - **当选择 `ACP` / `CLI` 时展示本地表单项**：
     - 可执行文件路径 `binary_path`（默认回填探测路径）
     - 附加启动参数 `command_args`（空格分隔）
     - 思考档位 `reasoning_effort`（沿用现有 `datalist`）
     - 工作目录 `workdir`（留空默认使用安全隔离目录）
     - 环境变量名透传 `env_passthrough`（逗号分隔环境变量**名称**，下方附红线提示「仅填写环境变量名如 `OPENAI_API_KEY`，禁止输入密钥明文」）
     - 高级参数双列：`max_turns`（1~500）与 `timeout_sec`（1~600）
   - **当选择 `MA OpenAPI` 时切换展示 MA 专属表单项**（隐藏 `binary_path` / `command_args` / `workdir` / `env_passthrough`）：
     - `API 基础地址（base_url）`：默认回填 `https://managed-agent.qwenwork.cn/v1/managed-agent`，下方提示「已包含 `/v1/managed-agent` 前缀，切勿重复拼接」。
     - `工作空间 ID（workspace_id）`：UUID 输入框（必填）。
     - `远端 Agent ID（remote_agent_id）`：UUID 输入框（链接时必填；测试连接时可留空以校验空间并预览可选远端 Agent 列表）。
     - `Token 环境变量名（token_env_var）`：默认回填 `MA_WORKSPACE_TOKEN`，右侧紧邻服务端只读状态徽标（`已配置` / `未配置`）；下方附醒目红线提示「**此处仅填写服务端环境变量名称（如 `MA_WORKSPACE_TOKEN`），严禁输入明文 Token。** Token 须由服务端受保护配置/环境变量注入，前端永不读取或回显原值」。
     - 高级参数双列：`max_turns`（1~500，控制单 MA 会话最大轮次后自动轮换新会话）与 `timeout_sec`（1~600，默认 45s，控制校验与单轮事件读取总超时）。
   - **【v1.2 新增】双模型实时选择区块（所有协议通用，含本地 ACP/CLI、MA OpenAPI 与 Mock）**：
     - 顶部状态栏：展示当前模型列表获取状态（`加载中` / `已获取 N 个模型` / `未获取到` / `获取失败`）+ 真实来源标签（`ACP 协议` / `CLI 命令` / `本地缓存` / `MA Session Modes` / `MA Agent 配置` / `Mock 演示` / `不可用`）+ **`重新获取模型列表`** 按钮（调用 `GET /api/agents/{id}/models?refresh=true`）。
     - 打开弹窗（已探测本地 Agent / 已链接 Agent）或点击 `测试握手`/`测试连接` 成功后，自动填充来自服务端的真实 `available_models`；首次点击 `测试握手并链接` 若尚未填写双模型且链接成功，服务端自动返回实时 `model_catalog`，界面直接衔接双模型确认视图（或自动打开弹窗 4 供用户立即确认两个模型，预高亮真实列表中的 `recommended_reply_model` 与 `recommended_graph_model`）。
     - 两个清晰的模型选择控件（复用共享组件 `DualModelFields`）：
       1. **「消息回复与知识召回模型」**（字段 `reply_model`）：下方明确标注提示 **「建议选择该 Agent 旗舰模型」**；
       2. **「个人图谱梳理模型」**（字段 `graph_model`）：下方明确标注提示 **「建议选择最快速和便宜的模型」**。
     - **诚实交互兜底**：
       - 当 `available_models.length > 0`：默认展示实时下拉选择框 `<select>`（每项展示 `label` + `id` + 推荐/层级提示），并在控件旁提供 `手动输入` 切换按钮，随时允许用户输入任意自定义模型 ID；
       - 当 `available_models.length === 0`（`empty` / `unsupported` / `error`）：展示诚实原因提示条（直接渲染服务端 `model_list_message`，**绝不渲染任何硬编码假选项**），直接展示手动 `<input>` 输入框与 `重新获取模型列表` 按钮。
   - 底部双按钮：
     - `测试握手`（MA 协议文案可显示 `测试连接`）：调用 `POST /api/agents/{id}/verify`，在弹窗内渲染实时结果框（绿色显示：ACP 协议版本/Agent Info 或 MA 准入状态、远端 Agent 名称/版本号/模型模式与耗时 ms，并同步刷新真实模型列表；红色显示失败原因与脱敏诊断尾行，绝不回显 Token）。
     - `测试握手并链接`（编辑模式为 `验证并保存`）：调用 `POST` / `PUT /api/agents/{id}/link`（附 `reply_model`、`graph_model`），成功后若用户未指定模型则利用返回的 `model_catalog` 立即引导确认双模型，确认后刷新卡片；MA 无有效 Token 或校验失败时保留在弹窗内显示错误，底座维持 `detected` 未链接态。

5. **弹窗 2：切换运行中 Agent 确认弹窗（`SwitchAgentModal`）**：
   - 当点击任意 Agent（含 `qwenwork-ma`）的「启动」且后端返回 `409 TWIN_AGENT_ALREADY_RUNNING` 时自动弹出。
   - 内容：明确展示当前运行中 Agent（`running_agent_name`）与目标 Agent，说明「每个分身同时仅可运行 1 个 Agent。确认切换将先优雅停止 **{running_agent_name}**（若为千问办公 MA 将自动取消其在途远端轮次），再启动 **{target_name}**；若新 Agent 启动失败将标记为异常态。」
   - 操作：`取消` / 主按钮 `停止旧 Agent 并切换`（重新调用 `POST /api/agents/{id}/start` 携带 `{ switch: true }`）。

6. **弹窗 3：连接器快速管理弹窗 & 强制解绑确认弹窗**：
   - 在 Agent 卡片（含已链接的 `qwenwork-ma`）点击「管理连接器」打开，列出所有连接器及其当前归属；勾选已被其他 Agent 占用的连接器时弹出独占换绑二次确认，确认后传 `reassign: true`。
   - 点击「解绑」遭遇 `409 AGENT_HAS_BOUND_CONNECTORS` 时弹出确认框，列举受影响连接器，确认后调用 `DELETE /api/agents/{id}/link?force=true`。

7. **弹窗 4：配置双模型弹窗（`DualModelModal`，v1.2 新增）**：
   - 入口：已链接 Agent 卡片上的 `配置模型` 按钮、顶部运行横幅的 `配置双模型` 按钮，或首次链接成功后的模型确认跳转；**在 `linked_stopped`、`running`、`error` 状态下均可直接打开，无需先停止 Agent**。
   - 交互：打开后自动请求 `GET /api/agents/{id}/models`（首次链接跳转可直接复用 `/link` 返回的 `model_catalog`），展示来源徽标、获取时间与 `重新获取模型列表`（`?refresh=true`）按钮，渲染与 `LinkAgentModal` 相同的 `DualModelFields`（含「建议选择该 Agent 旗舰模型」与「建议选择最快速和便宜的模型」提示、实时下拉 + 手动输入切换、空列表诚实提示）。
   - 保存：调用 `PATCH /api/agents/{id}/models`，运行中 Agent 提示「双模型配置已保存并立即同步到运行态」，已停止 Agent 提示「双模型配置已保存，下次启动生效」。

### 7.3 IM 连接器页（`frontend/src/Connectors.tsx`）

保留现有双栏布局（左侧本地模拟器 + 右侧静默窗口与平台连接），增强如下交互：

1. **本地模拟器顶部路由状态条**：
   - 从 `connectors` 数据中读取 `simulator.binding`：
     - 若 `routable === true`：在卡片头部展示绿色小标签 `归属：{agent_name} · {协议标签} · 运行中`（如 `归属：千问办公 MA · MA OpenAPI · 运行中`）。
     - 若 `route_block_reason === "UNBOUND_CONNECTOR"`：在历史区顶部显示橙色提示条「本地模拟器尚未绑定 Agent，消息不会被代回」+ `立即绑定` 快捷按钮（跳转聚焦右侧归属选择器）。
     - 若 `route_block_reason === "BOUND_AGENT_NOT_RUNNING"`：显示橙色提示条「归属 Agent（{agent_name}）当前未启动，消息将暂停代回」+ `前往启动`（链接 `#agents`）。
   - 发送消息收到 `res.status === "skipped"` 且 `res.reason` 为上述两码时，通过 `notify(new Error(res.message))` 即时反馈原因。

2. **平台连接与独占归属卡片（增强右侧 `平台连接`）**：
   - 卡片副说明：「每个连接器仅可由 1 个 Agent 独占管理；单个 Agent（含千问办公 MA）可同时管理多个连接器。」
   - 每个连接器行（`本地模拟器`、`钉钉`、`飞书`）展示：
     - 连接器名称 + 平台接入就绪状态 Tag（`就绪` / `待配置` / `未启用`）。
     - **归属 Agent 区块**：
       - 当前归属标签（含协议标识，如 `agy · ACP · 运行中` 绿 / `千问办公 MA · MA OpenAPI · 运行中` 绿 / `Codex · CLI · 已停止` 紫 / `异常` 红 / `未绑定` 灰）与可路由标识。
       - 归属选择器（下拉列出所有**已链接** Agent——含已完成链接的 `千问办公 MA`——及 `未绑定`）+ `保存归属` / `解绑` 操作。
     - 保留折叠展开 `<details>` 查看只读脱敏配置 JSON。
   - **独占换绑确认弹窗（`ReassignConnectorModal`）**：
     - 当将已归属 Agent A 的连接器分配给 Agent B（本地 ↔ 本地或本地 ↔ MA）且服务端返回 `409 CONNECTOR_ALREADY_BOUND` 时弹出。
     - 文案：「连接器 **{connector_name}** 当前由 **{current_agent_name}** 独占管理。确认将其原子换绑至 **{target_agent_name}** 吗？换绑后入站消息将立即改由新 Agent 处理。」
     - 点击确认调用 `PUT /api/connectors/{cid}/binding` 传 `{ agent_id: target, reassign: true }`。

### 7.4 运行总览页（`frontend/src/Dashboard.tsx`）

1. **自动代回流程卡片（`Pipeline`）**：
   - 第 3 步「生成回复」节点副标题显示当前运行中托管 Agent 名称与协议（如 `agy · ACP` 或 `千问办公 MA · MA OpenAPI`）；若无运行中 Agent 则展示「未启动 Agent」。
2. **服务状态卡片（`services`）**：
   - `Agent 底座` 行展示当前运行中托管 Agent 名称 + 协议 Tag（`ACP` / `CLI` / `MA OpenAPI` / `Mock`；若无运行中 Agent 则展示橙色 `未启动` Tag），点击直达 `#agents`。
3. **托管 Agent 与连接器归属概览卡片（新增，位于 `dashgrid` 下方、`AuditLog` 上方）**：
   - 左侧展示当前分身运行中的托管 Agent（名称、协议标签、托管模式：本地展示 `PID / 运行时长`，`MA OpenAPI` 展示 `逻辑托管（云端会话） / 运行时长` 与只读 `Token 已配置` 徽标、**[v1.2] 当前 `回复/召回模型` 与 `图谱模型` 摘要标签**、跳转 `#agents`）。
   - 右侧以紧凑列表展示全部连接器及其归属与可路由状态（例如：`钉钉 → 千问办公 MA (可路由)`、`飞书 → 千问办公 MA (可路由)`、`本地模拟器 → 未绑定`），一眼识别哪些通道处于有效代回状态。
4. **审计日志映射补充（`AuditLog`）**：
   - `stages` 新增 `route: "消息路由"`。
   - `reasons` 新增：
     - `UNBOUND_CONNECTOR: "连接器未绑定 Agent"`
     - `BOUND_AGENT_NOT_RUNNING: "绑定 Agent 未启动"`
     - `MA_ACTION_REQUIRED: "千问办公 MA 请求人工确认（未自动外发）"`
     - `MA_CONTENT_BLOCKED: "千问办公 MA 内容安全撤回（已中止外发）"`

---

## 8. 自动化测试矩阵与验收清单

新增测试主要集中在 `backend/tests/test_agent_hosting.py`：
- 本地子进程测试使用 `tmp_path` 假脚本或注入式工厂，并在断言中校验进程已被彻底回收。
- 千问办公 MA 测试统一使用本地 HTTP 桩 **`backend/tests/ma_openapi_stub.py`**（监听 `127.0.0.1:0` 随机端口，以 `monkeypatch.setenv` 注入合成测试环境变量），**严禁依赖宿主机真实 CLI 账号、真实千问办公账号、真实 Token 或外网**。

### 8.1 后端自动化测试矩阵

| 编号 | 分类 | 测试用例 | 核心前置与动作 | 预期结果与关键断言 |
| :---: | :--- | :--- | :--- | :--- |
| **T01** | 探测与协议 | 8+1+1 目录完整探测与 `PATH` 隔离 | 在 `tmp_path` 仅安装 `agy` 与 `codex` 假脚本，运行 `CapabilityProbe.run()` | 返回 **10 项**；`agy`/`codex`/`mock`/`qwenwork-ma` `available=True`（其中 `qwenwork-ma` 固定 `status="detected"`、`linked=False`），其余 6 项本地底座 `installed=False`、`status="uninstalled"` |
| **T02** | 探测与协议 | ACP 子命令（`acp`）+ JSON-RPC `initialize` 握手成功 | 假 `agy` 脚本支持 `--version`、`--help`（含 `acp`、`stream-json`）、`acp --help`（含 `--stdio --sandbox`）及 `initialize` 响应 | `supported_protocols == ["acp", "cli"]`，`recommended_protocol == "acp"`，`acp_info.protocol_version == 1`，探测后子进程退出无残留 |
| **T03** | 探测与协议 | ACP 标志位（`--acp`）探测成功 | 假 `opencode` 脚本在 `--help` 输出 `--acp` 并响应 `initialize` | `acp_command` 为 `[exe, "--acp"]`，`recommended_protocol == "acp"` |
| **T04** | 探测与协议 | ACP 握手超时/挂起防阻塞与孤儿清理 | 假 ACP 脚本将子进程 PID 写入文件后 `time.sleep(60)` 永不响应 | 探针在超时窗口内返回，ACP 标记不可用且平滑降级至 CLI；检查记录的 PID 已不存在（`os.kill(pid, 0)` 抛 `ProcessLookupError`） |
| **T05** | 探测与协议 | CLI `stream_json_daemon` 与 `oneshot_exec` 精确区分 | 假 `agy`（无 ACP 有 `stream-json`）与假 `codex`（仅 `exec --json`） | `agy`：`supported_cli_modes == ["stream_json_daemon", "oneshot_exec"]`；`codex`：`["oneshot_exec"]` |
| **T06** | 首次链接 | ACP / CLI / Mock 链接握手与持久化 | 调用 `POST /api/agents/{id}/link` 分别链接 ACP、CLI、Mock | 握手通过并写入 `runtime.db`，重启 `Runtime` 后配置字段完整保留，`status == "linked_stopped"` |
| **T07** | 首次链接 | 握手失败与安全参数拦截 | 1) 假脚本返回 JSON-RPC error；2) `command_args` 或 `env_passthrough` 传入合成凭据串（如 `Bearer <synthetic-token>` 或 `KEY=VAL`） | 1) 返回 `400 HANDSHAKE_FAILED`，未落库链接态；2) 返回 `422` 且响应正文不包含该合成凭据串 |
| **T08** | 编辑与解绑 | 运行中拒绝编辑/解绑，停止后可编辑与强制解绑 | 启动 `agy` 后调用 `PUT/DELETE /link`；停止后绑定 `dingtalk` 再调 `DELETE /link`（`force=false` 与 `force=true`） | 运行中返回 `409 AGENT_RUNNING_MUST_STOP`；有绑定且 `force=false` 返回 `409 AGENT_HAS_BOUND_CONNECTORS`；`force=true` 原子解绑并退回 `detected` |
| **T09** | 托管生命周期 | ACP 常驻托管推理、权限请求安全拒绝与优雅停止 | 假 ACP 服务端响应 `initialize`/`session/new`/`session/prompt`，期间反发 `session/request_permission` | 收到客户端 `cancelled` 权限响应并继续返回结构化回复；记录真实 `pid`；`stop()` 后进程组彻底退出 |
| **T10** | 托管生命周期 | CLI `stream_json_daemon` 常驻托管与 `max_turns` 轮换 | 设定 `max_turns=2` 连续推理 3 次 | 前 2 次复用同一 `pid`，第 3 次平滑轮换新 `pid` 且状态保持 `running`；`stop()` 后无残留进程 |
| **T11** | 托管生命周期 | CLI `oneshot_exec` 逻辑运行态与在途取消 | 启动 `oneshot_exec` 并在慢请求期间执行 `stop()` | 运行态 `pid=None`、`hosted_mode="logical"`；`stop()` 立即终止在途子进程并置 `linked_stopped` |
| **T12** | 托管生命周期 | 托管子进程意外崩溃看门狗与重启脏状态回收 | 1) 向运行中常驻子进程发 `SIGKILL`；2) 向 `runtime.db` 预置旧 `running` 子进程行后重启 `Runtime` | 1) 看门狗自动转 `error`、`pid=None`、`last_error` 非空并释放单活槽位；2) 重启后外部 Agent 脏 `running` 自动回收为 `linked_stopped` |
| **T13** | **硬约束 1** | 单分身单活冲突与幂等启动 | Agent A 运行中时分别调用 `POST /start`（目标 A 与目标 B，`switch=false`） | 启动 A 返回 `200`（`already_running=true`，PID 不变）；启动 B 返回 `409 TWIN_AGENT_ALREADY_RUNNING` 且含 `running_agent_id="A"`，A 保持 `running` |
| **T14** | **硬约束 1** | 显式 `switch: true` 原子切换（成功路径） | Agent A 运行中，调 `POST /api/agents/B/start` 传 `{"switch": true}` | A 优雅停止并回收（`linked_stopped`），B 启动成功（`running`），响应含 `switched_from="A"`，库中 `COUNT(running) == 1` |
| **T15** | **硬约束 1** | 显式 `switch: true` 原子切换（目标启动失败 / 未链接） | 1) B 假脚本启动即退出非 0；2) C 未链接 | 1) 返回 `502 AGENT_START_FAILED`，A 为 `linked_stopped`，B 落 `error`，`COUNT(running) == 0`；2) 返回 `409 AGENT_NOT_LINKED`，A 保持 `running` 不被误停 |
| **T16** | **硬约束 1** | 并发竞态与 SQLite 唯一索引兜底 | 1) `asyncio.gather` 同时向 A/B 发起 10 次 `start()`；2) 直接执行 SQL 尝试更新第二条 `running` | 1) 严格仅 1 个 Agent 胜出，另一方全得 `409`；2) SQLite 抛 `IntegrityError`（`uq_agent_configs_one_running_per_twin`） |
| **T17** | **硬约束 1** | 多分身（多 Workspace）独立单活隔离 | `default` 启动 Agent A，`other` 启动 Agent B | 两个工作区各自同时存在 1 个 `running` Agent，互不冲突 |
| **T18** | **硬约束 2** | 1:N 绑定、独占冲突 409 与原子换绑 | 将 `dingtalk` 与 `feishu` 均绑定至 `agy`；尝试不带 `reassign` 将 `dingtalk` 绑定至 `codex`；再带 `reassign=true` 换绑 | 1:N 成功；无 `reassign` 返回 `409 CONNECTOR_ALREADY_BOUND`（`current_agent_id="agy"`）；`reassign=true` 原子换绑至 `codex` 且 `feishu` 仍归属 `agy` |
| **T19** | **硬约束 2** | 批量绑定原子回滚、双视角一致性与 SQLite 唯一约束 | 1) `POST /api/agents/codex/connectors` 批量传 `["simulator", "dingtalk"]`（`dingtalk` 已归 `agy`，`reassign=false`）；2) 直接 SQL 插入重复 `(twin_id, connector_id)` | 1) 整个批次回滚（`simulator` 保持未绑），返回 `409` 含 `conflicts`；2) SQLite 抛 `IntegrityError`；Connector 与 Agent 双视角查询结果一致 |
| **T20** | **硬约束 2** | 运行时入站路由：`UNBOUND_CONNECTOR` | 保持 `mock` 为 `running`，但解绑 `simulator`；发送模拟器入站与飞书 Webhook 入站 | 模拟器返回 `status="skipped", reason="UNBOUND_CONNECTOR"`；Webhook 返回 `{"code": 0}`；审计 `decisions` 记录 `stage="route", outcome="SKIPPED", reason_code="UNBOUND_CONNECTOR"`，零外发，不乱路由至 `mock` |
| **T21** | **硬约束 2** | 运行时入站路由：`BOUND_AGENT_NOT_RUNNING` | `mock` 为 `running`，`codex` 为 `linked_stopped`；将 `simulator` 绑定至 `codex` 后发入站消息 | 返回 `status="skipped", reason="BOUND_AGENT_NOT_RUNNING"`，审计落库，**绝不**静默路由给运行中的 `mock` |
| **T22** | **硬约束 2** | 静默窗口期间停服/解绑双检保护 | `simulator -> mock`（`running`）入站进入静默期；窗口到期前调用 `stop("mock")` 或解绑 `simulator` | 到期后在 `generate` 闸门拦截并落库 `BOUND_AGENT_NOT_RUNNING` / `UNBOUND_CONNECTOR`，零外发 |
| **T23** | **硬约束 2** | 单 Agent 管理多连接器端到端投递 | `agy`（或 `mock`）`running` 且同时绑定 `simulator` 与 `dingtalk`，双通道分别入站 | 均严格路由至该运行中 Agent 并产生对应 `SENT` 外发记录 |
| **T24** | 回归兼容 | 既有测试与迁移回归（含 Schema v1 → v2） | 运行既有全量测试套件 + 旧版 `workspace.yaml` 与预置 Schema v1 `runtime.db` 首次启动升级测试 | 104 项既有测试（含 `test_dws.py` 1 行前置绑定与 `test_api.py` `10` 项断言）全部通过；v1 `runtime.db` 无损迁移至 v2 并保留原链接与绑定 |
| **T25** | **MA OpenAPI** | MA 固定识别与无外网探测 | 在空 `PATH` 与未设置 `MA_WORKSPACE_TOKEN` 沙箱下调用 `GET /api/agents` 与 `POST /api/agents/probe` | `qwenwork-ma`（「千问办公 MA」）固定出现，`status="detected"`、`linked=False`、`supported_protocols=["ma_openapi"]`、`token_configured=False`，且未触发任何外网请求 |
| **T26** | **MA OpenAPI** | MA 首次链接只读校验、持久化与 Token 零泄露 | 启动本地桩 `ma_openapi_stub.py`，通过 `monkeypatch.setenv("MA_TEST_TOKEN", <synthetic>)` 注入合成 Token；调用 `/verify` 与 `/link`（校验 `GET /access` + `GET /agents/{id}?workspace_id=...`）；再尝试将明文 Token 填入 `token_env_var` | `/link` 成功落库 `status="linked_stopped"`，重启 `Runtime` 配置完整保留；桩核验收到 `Authorization: Bearer` 与显式 `workspace_id`；`runtime.db` 全表、API 响应与日志中均不含合成 Token 明文；传明文到 `token_env_var` 返回 `422` 且不回显 |
| **T27** | **MA OpenAPI** | MA 校验失败与无 Token 保持未链接（不伪造已链接） | 分别模拟：1) 环境变量未设置；2) `GET /access` 返回 `allowed=false`；3) `GET /agents/{id}` 返回 `401`/`403`/`404`；4) 目标 Agent `archived_at` 非空；5) 桩超时挂起；6) `GET /access` 返回 `403`（Workspace Token 场景）但 `GET /agents/{id}` 返回 `200` | 1~5 全部返回 `400 HANDSHAKE_FAILED`，`qwenwork-ma` 始终保持 `status="detected"`、`linked=False`；6 校验平滑通过（兼容 Workspace Token 凭据范围） |
| **T28** | **MA OpenAPI** | MA 会话创建、后续轮次复用、分页轮询与可选 SSE | 启动 `qwenwork-ma` 后对同一会话连续发送 2 轮请求：第 1 轮走 `POST /sessions`（202，含 `initial_prompt` 与 `Idempotency-Key`）返回 `session_id` + `first_turn_id`，经 `starting -> running -> idle` 与 `GET /sessions/{id}/events` 多页拉取（覆盖 `has_more=true`、`next_cursor=0` 保留游标、同 `id` 聚合）；第 2 轮走 `POST /sessions/{id}/prompt`（202）复用 `session_id`；另测 SSE `events/stream` 的 `resync_required` 补齐与 `content_blocked` 撤回 | 两轮均按 `turn_id` 精确返回解析后的 `AgentResponse` 且第 2 轮未重建会话；`content_blocked` 立即丢弃缓冲、零外发并落审计 `MA_CONTENT_BLOCKED` |
| **T29** | **MA OpenAPI** | MA `action_required` 显式可观测处理（禁止静默吞掉） | 桩在轮次执行期间返回 `status="action_required"` 与 `pending_action`（含 `tool_call_id` 与问题） | 绝不静默吞掉也不向 IM 联系人外发空回复；验证：1) 写入脱敏 `last_action_required` 可观测态；2) 广播 WS `agent_action_required`；3) 调用 `POST /sessions/{id}/question-response`（`outcome="cancelled"`）与 `POST /sessions/{id}/cancel`；4) 审计 `decisions` 落库 `reason_code="MA_ACTION_REQUIRED"` |
| **T30** | **MA OpenAPI** | MA 逻辑启停、在途取消、启动缺 Token 报错与重启回收 | 1) 启动 `qwenwork-ma` 校验 `hosted_mode="logical"`、`pid=None`；2) 慢推理在途期间调 `POST /stop`；3) 移除 Token 环境变量后再调 `POST /start`；4) 预置 `running` 行后重启 `Runtime` | 1) 运行态无子进程 PID；2) 桩收到 `POST /sessions/{id}/cancel`（含 `turn_id`，兼容 `202` 与 `200 noop`）且状态转 `linked_stopped`；3) 返回 `502 AGENT_START_FAILED` 并落 `error` 态；4) 重启后自动回收为 `linked_stopped` |
| **T31** | **MA × 硬约束 1** | MA 与本地 Agent 共享分身单活与原子切换 | 1) `mock`（或 `agy`）`running` 时启动 `qwenwork-ma`（`switch=false` 与 `switch=true`）；2) `qwenwork-ma` `running` 时反向 `switch=true` 切换回 `mock`；3) 多工作区隔离（`default` 跑 `qwenwork-ma`，`other` 跑 `mock`） | `switch=false` 返回 `409 TWIN_AGENT_ALREADY_RUNNING`；双向 `switch=true` 均原子完成（切出 MA 时取消其在途轮次）且库中 `COUNT(running) == 1`；双工作区互不冲突 |
| **T32** | **MA × 硬约束 2** | MA 1:N 独占绑定、入站端到端投递与解绑回退 `detected` | 1) 未链接时绑定连接器；2) 链接后同时绑定 `simulator`（带 `reassign=true` 抢占 `mock`）与 `dingtalk`；3) 停止态入站；4) 启动后入站走本地桩完成代回；5) `DELETE /link`（`force=false` 与 `force=true`） | 1) 返回 `409 AGENT_NOT_LINKED`；2) 1:N 独占绑定生效；3) 返回 `BOUND_AGENT_NOT_RUNNING` 不降级；4) 双通道严格经 `qwenwork-ma` 产出 `SENT`；5) `force=false` 返回 `409 AGENT_HAS_BOUND_CONNECTORS`，`force=true` 原子解绑且状态回退 `detected`（非 `uninstalled`） |
| **T33** | **v1.2 实时模型列表** | ACP 协议模型提取与无模型字段时回退 CLI 真实探测 | 1) 假 ACP 服务端在 `initialize` / `session/new` 返回 `models`/`availableModels`/`configOptions`（模型维度）；2) 假 ACP 服务端不返回任何模型字段，但对应假 `agy` 支持 `agy models` | 1) `GET /api/agents/{id}/models` 返回 `model_list_source="acp_protocol"`、`model_list_status="ok"`，正确提取全部真实项与推荐值；2) 回退 `agy models` 并诚实标注 `model_list_source="cli_command"`（绝不伪标 `acp_protocol`），探针子进程完全回收 |
| **T34** | **v1.2 实时模型列表** | CLI `agy models` 实时拉取与 TSV 解析 | 假 `agy` 脚本响应 `models` 输出进度提示行（`Fetching available models...`）、空白行、ANSI 转义码及多行 `model_id\tdisplay_name` TSV | 精准跳过进度行与噪声，提取全部真实模型项，`model_list_source="cli_command"`、`model_list_status="ok"`；`recommended_reply_model` 指向真实旗舰项、`recommended_graph_model` 指向真实快速/轻量项，且均属于 `available_models` |
| **T35** | **v1.2 实时模型列表** | CLI `codex` 本地缓存 `~/.codex/models_cache.json` 解析与回退 | 1) 在隔离 `CODEX_HOME`（或 `HOME/.codex`）写入含多条 `models[]`（含不同 `priority`、`visibility="hide"` 与可见项、`slug`/`display_name`/`description`）的 `models_cache.json`；2) 删除缓存并测试假 `codex` 无/有 `models` 命令 | 1) 按 `priority` 升序仅返回 `visibility != "hide"` 的项，准确提取字段，`model_list_source="cli_local_cache"`；2) 无缓存且无命令时诚实返回 `available_models=[]`、`model_list_source="unavailable"`、`model_list_status="unsupported"`、`recommended_*=null` |
| **T36** | **v1.2 实时模型列表** | `opencode` 及不支持模型查询的 CLI 诚实兜底与手动输入 | 1) 假 `opencode` 响应 `models` 输出多行模型 ID；2) 假 `dsh` / `claude-code` / `hermes` / `codebuddy` / `qoder` 无模型命令且无本地缓存，以及模拟命令返回空或非零错误；3) 手动输入自定义模型 ID 保存 | 1) `opencode` 返回 `cli_command` 与真实模型列表；2) 其余无真实返回时严格返回 `available_models=[]`、`model_list_source="unavailable"`、`model_list_status="unsupported" \| "empty" \| "error"`、明确中文提示且 `recommended_*=null`（绝不出现硬编码假列表）；3) 手动输入自定义 `reply_model` / `graph_model` 可正常通过 `/link` 与 `PATCH /models` 保存 |
| **T37** | **v1.2 实时模型列表** | MA OpenAPI `GET /session-modes` / `GET /agents/{id}` 与 Mock `mock_demo` | 1) 扩展本地桩 `ma_openapi_stub.py` 支持 `GET /session-modes` 返回 `items[].{mode, name, description, default}` 并与 `GET /agents/{id}` `model.mode` 合并；2) 模拟 `/session-modes` 返回 `404` 仅保留 `/agents/{id}`；3) 模拟 Token 缺失/401；4) 查询 `GET /api/agents/mock/models` | 1) 返回 `model_list_source="ma_openapi_session_modes"` 与真实模式项，Token 零泄露；2) 回退 `model_list_source="ma_openapi_agent"`；3) 返回 `available_models=[]`、`model_list_status="error"` 且错误消息不含 Token；4) `mock` 返回演示项且诚实标注 `model_list_source="mock_demo"` |
| **T38** | **v1.2 链接自动拉取与刷新** | 首次链接自动拉取、缓存命中与 `?refresh=true` 强制刷新 | 1) 调用 `POST /api/agents/agy/link`；2) 连续调用 `GET /api/agents/agy/models`（默认 `refresh=false`）；3) 变更假脚本输出后分别调 `refresh=false` 与 `refresh=true` | 1) `/link` 响应直接携带实时 `model_catalog` 并写入快照；2) `refresh=false` 命中内存缓存（`cached=true`，不重复拉起命令）；3) `refresh=true` 强制重新执行探测并返回最新模型列表（`cached=false`） |
| **T39** | **v1.2 数据迁移** | SQLite Schema v2 → v3 幂等 `ALTER TABLE` 迁移与兼容 | 构造预置 Schema v2（含已有 `model="legacy-pro"`）的 `runtime.db`，初始化 `HostingStore` 升级至 v3，再手动重复执行 `_migrate_v3` | `PRAGMA user_version == 3`，`reply_model` 自动回填 `"legacy-pro"`，`graph_model == ""`，重复执行幂等无异常；`SCHEMA_V1 → v2 → v3` 全链升级通过；既有 162 项测试零回归 |
| **T40** | **v1.2 双模型热更新** | `PATCH /api/agents/{id}/models` 在停止态与运行态生效 | 1) 对未链接 Agent 调用 `PATCH /models`；2) 对 `linked_stopped` Agent 更新双模型并重启 `Runtime`；3) 对 `running` 状态下的 `mock`、`acp`、`cli`（`stream_json_daemon` 与 `oneshot_exec`）及 `qwenwork-ma` 实时调用 `PATCH /models` | 1) 返回 `409 AGENT_NOT_LINKED`；2) 持久化不丢失，`GET /api/agents/{id}` 返回更新后的 `reply_model` / `graph_model`；3) `synced_to_runtime == true`，广播 WS `agent_models_updated`，`stream_json_daemon` 修改 `reply_model` 后受控轮换新 `pid` 且状态保持 `running`，无需停机立即生效 |
| **T41** | **v1.2 双模型分流** | 消息回复与知识召回链路断言严格拿到 `reply_model` | 配置运行中 Agent 的 `reply_model="model-flagship"`、`graph_model="model-cheap-fast"`（跨 CLI / ACP / MA OpenAPI / Mock 四协议），分别触发入站回复生成（`model_role="reply"`）与知识召回处理（`POST /api/knowledge/recall`，`model_role="recall"`） | 底层调用真实收到 `model-flagship`（CLI `--model`/`-m`、ACP `session/prompt` `model`、MA `POST /sessions` `model.mode`、Mock 记录），返回值 `model_used` / `diagnostics.model == "model-flagship"`、`model_role in ("reply", "recall")`、`model_slot == "reply_model"`，且 `audit.outbound.model_used == "model-flagship"` |
| **T42** | **v1.2 双模型分流** | 个人图谱梳理链路断言严格拿到 `graph_model`（与 `reply_model` 严格隔离） | 在同一运行中 Agent 上（`reply_model="model-flagship"`、`graph_model="model-cheap-fast"`），连续触发消息回复与个人图谱梳理（`Runtime.curate_graph()` / `POST /api/context/curate`，`model_role="graph"`），跨 CLI（含 `stream_json_daemon` 与 `oneshot_exec`）/ ACP / MA OpenAPI / Mock 验证；再停机后调用 `POST /api/context/curate` | 回复链路拿到 `model-flagship`（`model_role="reply"`），个人图谱梳理链路底层真实收到 `model-cheap-fast`（`model_role="graph"`、`model_slot="graph_model"`、`diagnostics.model == "model-cheap-fast"`），互不串用；无运行中 Agent 时返回 `409 NO_RUNNING_AGENT` |

### 8.2 构建、代码质量与前端验证验收清单

实现完成后必须全部通过以下验证项：

1. **后端静态检查与测试**：
   - `.venv/bin/ruff check backend` 通过
   - `.venv/bin/ruff format --check backend` 通过
   - `.venv/bin/pytest -q` 全量通过（含既有全部回归用例及新增 `test_agent_hosting.py` T01–T42 全部用例；CLI 模型列表用例使用隔离 `PATH`/`HOME`/`CODEX_HOME` 与假脚本，MA 用例 100% 跑在本地桩 `ma_openapi_stub.py` 上）
   - 测试结束后确认无任何遗留后台测试子进程或监听端口
2. **前端类型检查与产物构建**：
   - `cd frontend && npm run build`（`tsc --noEmit && vite build`）零错误通过，产物输出至 `backend/twinforge/web_static/`
3. **联调冒烟检查**：
   - 启动 `twinforge serve --host 127.0.0.1 --port 18787`，逐页核验：
     - **运行总览**：展示当前运行中托管 Agent、协议标签（含 `MA OpenAPI` 与逻辑托管态）、当前 `回复/召回模型` 与 `图谱模型` 摘要及全部受管连接器状态；审计列表正确显示 `UNBOUND_CONNECTOR`、`BOUND_AGENT_NOT_RUNNING`、`MA_ACTION_REQUIRED` 与 `MA_CONTENT_BLOCKED`。
     - **Agent 底座**：运行横幅（含双模型胶囊与 `配置双模型` 入口）、重新探测、10 张卡片五态展示（含固定出现的「千问办公 MA」及 `Token 已配置/未配置` 只读徽标，已链接卡片展示 `回复/召回模型` 与 `图谱模型` 标签并支持快捷修改）、首次链接弹窗与独立双模型弹窗（展示真实来源/状态徽标 + 「重新获取模型列表」按钮 + 旗舰/最快速和便宜模型提示 + 实时下拉与手动输入切换 + 空列表/不支持时诚实提示且绝不渲染伪造列表）、409 切换确认弹窗、连接器快捷管理弹窗均交互顺畅，保持浅色工作台视觉统一。
     - **IM 连接器**：模拟器路由状态条、平台连接归属 Agent（含 `千问办公 MA · MA OpenAPI`）及运行态展示、409 独占换绑确认弹窗、桌面与移动端宽度下无错位溢出。
4. **开源卫生与反伪造检查**：
   - 核验新增代码、注释、测试样本与文档中不含个人姓名、私有路径、真实凭据、真实 Token 或私有项目代号；确认外部 OpenAPI 参考文件未提交进公开仓库。
   - 核验仓库代码（前后端及 `templates.yaml`）中**不存在任何静态硬编码的第三方模型清单**充当实时探测结果。
