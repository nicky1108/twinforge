# 《数字分身产品化架构与 MVP 实施规范》

## 一、产品定位与核心价值

### 1.1 从「个人本机脚本」到「独立产品」的六大跨越

本地原型（个人数字分身、Markdown 个人知识图谱与图谱浏览器）已经验证了**个人身份静默代回、三段式真人接管、Markdown-First 关系图谱、在线空间预取、隐私哈希审计与卡片反馈闭环**等关键产品假设。要将其提炼为可复用、可扩展、可分发的独立产品，必须完成以下六个工程跨越：

| 维度 | 本地原型 | 产品化目标形态 |
| :--- | :--- | :--- |
| **IM 接入** | 硬编码绑定钉钉 `dws` CLI 个人事件流 | 标准化 `IMConnector` 插件协议，原生支持钉钉、飞书，可平滑扩展企微/Slack/Telegram/Discord/WhatsApp |
| **推理底座** | 绑定单一 `agy` 常驻 UDS 守护进程 | **BYO-CLI-Agent** 抽象层，统一纳管 `agy` / `Claude Code` / `OpenCode` / `Codex` / `Hermes` / `dsh` / `CodeBuddy` / `Qoder` 等多底座与主备降级 |
| **个人上下文** | 单人单仓库硬路径（Markdown 个人知识图谱 + `memory.json`） | 多 Workspace 隔离的个人上下文引擎：Markdown SSOT + 可重建派生图索引/FTS + 自动提炼草稿审核闭环 |
| **知识能力** | 仅支持本地关系图谱 + 单一钉钉知识库预取 | 统一本地文档（MD/PDF/Docx/代码库/听记）与在线文档挂载、增量同步、混合召回与访问披露边界（ACL） |
| **能力扩展** | 手工维护 `agent-settings.json` 工具白名单 | 统一声明式 MCP/Skill 注册表 + 系统凭据库隔离 + 本地 MCP Broker 跨异构 CLI 统一投影与权限拦截 |
| **交付与观测** | Python 脚本 + LaunchAgent + 只读页面 | 单命令安装部署（`twin daemon`）+ 集状态观测、图谱治理、草稿审核、MCP/Skill 开关与策略配置于一体的本地控制台 |

### 1.2 目标用户与核心场景

- **核心目标用户**：高频使用多 IM 的管理者、技术负责人、产品/售前/顾问及重度 AI 开发者——他们已拥有至少一个本机 CLI Agent（如 Claude Code / Codex / agy / OpenCode），希望构建**数据完全留在本地、懂自己人际与工作上下文、能安全代回并持续沉淀记忆**的个人数字分身。
- **四大高频场景**：
  1. **忙时静默代回**：开会、深度工作或非响应间隙收到私聊或群 `@`，在可配置滑动静默窗口内若本人未已读/未手回，则基于本人语气与真实工作上下文引用回复，并保留透明 AI 标识。
  2. **跨会话上下文连续记忆**：自动将碎片化聊天、会议听记、群工作材料提炼为结构化、人类可读的 Markdown 人物/项目/知识图谱，形成长期可审计的“第二大脑”。
  3. **私有知识按需问答**：挂载本地文档、代码库与在线知识库，支持分身对外按权限边界解答问题，或对内作为主人的个人知识助理。
  4. **统一 Agent 能力中台**：一次配置 MCP Server 与 Skill，即可在不同 Agent 底座间复用，避免在多套 CLI 工具间重复折腾配置与泄露密钥。

### 1.3 产品边界

- **明确做什么**：个人优先（Local-First）的常驻数字分身运行引擎、多 IM 接入适配、多 CLI Agent 调度、Markdown-First 上下文与知识召回引擎、本地 MCP/Skill 编排与可观测控制台。
- **明确不做什么**：
  - 不做多租户云端集中托管的客服机器人 SaaS（不把用户的私人聊天与关系图谱上传至中心服务器）。
  - 不自研底层大模型，也不重造一套封闭的 Agent 推理循环——复用用户已有 CLI Agent 订阅与生态。
  - 不取代原生 IM 客户端，不破坏用户在原生 IM 中的未读状态（拉取历史严格遵循 `mark_as_read=false`）。
  - 不追求“全自动激进接管”，坚持**宁可漏回、绝不误回**的保守代回哲学。

### 1.4 四大核心设计哲学

1. **Local-First（本地优先）**：核心引擎、审计数据库、上下文图谱、知识索引与密钥默认全部留在用户本机或受控私有机（如本地服务器），局域网或 Tailscale 可安全访问控制台。
2. **Markdown-First（Markdown 唯一事实源）**：人类可读、Git 与 Obsidian 原生兼容的 Markdown 文件是唯一事实源（SSOT）；所有 SQLite 索引、图谱缓存与向量索引均属派生层，可随时无损重建。
3. **Bring-Your-Own-CLI-Agent（自带底座）**：将各类 CLI Agent 视为可热插拔的标准化计算底座，通过能力探针、统一传输抽象与隔离运行目录抹平工具差异。
4. **Privacy-by-Design & Conservative Autonomy（默认隐私与保守自治）**：外部 ID 强制哈希、日志最小留存、凭据绝不落明文配置、披露边界硬隔离、三段式真人接管检测、未知投递状态禁止盲目重试。

---

## 二、整体分层架构与核心数据流

### 2.1 六层架构设计

系统由下至上划分为六个松耦合层次，核心守护进程（`twin-core`）统一编排，接入层、Agent 底座层与知识源均以标准化插件接口接入：

1. **接入层（IM Connector Layer）**：封装钉钉、飞书及后续 IM 平台的事件长连接/轮询、历史消息查询、已读态查询、媒体下载与消息发送，对外只吐出标准化 `EventEnvelope`。
2. **编排与策略层（Orchestration & Guardrail Layer）**：负责入站过滤（官方号/黑名单/工作时间窗）、去重幂等、多模态预处理（图片视觉/语音 ASR 归并）、滑动静默窗口调度、三段式真人介入检测、防循环/防注入安全护栏与出站投递状态机。
3. **Agent 底座适配层（Multi-CLI Agent Runtime Layer）**：通过 `CapabilityProbe` 与四种传输适配器（`stream-json` 常驻池、`oneshot-exec`、`acp-stdio`、`pty-fallback`）纳管 8 类及以上 CLI Agent，提供统一会话管理、超时治理、轮次重置与主备降级路由。
4. **上下文与知识层（Context & Knowledge Layer）**：由「个人上下文引擎（实体关系图谱 + 风格记忆 + 习惯台账）」与「知识学习与召回引擎（本地/在线源同步 + FTS5/向量/图谱混合召回 + 静默期异步预取 + ACL 披露边界）」组成。
5. **MCP 与技能生态层（MCP & Skill Governance Layer）**：维护统一声明式 MCP/Skill 注册表、系统 Keychain/Vault 凭据注入、本地 `MCP Broker` 统一代理与按底座差异化编译投影的 `Target Config Compiler`。
6. **控制面与可观测层（Control Plane & Observability Layer）**：提供本地 REST/SSE API、内嵌 Web 控制台（实时日志看板、四宫格上下文工作台、知识源管理、草稿审核、MCP/Skill 开关）、SQLite WAL 隐私审计库、JSONL 备份与反馈闭环。

### 2.2 整体分层架构图

```mermaid
flowchart TB
    subgraph L6["控制面与可观测层 (Control Plane)"]
        WEB["本地 Web 控制台 (看板 / 图谱 / 知识 / 审核 / MCP)"]
        CLI["twin CLI (daemon / doctor / context / mcp)"]
        AUDIT[("SQLite WAL 审计与运行态库 + JSONL 备份")]
    end

    subgraph L1["接入层 (IM Connectors)"]
        DT["钉钉 Connector (dws / Stream)"]
        FS["飞书 Connector (WS / OpenAPI)"]
        EXT["扩展 IM Connector (企微 / Slack / TG)"]
    end

    subgraph L2["编排与策略层 (Orchestration & Guardrails)"]
        INGEST["入站归一化 / 去重 / 官方号与时段过滤"]
        MEDIA["多模态预处理 (语音 ASR / 图片解析)"]
        SILENCE["滑动静默窗口 + 三段式真人接管检测"]
        ROUTER["Prompt 装配器 + 安全护栏 + 出站幂等投递"]
    end

    subgraph L4["上下文与知识层 (Context & Knowledge)"]
        CTX["个人上下文引擎 (Markdown SSOT + 派生图索引 + 风格记忆)"]
        KNOW["知识学习与混合召回 (本地文件 + 在线文档 + FTS/向量)"]
        PREFETCH["静默期并发预取器 (Local + Online)"]
        UPDATER["异步提炼队列 (聊天 / 听记 / 材料 -> Draft 提案)"]
    end

    subgraph L3["Agent 底座适配层 (BYO-Agent Runtime)"]
        PROBE["CapabilityProbe 能力探针 & 主备路由器"]
        POOL["Worker 进程池 (stream-json / oneshot / acp / pty)"]
        AGENTS["agy / Claude Code / OpenCode / Codex / Hermes / dsh / CodeBuddy / Qoder"]
    end

    subgraph L5["MCP 与技能生态层 (MCP & Skill Governance)"]
        REG["统一声明式注册表 (mcps.yaml / SKILL.md)"]
        VAULT["凭据抽象层 (Keychain / Encrypted Vault)"]
        BROKER["本地 MCP Broker 网关 & Target Config Compiler"]
    end

    DT & FS & EXT --> INGEST
    INGEST --> MEDIA --> SILENCE
    SILENCE -->|触发预取| PREFETCH
    PREFETCH --> CTX & KNOW
    SILENCE -->|到期复检通过| ROUTER
    ROUTER -->|装配上下文| CTX & KNOW
    ROUTER --> PROBE --> POOL --> AGENTS
    BROKER -.->|编译投影 / 统一代理| POOL
    REG & VAULT --> BROKER
    ROUTER -->|发送回执| DT & FS & EXT
    ROUTER & SILENCE -->|哈希脱敏落库| AUDIT
    ROUTER -->|异步入队| UPDATER --> CTX
    WEB & CLI --> AUDIT & CTX & KNOW & REG & PROBE
```

### 2.3 核心业务时序图（入站消息 → 静默代回 + 异步沉淀）

```mermaid
sequenceDiagram
    autonumber
    participant IM as IM连接器
    participant Orch as 编排与静默调度器
    participant Media as 多模态预处理器
    participant Prefetch as 静默期并发预取器
    participant Agent as Agent 底座池
    participant Audit as 审计与反馈库
    participant Updater as 异步上下文提炼器

    IM->>Orch: 推送标准化 EventEnvelope (含 trace_id)
    Orch->>Orch: 去重 / 官方号过滤 / 黑名单 / 工作时段检查
    Orch->>IM: 阶段1复检 (mark_as_read=false 查历史与已读态)
    alt 本人已介入或命中跳过策略
        Orch->>Audit: 记录 decisions (SKIPPED)
    else 进入静默窗口
        opt 语音或图片消息
            Orch->>IM: 下载媒体资源
            Orch->>Media: 语音独立 ASR 转写 / 图片元信息提取
            Media-->>Orch: 返回文本载荷并归并入当前会话批次
        end
        Orch->>Orch: 启动或重置滑动静默计时器 (默认 30s)
        par 静默期内并行预取
            Orch->>Prefetch: 触发本地关系图谱检索 (Sender + 关键词 + 1跳)
            Orch->>Prefetch: 触发在线知识库检索与本地知识混合召回
        end
        Note over Orch: 30s 内无新消息且未被取消 -> 窗口到期
        Orch->>IM: 阶段2复检 (查本人新回复 / readStatus=READ / 原消息撤回)
        alt 检测到真人接管或撤回
            Orch->>Audit: 记录 decisions (ABORTED_HUMAN_TAKEOVER)
        else 确认需要代回
            Prefetch-->>Orch: collect 预取结果并按 Token 预算裁剪
            Orch->>Agent: 下发受控 Prompt (不可信边界隔离 + 风格记忆 + 上下文)
            Agent-->>Orch: 返回结构化决策与回复正文 (含引用溯源)
            Orch->>IM: 阶段3发送前最终复检 (防推理期间真人手回)
            alt 最终复检通过
                Orch->>IM: 发送引用回复 (携带 AI 标识与幂等键)
                IM-->>Orch: 返回投递回执 (SENT / UNKNOWN)
                Orch->>Audit: 写入 outbound 与脱敏摘要
                Orch-->>Updater: 异步投递脱敏对话片段至提炼队列
            else 推理期间真人已介入
                Orch->>Audit: 记录 decisions (ABORTED_BEFORE_SEND)
            end
        end
    end
    Updater->>Updater: 抽取实体/关系/事实 -> 生成 Markdown Draft 提案
    Note over Audit,IM: 每小时汇总卡片 + 用户点赞/需改进回调 -> 写入 feedback 表调优风格记忆
```

---

## 三、五大核心模块详细设计

### 3.1 模块 1：IM 连接器与事件订阅层

#### 3.1.1 核心抽象与标准化契约

所有 IM 平台差异必须在连接器内部收敛，核心引擎只面向统一的事件信封、能力声明与连接器接口编程：

```python
from enum import Enum
from typing import Literal, Optional, Sequence
from pydantic import BaseModel, Field

class TrustZone(str, Enum):
    OWNER_SELF = "owner_self"          # 主人自己与分身的私密对话
    INTERNAL_DM = "internal_dm"        # 同组织内部单聊
    INTERNAL_GROUP = "internal_group"  # 同组织内部群
    EXTERNAL = "external"              # 外部联系人/客户群

class ContentBlock(BaseModel):
    kind: Literal["text", "quote", "forward", "image", "voice", "unsupported"]
    text: Optional[str] = None
    media_ref: Optional[str] = None    # 平台侧临时媒体句柄，仅内存态传递
    quoted_message_id: Optional[str] = None
    forward_items: list[dict] = Field(default_factory=list)
    raw_type: Optional[str] = None     # 如 red_packet / file / video

class EventEnvelope(BaseModel):
    schema_version: str = "1.0"
    connector_id: str                  # e.g. "dingtalk:work" / "feishu:corp"
    workspace_id: str
    platform: Literal["dingtalk", "feishu", "wecom", "slack", "telegram", "discord", "whatsapp", "custom"]
    event_kind: Literal["message_received", "message_recalled", "card_action", "read_receipt"]
    event_id: str                      # 原始平台事件 ID（仅内存态，落库前哈希）
    conversation_id: str
    conversation_type: Literal["dm", "group"]
    message_id: str
    sender_id: str
    sender_display_name: str
    is_from_owner: bool = False
    is_mention_owner: bool = False
    is_mention_all: bool = False
    trust_zone: TrustZone
    blocks: list[ContentBlock]
    occurred_at_ms: int
    trace_id: str                      # SHA-256("trace|connector|conv|msg|event")

class ConnectorCapabilities(BaseModel):
    personal_identity: bool            # 是否支持个人身份收发（如 dws）
    bot_identity: bool                 # 是否支持机器人身份（如飞书 App Bot）
    supports_read_status: bool         # 是否支持查询消息级 readStatus=READ
    supports_unread_safe_history: bool # 拉取历史是否支持 mark_as_read=false
    supports_quote_reply: bool
    supports_recall_event: bool
    supports_interactive_card: bool
    supports_media_download: bool
```

#### 3.1.2 连接器插件协议与生命周期

- **标准接口 `IMConnector`**：定义 9 个生命周期方法：`init(config, secrets)` → `capabilities()` → `health_check()` → `subscribe(on_event)` → `fetch_history(conv_id, limit, mark_as_read=False)` → `check_read_state(conv_id, message_ids)` → `download_media(media_ref)` → `send_reply(OutboundMessage) -> DeliveryReceipt` → `shutdown()`。
- **双接入形态**：
  - **进程内插件（In-Process Python Adapter）**：用于内置的钉钉、飞书官方维护连接器，零 IPC 开销。
  - **进程外标准协议（JSON-RPC 2.0 over stdio）**：供社区使用 Go/Node/Rust 编写第三方 IM 连接器（如 WhatsApp Bridge、Telegram、Discord），由核心引擎托管子进程并在异常退出时按退避策略拉起。

#### 3.1.3 钉钉与飞书优先适配要点

| 平台 | 一期接入方式 | 能力差异与工程适配策略 |
| :--- | :--- | :--- |
| **钉钉（首选，无缝兼容原型）** | 双模式驱动：<br>1. `dingtalk-dws`（复用本机 `dws` CLI 个人事件流 `o2o_all` / `at` / `card_action`，个人身份代回）<br>2. `dingtalk-stream`（企业内部应用 Stream 长连接，机器人身份） | 完整支持 `readStatus=READ`、显式 `mark_as_read=false`、引用回复、个人卡片回调与钉钉知识库预取；内置 `dws` 进程看门狗与断流重连。 |
| **飞书（优先同步支持）** | 官方 `lark-oapi` WebSocket 长连接模式（无需公网 Webhook IP，完全适配 Local-First 本机运行），订阅 `im.message.receive_v1`、`im.message.recalled_v1`、`card.action.trigger` | 飞书原生接口以机器人/应用身份为主，个人级 `readStatus` 在普通单聊/群聊中受接口权限限制；连接器通过 `ConnectorCapabilities(supports_read_status=False)` 显式声明，编排层自动切换为「历史消息发送者比对 + 撤回事件监听 + 更保守的静默窗口」降级检测策略；支持通过 `reply` API 原生引用回复并附带卡片反馈按钮。 |

#### 3.1.4 滑动静默窗口、三段式真人接管与去重幂等

1. **全链路 `trace_id` 与幂等设计**：
   - `trace_id = SHA-256(f"trace|{connector_id}|{conversation_id}|{message_id}|{event_id}")`，在 SQLite `events` 表通过 `UNIQUE(trace_id)` 实现强去重，防止长连接重推导致重复处理。
   - **同会话批次聚合（Debounced Batch）**：同一会话在静默窗口内连续发来 3 条短消息（如文字+语音+追问），`SilenceScheduler` 将其归并为同一个 `batch_id`，每次新消息到达重置倒计时（默认 30s，可按私聊/群聊、工作时段配置，且设置最大累计等待上限 `max_wait_sec=120s` 防止对方持续刷屏导致永不触发）。
2. **三段式真人接管状态机**：
   - **阶段 1（入站前检）**：若收到 `is_from_owner=True` 事件，立即调用 `cancel_conversation(conv_id)` 撤销该会话所有挂起批次；收到 `message_recalled` 事件则调用 `drop_message(conv_id, msg_id)`（若批次变空则取消）。
   - **阶段 2（静默到期复检）**：拉取最近 N 条历史（强制 `mark_as_read=false`），若期间出现主人发言、目标消息已被标记 `READ` 或已撤回，整段放弃代回并写入 `decisions(ABORTED_HUMAN_TAKEOVER)`。
   - **阶段 3（发送前终检）**：CLI Agent 生成回复往往耗时 3~15 秒，真正调用 `send_reply` 前必须再执行一次轻量历史/已读复检，杜绝「刚手回完，分身又发一条」的尴尬冲突。
3. **未知投递状态不盲目重试**：
   - 每次出站携带 `idempotency_key = SHA-256(f"out|{batch_id}|{attempt_group}")`。若发送请求发生网络超时或平台返回不确定状态，记录为 `DELIVERY_UNKNOWN` 并触发冷却告警，**严禁自动重试**以免双发刷屏。

#### 3.1.5 多模态预处理与过滤策略引擎

- **多模态流水线**：
  - 文本/引用/合并转发：递归展开被引用消息与合并转发记录，标注说话人与时间。
  - 语音消息：下载音频 → 路由至独立一次性 ASR 引擎（支持本机 `whisper.cpp` / `faster-whisper` 或指定云端轻量 ASR，绝不阻塞主 Agent 常驻会话）→ 转写文本以 `[语音转写]` 标记回填至同一静默批次。
  - 图片消息：下载图片至会话临时隔离目录（回复完毕立即清理）；若当前主 CLI Agent 原生支持视觉输入则直接传递受控本地路径，否则先走轻量视觉描述模型提取摘要再注入 Prompt。
  - 显式跳过类型：红包、大文件附件、视频、`@所有人` 默认记录 `SKIPPED_UNSUPPORTED_TYPE`（支持策略覆写）。
- **入站过滤规则链**：按固定顺序执行：`去重检查` → `防自循环检查` → `官方号/系统号过滤（展示名正则 + 平台 bot 标记）` → `发送方/会话黑白名单` → `工作时间窗口（work_hours.windows，支持星期+多时段+节假日覆盖）`。

---

### 3.2 模块 2：Agent 底座适配层

#### 3.2.1 统一运行时抽象

将不同厂商、不同交互协议的 CLI Agent 抽象为统一接口，使上层编排引擎完全感知不到底层切换的是 `agy`、`Claude Code` 还是 `Codex`：

```python
class TransportMode(str, Enum):
    STREAM_JSON_DAEMON = "stream_json_daemon"  # 常驻双向 JSONL（零冷启动）
    ONESHOT_EXEC = "oneshot_exec"              # 单次执行结构化输出
    ACP_STDIO = "acp_stdio"                    # Agent Client Protocol / JSON-RPC stdio
    PTY_FALLBACK = "pty_fallback"              # 伪终端哨兵兜底

class AgentRequest(BaseModel):
    trace_id: str
    workspace_id: str
    role: Literal["im_reply", "context_extract", "knowledge_qa", "owner_command"]
    system_instructions: str
    context_blocks: list[dict]                 # 预算裁剪后的上下文块
    user_payload: str                          # 包裹在 untrusted fence 中的消息
    image_paths: list[str] = Field(default_factory=list)
    tool_policy: Literal["none", "read_only", "controlled_write"]
    timeout_sec: int = 60
    response_schema: Optional[dict] = None     # 期望的结构化决策输出契约

class AgentStreamChunk(BaseModel):
    kind: Literal["thinking", "tool_call", "tool_result", "text_delta", "usage", "final", "error"]
    content: str = ""
    metadata: dict = Field(default_factory=dict)

class AgentResponse(BaseModel):
    action: Literal["reply", "skip", "escalate_to_owner"]
    reply_text: Optional[str] = None
    reason: str = ""
    citations: list[str] = Field(default_factory=list)
    confidence: float = 0.0
    model_used: str = ""
    usage: dict = Field(default_factory=dict)
    latency_ms: int = 0
```

#### 3.2.2 8 类 CLI Agent 共性抽象与差异适配矩阵

8 类 Agent 底座使用 4 种传输模式。下表列出各底座的适配策略。

| Agent 底座 | 主传输模式（及降级模式） | 会话与系统指令注入机制 | 权限控制与 MCP/Skill 投影方式 | 工程适配关键点 |
| :--- | :--- | :--- | :--- | :--- |
| **`agy`（反重力）** | `stream_json_daemon`（常驻 Worker + UDS/stdio 双向 JSONL） | `--input-format stream-json --output-format stream-json`，系统指令通过隔离工作区指令文件 + 首轮设定注入 | 编译生成隔离 `agent-settings.json`（`permissions.allow/deny`）+ MCP Broker 配置 + Skill 目录软链 | 完整继承现有 `agy-daemon.py` 能力：支持 `max_turns` 轮次重置与瞬态启动错误检测自动拉起。 |
| **`Claude Code` (`claude`)** | `stream_json_daemon` / `oneshot_exec`（`-p --output-format stream-json --verbose`） | `--append-system-prompt` 或隔离目录 `CLAUDE.md`；短任务可用 `--resume <session_id>` 复用会话 | `--mcp-config <isolated.mcp.json>` + `--allowedTools` / `--disallowedTools` + `.claude/skills/` 投影 | 严格通过 `--strict-mcp-config` 屏蔽宿主机全局 MCP，防止越权调用个人写工具。 |
| **`Codex` (`codex`)** | `oneshot_exec`（`codex exec --json`）或 `acp_stdio`（按版本探针识别） | 隔离目录 `AGENTS.md` + `-c` 命令行配置覆写 + `codex exec resume` | 隔离 `CODEX_HOME` 下生成精简 `config.toml`（MCP Broker）+ `--sandbox read-only` + Skills 投影 | 原生沙箱能力极强，IM 自动代回角色强制指定 `--sandbox read-only --ask-for-approval never`。 |
| **`OpenCode` (`opencode`)** | `acp_stdio`（`opencode acp`）或 `oneshot_exec`（`opencode run --format json`） | 隔离工作目录 `AGENTS.md` + 独立 `opencode.json` | 编译 `opencode.json` 中的 `mcp` 与 `permission` 字段，结合 `OPENCODE_CONFIG` 环境变量隔离 | 多模型后端原生支持度高，适合作为多厂商模型统一网关型底座。 |
| **`Hermes` (`hermes`)** | 探针优先 `acp_stdio` / `oneshot_exec`；无 JSON 模式时自动降级 `pty_fallback` | 通过隔离工作目录指令文件与环境变量 `HERMES_HOME`（若支持）或 Prompt 前缀装配 | 通过本地 MCP Broker 配置文件投影；若不支持原生 Skill 发现则降级为 Progressive Disclosure 索引注入 | 适配器采用声明式 CLI 模板（`agent-adapter.yaml`），随上游 CLI 参数演进可热更新适配模板而免改核心代码。 |
| **`dsh`** | 优先 `oneshot_exec`（结构化输出子命令）/ `acp_stdio`；交互态降级 `pty_fallback` | 隔离目录上下文文件 + 显式系统提示词参数/前置封装 | 通过 MCP Broker 注入或 `twin-tool` CLI shim 代理调用工具，统一受 Broker 鉴权 | 需通过 `CapabilityProbe` 检测钉钉/数字员工本机登录态与非交互模式参数，避免卡在交互确认提示。 |
| **`CodeBuddy` (`codebuddy`)** | 优先 `oneshot_exec`（headless/print 模式 + JSON 输出）/ `acp_stdio`；降级 `pty_fallback` | 隔离目录规则文件（如 `.codebuddy/` / `AGENTS.md`）+ CLI Prompt 参数 | 隔离配置目录编译 MCP Broker 入口；开启只读策略并由 Broker 兜底拦截写操作 | 探针自动识别 headless flag 与免确认参数，防止工具审批阻塞导致超时。 |
| **`Qoder` (`qoder`)** | 优先 `oneshot_exec` / `acp_stdio`；降级 `pty_fallback` | 隔离目录规则文件 + CLI Prompt 参数 | 隔离配置目录编译 MCP Broker 入口 + Skill 投影或 Prompt 摘要注入 | 同上，若仅支持交互终端则走 `pty_fallback`（哨兵帧切分 + ANSI 清洗 + 静默收尾检测）。 |

#### 3.2.3 进程池、超时治理与隔离工作区

- **按角色隔离的 Worker 池**：每个 `(workspace_id, agent_profile, role)` 维护独立 Worker 池与隔离运行目录（`.twin/runtime/<workspace>/<profile>/<role>/`）。**IM 自动代回 Worker** 与 **后台图谱提炼 Worker** 物理分离，避免后台长耗时的文档抽取阻塞实时 IM 代回。
- **常驻守护与弹性回收**：
  - `stream_json_daemon` / `acp_stdio` 模式维持温热进程，每处理 `max_turns`（默认 20~30 轮）或 RSS 内存超阈值时在空闲间隙自动优雅重启，防止长会话上下文膨胀与内存泄漏。
  - 捕获瞬态初始化错误（如首轮连接重置、Auth token 刷新失败）自动指数退避重拉（最多 2 次），不将偶发基础设施抖动暴露为代回失败。
  - 严格进程组超时控制：`soft_timeout` 尝试发中断取消，`hard_timeout` 向整个进程组发送 `SIGTERM` → 3s 后 `SIGKILL`，杜绝僵尸子进程或孤儿 MCP 进程。

#### 3.2.4 启动期能力探针 `CapabilityProbe` 与降级路由

系统启动、配置变更或新增 Agent 底座时，自动运行异步探针并缓存 `AgentCapabilityManifest`（支持 `twin doctor` 手动触发）：

1. **二进制与版本探测**：检查可执行文件路径、版本、登录认证状态（避免未登录 CLI 反复报错）。
2. **协议与参数探测**：解析 `--help` 并运行 1 次无工具轻量 `echo/ping` 探活，判定支持的最高优先级传输模式（`stream_json_daemon > acp_stdio > oneshot_exec > pty_fallback`）。
3. **特性矩阵探测**：判定是否支持原生结构化 JSON 流、原生图片输入、原生 MCP 配置、原生只读沙箱。
4. **主备降级路由（Fallback Chain）**：每个 Workspace 可配置有序底座链（例如 `primary: agy` → `fallback_1: claude-code` → `fallback_2: codex`）。当主底座连续失败达到熔断阈值（如 3 次）或处于认证失效/限流状态时，路由器在**半开熔断周期内**自动无感切换至备用底座，同时在 Web 控制台与通知卡片中告警。

---

### 3.3 模块 3：个人上下文引擎

本模块以 Markdown 个人知识图谱为核心，按工作区隔离个人档案、协作关系、项目进度与表达偏好。

#### 3.3.1 四层个人上下文模型

1. **实体与关系层（Entity & Relation Graph）**：
   - 标准目录分层：`people/`（含主人中心页）、`orgs/`、`projects/`、`knowledge/`（`kind: meeting | document | conclusion | item`）、`topics/`、`sources/`。
   - 统一 YAML Frontmatter：保留 `type`、`id`（稳定短 slug，严禁外部平台 ID）、`name`、`aliases`、`updated`、`status (active|draft)`、`graph.relationships[]`。
   - **可扩展受控谓词词表**：内置默认词表（`认识 / 同事 / 上级 / 下级 / 客户 / 合作 / 同一部门 / 同一项目 / 参与 / 源自 / 涉及`），支持按 Workspace 扩展自定义领域谓词；每条边强制携带 `predicate`、`object ([[wikilink]])`、`evidence`（日期+展示名+短摘述）、`confidence (high|medium|low)`、`status (confirmed|inferred)`、`as_of`、`verification (org_backed|chat_backed|inferred|user_confirmed)`。
2. **个人风格与表达记忆层（Persona & Style Memory）**：
   - 结构化 Markdown + YAML（`profile/style.md` 与派生 `style_memory.json`）：定义默认语气、长度偏好、常用口头禅/禁用词、按关系角色差异化策略（如对上级先给结论、对平级简短直接、对外部客户礼貌保守），并挂载来自 `feedback` 表的正向示例与负向纠偏条目。
3. **工作习惯与规则台账层（Work Habits & Ledger）**：
   - 存放 `profile/habits.md`（常用联系人映射、工作节奏、优先关注事项）、`profile/ledger.md`（当前活跃项目台账与待跟进事项）、`profile/boundaries.md`（绝对禁答/需转真人的敏感红线话题，如报价审批、人事薪酬、法务承诺）。
4. **情景工作记忆层（Episodic Working Memory）**：
   - 存储最近 7 天内已脱敏的跨会话交互摘要（保存在 SQLite 运行态表而非污染长期图谱），解决「上午在单聊刚聊过，下午在群里被问起」的短期连续性问题，到期自动过期或经提炼晋升至 `knowledge/`。

#### 3.3.2 Markdown-First SSOT 与可重建派生索引

- **唯一事实源铁律**：所有持久化上下文资产必须是纯文本 Markdown 文件，用户随时可用 Obsidian / VS Code / Git 直接编辑。
- **增量文件监听与派生索引**：守护进程运行文件监听器（`watchfiles`），按文件 SHA-256 增量解析 Frontmatter、Markdown 章节 AST 与 `[[wikilink]]`，写入派生库 `.twin/index/<workspace>/context_index.db`（实体表、关系邻接表、FTS5 倒排索引）。执行 `twin context rebuild` 可在秒级内完全删除并从 Markdown 重建整个索引库。

#### 3.3.3 热/冷上下文装配管线与 Token 预算裁剪

为保证回复精准且不爆上下文窗口，Prompt 装配器采用**分层预算 + 确定性打分裁剪**：

| 上下文分层 | 加载方式 | 默认预算上限 | 召回与打分策略 |
| :--- | :--- | :--- | :--- |
| **热上下文（Hot）** | 内存常驻缓存，文件变更时刷新 | `<= 800 tokens` | 主人中心画像 + 风格记忆核心规则 + 禁答红线 + 匹配到的联系人角色策略 |
| **人物与关系图谱（Cold-Graph）** | 静默期异步检索 | `<= 1400 tokens`（默认上限 `MAX_PAGES=6`, `MAX_POINTS=4`, `MAX_RELS=6`） | 发送方精确/别名匹配高权重（`SENDER_SCORE=100`）+ 正文实体提及打分 + 1 跳关联页扩展；关系按 `verification (user_confirmed > org_backed > chat_backed > inferred)` 与 `as_of` 新近度排序 |
| **相关知识与台账（Cold-Knowledge）** | 静默期混合召回 | `<= 1800 tokens` | 融合本地 `knowledge/` + 模块 4 外部挂载源 + 在线空间预取结果，按相关性与时效去重裁剪 |
| **近期会话历史（Ephemeral）** | 复检时拉取 | `<= 1200 tokens` | 同会话最近 N 条消息（默认 10~15 条）+ 7 天内同发送方脱敏情景摘要 |

#### 3.3.4 静默期异步预取（Silence-Window Prefetcher）

- 消息在 `T+0s` 进入静默窗口时，立即并发派生两路预取任务：本地图谱+本地知识库检索（通常 `< 150ms`）与在线知识源检索（通常 `1~4s`）。
- 若静默窗口内有新消息追加，增量提取新增实体与关键词，复用已有缓存并发起补充查询。
- 静默到期触发生成时调用 `collect(timeout=1.5s)`，直接拿到已就绪结果拼装 Prompt，将感知推理延迟降到最低；超时未返回的慢在线源自动跳过并记入指标，绝不卡死主回复链路。

#### 3.3.5 自动提炼 → 草稿（Draft）→ 人工审核闭环

1. **多源异步提炼队列（`ContextUpdater`）**：统一消费三类异步输入——脱敏聊天批次摘要、会议听记（如钉钉 AI 听记 / 本地音频转写）、群聊工作材料。
2. **结构化保护与防覆写机制**：
   - 使用 AST 级 Markdown 段落解析器定位人物页固定结构（`要点` → `与主人的往来事实` → `主人对该人的总结` → `该人对主人的总结` → `相关`）。
   - **严格禁止覆盖人类手写区域**（特别是 `主人对该人的总结` 等标注人工维护的段落）；关系边严格以 `(predicate, object)` 为复合主键增量合并，高可信度（`user_confirmed`）永不被低可信度（`inferred`）降级。
   - 继承「项目晋升门槛」（默认：至少 2 个不同日期且累计提及 >= 3 次才创建 `projects/` 独立页面），防止一次性闲聊污染图谱。
3. **两级落盘模式（可按 Workspace 配置）**：
   - `review_first`（默认推荐）：自动提炼结果先生成结构化 `ContextProposal`（含 Markdown Unified Diff 与证据摘要）进入 `context_proposals` 表，在 Web 控制台或每日卡片中供主人一键批准（`confirmed`）、微调或驳回。
   - `auto_draft_merge`：自动以 `status: draft`、`verification: inferred` 写入受控机器区块并做 Git commit 快照，主人事后随时可批复转正或一键回滚。

#### 3.3.6 多工作空间隔离

每个 `Workspace`（如 `work-company-a`、`personal`、`consulting`）拥有独立的 Markdown Vault 目录、独立派生索引、独立风格记忆、独立 IM Connector 绑定和独立 Agent Profile。核心引擎在数据访问层强制校验 `workspace_id`，从代码与物理目录双重杜绝工作人脉、内部项目泄露到个人或副业会话中。

#### 3.3.7 个人图谱工作台

`GET /api/context/workbench?workspace=<id>` 在同一 SQLite 只读事务中读取已索引的实体、关系与个人档案。省略工作区参数时使用默认工作区。工作台仅供本机控制台查看，包含主人可见的 Markdown 正文和关系证据。重建索引后立即反映源文件变化，空工作区保留四张习惯提示卡和空列表。

| 返回字段 | 数据与交互 |
| --- | --- |
| `habits` | 从档案和本人页的标注或章节提取表达风格、工作节奏、决策偏好、关注焦点。每张卡含 `key`、`title`、`text`。 |
| `people` | `owner` 为中心，`nodes` 为其他人物，`edges` 为人物之间的协作边。详情保留 `relations` 中谓词的原始方向、证据和相邻实体 ID。 |
| `ledger` | 按 `updated_at` 倒序展示 `todo`、`watch`、`done`，勾选状态优先于章节。条目以 `entity_id` 跳转回来源页。 |
| `projects` | `owner`、项目 `items` 和组织 `customers` 组成关联画布。按稳定 ID 去重参与人，共享至少两位参与人时绘制虚线。全景按里程碑、决策、风险、事项和参与人展开，详情抽屉可核对原文。 |
| `entity_stats` | 保留原始实体类型并分别计数，包含人物和项目之外的知识、主题与来源。 |

全局搜索复用 `GET /api/context/search`。详情页用 `GET /api/context/assemble` 试算上下文块与 Token 预算。原有 `GET /api/context/graph` 与 `POST /api/context/rebuild` 的请求及响应格式保持不变。编写示例见 [README](../README.md#使用个人图谱工作台)。

---

### 3.4 模块 4：知识学习与召回层

#### 3.4.1 统一知识源连接器体系

将本地文档与在线文档抽象为统一的 `KnowledgeSourceConnector`（`list_changes`, `fetch_document`, `live_search`, `health_check`）：

| 类别 | 支持的知识源 | 同步与召回模式 | 解析与处理方案 |
| :--- | :--- | :--- | :--- |
| **本地源** | Markdown / Obsidian 目录 | 文件监听 + 增量索引 | 原生读取 Frontmatter、标题树与双向链接 |
| **本地源** | PDF / Docx / PPTX / XLSX | 文件监听 + 增量索引 | 统一解析管线（`pymupdf` / `markitdown` / `python-docx` / 可选本地 OCR），输出规范化 Markdown |
| **本地源** | 本地代码仓库 | Git commit/mtime 增量索引 | 严格尊重 `.gitignore`，跳过二进制/构建产物；按语言 AST（`tree-sitter`）提取文件摘要、类与函数签名块 |
| **本地源** | 音视频与会议听记 | 增量摄入 + 自动入上下文提炼队列 | 支持导入已有逐字稿/摘要，或调用本地 ASR 转写并按议题/发言人分段 |
| **在线源** | 钉钉知识库 / 在线文档 | **双模式**：静默期实时检索（继承 `kb_space.py`）+ 可选定时增量镜像到本地缓存 | 通过 `dws` / 开放 API 按空间 ID 挂载，记录文档 `revision` 实现增量更新 |
| **在线源** | 飞书知识库 / 云文档 | **双模式**：定时增量拉取（基于 `obj_edit_time`）+ 实时搜索预取 | 调用飞书 Wiki/Docx API 转为规范化 Markdown 缓存并保留原始文档 URL |
| **在线源** | 网页 / 博客 / RSS / 笔记（Notion 等） | 定时拉取 + ETag/Last-Modified 变更检测 | 正文去噪抽取（Readability/Trafilatura）为纯净 Markdown |

#### 3.4.2 增量变更检测与结构感知分块

- **统一摄入流水线**：`Source Watch/Poll → Content Hash (SHA-256) Diff → Canonical Markdown → Structure-Aware Chunking → Indexer (FTS5 + Optional Vector)`。
- **增量与墓碑删除**：`source_sync_state` 表记录每个文档的 `source_uri`, `content_hash`, `revision`, `last_seen_at`。内容未变直接跳过；源文档被删除或移出监听目录时触发软删除/物理清理对应 Chunk，防止召回已作废的过期文档。
- **结构感知分块策略**：
  - Markdown/文档：按 `H1~H3` 标题树切分（目标 300~600 tokens，15% overlap），每个 Chunk 头部注入面包屑路径（如 `[产品文档 > 架构设计 > 权限模型]`）。
  - 代码文件：按模块/类/函数边界切分，保留文件路径与符号名。
  - 会议听记：按议题/时间段切分，保留会议日期与参会主题元数据。

#### 3.4.3 混合召回与零重依赖降级设计

采用四路并发召回 + RRF（Reciprocal Rank Fusion）融合重排：
1. **词法检索（SQLite FTS5 / BM25）**：强制内置基线能力，配合中文分词器（如 `jieba` 预分词 + 字符 bigram 索引），对人名、项目代号、错误码、专有名词召回率极高。
2. **语义向量检索（可选增强，默认支持无向量平滑降级）**：基于 `sqlite-vec`（同库零外部服务进程），支持配置本地轻量 Embedding（如 Ollama / ONNX `bge-small-zh-v1.5`）或远端兼容 OpenAI 协议的 Embedding API。**若用户未配置任何 Embedding 模型，系统自动以纯 `FTS5 + 图谱跳转 + 在线预取` 稳定运行，零额外部署门槛。**
3. **图谱关联扩展**：将命中 Chunk 中关联的实体与关系图谱 1 跳链接互相增强。
4. **在线源实时预取**：在静默窗口期内实时查询钉钉/飞书在线空间，弥补定时同步的时间差。
5. **融合重排**：`Score = RRF(FTS, Vector, Online) * recency_decay(updated_at) * source_priority`，支持可选本地 Cross-Encoder Reranker。

#### 3.4.4 来源溯源（Citation）与访问披露边界（ACL）

- **全链路溯源**：每个知识 Chunk 绑定 `source_id`, `canonical_uri`, `title`, `section_path`, `updated_at`。Agent 回复时在结构化输出中返回引用 ID，内部审计日志完整记录依据来源；面向主人或内部群可按配置附带精简参考出处。
- **披露边界硬隔离（防信息越权泄露）**：每个知识源与文档目录强制标记 `disclosure_scope`：
  - `owner_only`（仅主人私密提问可用，例如个人日记、私人财务、敏感草稿，**所有对外/群聊代回在 SQL 检索阶段直接物理过滤**）
  - `workspace_internal`（允许在 `INTERNAL_DM` / `INTERNAL_GROUP` 中引用）
  - `external_safe`（允许在 `EXTERNAL` 外部客户/跨组织会话中引用，例如公开产品手册、FAQ）

---

### 3.5 模块 5：MCP 与技能（Skill）管理层

#### 3.5.1 统一声明式注册表与热插拔治理

- **统一 MCP 注册表（`registry/mcps.yaml`）**：声明所有 MCP Server 的连接方式（`stdio` / `sse` / `streamable-http`）、启动命令/URL、环境变量密钥引用（`secret://...`）、工具级读写属性标注（`read_only` / `write` / `destructive`）及启用的 Workspace/角色策略。
- **统一 Skill 注册表（`registry/skills/<skill-name>/SKILL.md`）**：完全遵循开放 `SKILL.md` 规范（YAML Frontmatter 定义 `name`, `description`, `triggers`, `required_mcps`, `allowed_tools`, `risk_level`，正文为操作规程，同级可附 `scripts/`、`references/`）。
- **多维度热插拔**：在 Web 控制台或 `twin mcp / twin skill` CLI 中支持按「全局 / Workspace / 角色（`im_reply` vs `owner_command`）」粒度动态启停。变更生效时自动重新编译投影并通知 Broker 刷新或对空闲 Worker 执行平滑滚动重启，无需中断主服务。

#### 3.5.2 凭据安全存储与零明文注入

- **抽象密钥后端 `SecretStore`**：
  - macOS：原生 `Keychain`（`security` / `keyring`）
  - Linux 桌面：`Secret Service (libsecret)`
  - Linux 无头服务器 / Docker：基于 `Age` 或 `AES-256-GCM + Argon2id` 的加密 Vault 文件（`secrets.vault.enc`，权限 `0600`），主密钥通过系统环境注入或启动期安全解锁。
  - Windows：`Windows Credential Manager`
- **零明文落盘原则**：YAML 配置与编译给 CLI Agent 的配置文件中**严禁出现真实 Token/API Key**，只存逻辑句柄 `secret://vault/feishu_app_secret`。真实密钥仅在核心进程内存内解析，通过子进程内存环境变量传递，绝不写入磁盘或审计日志。

#### 3.5.3 核心难点工程解法：跨异构 CLI Agent 的统一编译、投影与代理适配

不同 CLI Agent 对 MCP 和 Skill 的配置格式、搜索路径、权限控制能力极度割裂（如 Claude Code 用 `.mcp.json` + `.claude/skills/`，Codex 用 `config.toml` + `AGENTS.md`，OpenCode 用 `opencode.json`，agy 用 `agent-settings.json`，而部分轻量 CLI 甚至不具备细粒度工具权限控制或原生 MCP/Skill 支持）。系统采用**三层架构**彻底解决这一碎片化难题：

```mermaid
flowchart LR
    REG["统一声明式注册表 (mcps.yaml + SKILL.md)"] --> IR["Canonical IR (按 Workspace + Role 裁剪)"]
    VAULT["Keychain / Encrypted Vault"] --> BROKER

    subgraph COMPILER["Target Config Compiler (每 Worker 隔离目录)"]
        C_AGY["agy: agent-settings.json + skills/"]
        C_CC["Claude Code: .mcp.json + .claude/skills/"]
        C_CDX["Codex: isolated config.toml + AGENTS.md"]
        C_OC["OpenCode: opencode.json + skills/"]
        C_GEN["其他 CLI: 原生投影 或 Prompt 摘要 + twin-tool shim"]
    end

    subgraph BROKER["本地 MCP Broker 网关 (127.0.0.1 / UDS)"]
        AUTH["会话令牌鉴权 (Per-Worker Ephemeral Token)"]
        POLICY["工具白名单 / 只读拦截 / 频率限制"]
        MUX["多 MCP 聚合路由 (stdio / SSE / Streamable HTTP)"]
        TAUDIT["全量工具调用审计 (带 trace_id)"]
    end

    IR --> COMPILER
    IR --> POLICY
    COMPILER -.->|仅写入 Broker 单一入口，不含第三方密钥| AGENTS["各 CLI Agent 隔离 Worker"]
    AGENTS -->|MCP 协议 或 twin-tool CLI| AUTH --> POLICY --> MUX
    POLICY --> TAUDIT
    MUX --> UPSTREAM["上游真实 MCP Servers (注入真实 Secret)"]
```

1. **隔离运行目录投影（Zero Host Pollution）**：
   - `Target Config Compiler` 绝不修改用户宿主机全局的 `~/.claude`、`~/.codex`、`~/.config/opencode`。
   - 而是为每个 `(workspace, agent_profile, role)` 在 `.twin/runtime/` 下生成独立沙箱目录，通过 `HOME` / 专属环境变量（如 `CODEX_HOME`、`OPENCODE_CONFIG`）与 CLI 参数（如 `--settings`、`--mcp-config`）指向编译产物，彻底隔离宿主机人工开发环境与数字分身运行环境。
2. **本地 MCP Broker 网关（四大核心收益）**：
   - **单一入口适配**：核心进程内置轻量 `Local MCP Broker`，上游统一管理所有真实 MCP Server（聚合 stdio 子进程、SSE、Streamable HTTP），下游向任意 CLI Agent 只暴露**一个标准 MCP 入口**（支持本机 `streamable-http` 或轻量 `twin-mcp-bridge` stdio 转发器，携带短生命周期会话令牌）。
   - **凭据彻底隔离**：所有上游第三方 API Key 只存在于 Broker 进程内，CLI Agent 与大模型完全接触不到任何第三方密钥，彻底消除通过 Prompt Injection 读配置文件窃取密钥的风险。
   - **跨底座统一权限拦截与审计**：即使某个 CLI Agent（如部分版本 `dsh` / `qoder` / `hermes`）缺乏可靠的工具级禁用参数，Broker 也会在 `tools/list` 阶段直接裁剪掉该角色无权使用的工具，并在 `tools/call` 阶段二次校验策略（如 `im_reply` 角色硬禁止所有写工具），同时将每次工具调用附带 `trace_id` 记入 `tool_audit_logs`。
   - **无原生 MCP 底座兜底**：对于尚不支持标准 MCP 协议的 CLI Agent，自动注入内置 `twin-tool` CLI 工具（`twin-tool list` / `twin-tool call <tool> --json ...`），通过受控命令转发到同一本地 Broker，享有完全一致的鉴权、密钥隔离与审计能力。
3. **Skill 双模式投影（Native + Progressive Disclosure Fallback）**：
   - 支持原生 `SKILL.md` 目录发现的底座（如 `agy`、`Claude Code`、`Codex`、`OpenCode`）：将启用的 Skill 以只读软链（或受控拷贝）投影到隔离目录对应路径。
   - 不支持原生 Skill 发现的底座：编译器自动生成精简 `<available_skills>` 摘要索引（仅含 `name + description + 绝对只读路径`）注入 System Prompt，按需触发时由 Agent 读取完整 `SKILL.md` 正文，做到跨 8 类底座能力一致且不浪费初始 Token。

---

## 四、推荐技术栈与工程目录结构

### 4.1 技术栈选型与工程权衡

| 层级 | 推荐选型 | 核心选型理由（兼顾本地体验、原型复用与 Codex 开发效率） |
| :--- | :--- | :--- |
| **核心守护进程与编排引擎** | **Python 3.12+ (`uv` + `asyncio` + `Pydantic v2` + `FastAPI`)** | 1. 现有 `数字分身` 核心逻辑（`silence.py`, `wiki_retrieve.py`, `db.py`, `privacy.py`）均为 Python，可高保真提炼并重构，大幅压缩 Phase 1 工期。<br>2. Python 在文档解析（PDF/Docx/ASR）、SQLite/FTS5、`sqlite-vec`、子进程/PTY 托管与飞书/MCP 官方 SDK 上生态最成熟。<br>3. 强类型 `Pydantic v2` + `mypy/ruff/pytest` 对 Codex 自动化生成、单元测试与静态校验极其友好。 |
| **Web 控制台** | **React 19 + TypeScript + Vite + Tailwind CSS + TanStack Query + Cytoscape.js** | 组件生态成熟，Cytoscape.js/ECharts 原生胜任交互式人物/项目关系图谱渲染；构建为静态文件直接由 FastAPI 守护进程托管，**用户端零额外 Node 运行时依赖**。 |
| **本地存储与检索引擎** | **Markdown 文件系统 + SQLite 3 (WAL + FTS5 + 可选 `sqlite-vec`) + 小时分片 JSONL** | 零外部数据库进程（无需 Docker/Postgres/Redis），单机拷贝即备份；SQLite WAL 支持控制台高并发只读查询不阻塞主写入链路；文件权限 `0600`。 |
| **MCP Broker 与协议** | **Python 官方 `mcp` SDK + `httpx` + `anyio`** | 原生支持 stdio / SSE / Streamable HTTP 三种传输协议，与主事件循环无缝集成。 |
| **系统进程托管与跨平台** | **`twin daemon` CLI 封装 `launchd` (macOS) / `systemd --user` (Linux) / Task Scheduler (Windows)** | 统一安装、开机自启、日志轮转与健康巡检（`twin doctor`）；Phase 3 可无缝套一层 **Tauri 2** 轻量桌面壳提供托盘与引导向导。 |

### 4.2 Monorepo 工程目录结构

```text
digital-twin/
├── pyproject.toml                       # uv workspace 根配置、ruff/mypy/pytest 规范
├── README.md
├── docs/
│   ├── architecture/                    # 架构规范、契约文档与 ADR
│   └── schemas/                         # JSON Schema (config / manifest / event)
├── packages/
│   └── core/                            # Python 核心引擎与守护进程 (twin_core)
│       ├── pyproject.toml
│       └── src/twin_core/
│           ├── cli/                     # twin CLI 入口 (init/start/daemon/doctor/context/mcp)
│           ├── config/                  # Pydantic 配置模型、加载器、Workspace 解析
│           ├── security/                # 隐私哈希(privacy.py)、SecretStore(Keychain/Vault)、防注入边界
│           ├── storage/                 # SQLite WAL 引擎 (audit.db / runtime.db / context_index.db)、JSONL
│           ├── im/                      # 模块 1：IM 连接器抽象与实现
│           │   ├── base.py              # IMConnector / EventEnvelope / Capabilities
│           │   ├── registry.py          # 进程内 + JSON-RPC stdio 外部插件加载器
│           │   └── connectors/
│           │       ├── dingtalk_dws.py  # 钉钉个人事件流 (兼容原型 dws)
│           │       ├── dingtalk_stream.py
│           │       └── feishu_ws.py     # 飞书 WebSocket 长连接连接器
│           ├── orchestration/           # 编排与策略层
│           │   ├── pipeline.py          # 入站主链路与状态机
│           │   ├── filters.py           # 官方号正则 / 黑白名单 / work_hours / 防循环熔断
│           │   ├── media.py             # 图片预处理与独立一次性语音 ASR
│           │   ├── silence.py           # 滑动静默窗口与批次聚合调度器
│           │   ├── takeover.py          # 三段式真人接管复检器 (mark_as_read=false)
│           │   ├── prompt_builder.py    # 分层预算裁剪与安全边界 Prompt 装配
│           │   └── delivery.py          # 引用回复、AI 标记与未知投递态保护
│           ├── agents/                  # 模块 2：Agent 底座适配层
│           │   ├── base.py              # AgentRuntime / AgentRequest / StreamChunk
│           │   ├── probe.py             # 启动期 CapabilityProbe 与健康熔断路由
│           │   ├── pool.py              # 常驻 Worker 池、max_turns 回收、进程组超时
│           │   ├── transports/          # stream_json.py / oneshot.py / acp.py / pty.py
│           │   └── adapters/            # agy / claude_code / codex / opencode / hermes / dsh / codebuddy / qoder
│           ├── context/                 # 模块 3：个人上下文引擎
│           │   ├── markdown_parser.py   # Frontmatter + Markdown 段落 AST 解析与安全写回
│           │   ├── indexer.py           # 文件监听 + 派生 SQLite 图索引/FTS 重建
│           │   ├── retriever.py         # 发送方高权 + 关键词 + 1-2跳扩展 + 预算裁剪
│           │   ├── style_memory.py      # 风格记忆加载与 feedback 闭环更新
│           │   ├── prefetcher.py        # 静默期本地+在线并发预取器
│           │   └── updater.py           # 异步提炼队列 -> Draft 提案生成与人工审批应用
│           ├── knowledge/               # 模块 4：知识学习与召回层
│           │   ├── base.py              # KnowledgeSourceConnector & ACL DisclosureScope
│           │   ├── ingest.py            # 增量 Hash Diff + 结构感知分块 + 墓碑清理
│           │   ├── retrieval.py         # FTS5 + 可选 sqlite-vec + 图谱 + RRF 融合重排
│           │   ├── parsers/             # markdown / pdf / docx / code_ast / audio_minutes
│           │   └── sources/             # local_fs / dingtalk_wiki / feishu_wiki / web_page
│           ├── governance/              # 模块 5：MCP 与 Skill 管理层
│           │   ├── registry.py          # mcps.yaml & SKILL.md 加载与校验
│           │   ├── compiler.py          # 跨异构 CLI Agent 隔离配置编译与 Skill 投影
│           │   ├── mcp_broker.py        # 本地 MCP Broker 聚合代理、鉴权、策略拦截与审计
│           │   └── tool_shim.py         # 无 MCP 能力底座使用的 twin-tool CLI shim
│           └── api/                     # 控制面 FastAPI (REST + SSE 实时事件流 + 静态前端托管)
├── apps/
│   └── web-console/                     # React + TS + Vite 本地控制台
│       ├── package.json
│       └── src/
│           ├── pages/                   # Dashboard / ContextWorkbench / Knowledge / Proposals / McpSkills / Agents / Settings
│           └── components/              # GraphCanvas / TraceDrawer / DiffReviewer
├── plugins/                             # 示例外部连接器与内置基础 Skills
│   ├── connectors/                      # 外部 JSON-RPC IM Connector SDK 模板
│   └── skills/                          # 默认只读内置 Skills 示例
└── tests/
    ├── unit/                            # 静默状态机 / 哈希隐私 / AST 安全写回 / 编译器单测
    ├── integration/                     # Mock IM + Mock CLI Agent 端到端闭环测试
    └── fixtures/                        # 脱敏关系图谱样例与多模态消息样本
```

---

## 五、数据模型与核心契约摘要

### 5.1 统一配置文件结构

采用「全局配置 + 工作空间配置」两级 YAML 结构，所有密钥仅存逻辑引用，默认根路径 `~/.digital-twin/`：

```yaml
# ~/.digital-twin/config.yaml (全局配置)
version: "1.0"
daemon:
  host: "127.0.0.1"              # 局域网/Tailscale 访问时可显式绑定受控网卡 + 访问令牌
  port: 18790
  auth_token_ref: "secret://keychain/twin_console_token"
  log_retention_days: 30

privacy:
  hash_salt_ref: "secret://keychain/twin_privacy_salt"
  preview_max_chars: 80
  db_file_mode: "0600"
  strict_no_raw_id_in_vault: true

agents:
  profiles:
    agy-main:
      adapter: "agy"
      binary: "agy"
      transport: "auto"          # 由 CapabilityProbe 自动选择最优模式
      max_turns: 25
      timeout_sec: 45
    claude-fallback:
      adapter: "claude_code"
      binary: "claude"
      transport: "auto"
      timeout_sec: 60
    codex-readonly:
      adapter: "codex"
      binary: "codex"
      transport: "oneshot_exec"
      extra_args: ["--sandbox", "read-only"]

workspaces:
  - id: "work-main"
    config_path: "~/.digital-twin/workspaces/work-main/workspace.yaml"
```

```yaml
# ~/.digital-twin/workspaces/work-main/workspace.yaml (工作空间级配置)
workspace_id: "work-main"
display_name: "主工作空间"
vault_path: "~/Vaults/personal-graph"  # 已有 Markdown 个人知识图谱目录
owner:
  slug: "people/owner.md"
  display_names: ["我"]

im_connectors:
  - id: "dingtalk-work"
    type: "dingtalk_dws"
    enabled: true
    default_trust_zone: "internal_group"
    options:
      dws_profile: "default"
  - id: "feishu-work"
    type: "feishu_ws"
    enabled: true
    app_id: "cli_xxx"
    app_secret_ref: "secret://keychain/feishu_work_secret"

orchestration:
  silence_window_sec: 30
  max_batch_wait_sec: 120
  max_consecutive_auto_replies: 3
  cooldown_after_reply_sec: 20
  ai_disclosure_badge: "[AI分身代回]"
  work_hours:
    timezone: "Asia/Shanghai"
    windows:
      - days: ["mon", "tue", "wed", "thu", "fri"]
        start: "09:00"
        end: "20:30"
  filters:
    skip_types: ["red_packet", "file", "video"]
    skip_mention_all: true
    official_account_regex: ["助手$", "通知$", "机器人$", "^系统消息"]
    blocked_sender_hashes: []
    blocked_conversation_hashes: []

agent_routing:
  im_reply:
    chain: ["agy-main", "claude-fallback", "codex-readonly"]
    tool_policy: "read_only"
  context_extract:
    chain: ["claude-fallback", "codex-readonly"]
    tool_policy: "none"

context:
  proposal_mode: "review_first"  # review_first | auto_draft_merge
  project_promotion_min_days: 2
  project_promotion_min_mentions: 3
  budgets:
    hot_tokens: 800
    graph_tokens: 1400
    knowledge_tokens: 1800
    history_tokens: 1200

knowledge_sources:
  - id: "local-notes"
    type: "local_fs"
    path: "/Users/owner/Documents/WorkDocs"
    include: ["**/*.md", "**/*.pdf", "**/*.docx"]
    disclosure_scope: "workspace_internal"
  - id: "dingtalk-product-kb"
    type: "dingtalk_wiki"
    space_id: "space_xxx"
    mode: "live_prefetch_and_sync"
    disclosure_scope: "workspace_internal"

governance:
  enabled_mcps:
    im_reply: ["dingtalk-kb-readonly", "calendar-readonly"]
    owner_command: ["dingtalk-kb-readonly", "calendar-readonly", "todo-write"]
  enabled_skills:
    im_reply: ["concise-work-reply", "meeting-lookup"]
```

### 5.2 SQLite 核心表设计

按职责拆分三类本地 SQLite WAL 库（全部强制 `PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;`，权限 `0600`）：

```sql
-- ==========================================
-- 1. 审计库: audit.db (完整兼容并扩展原型四表)
-- ==========================================
CREATE TABLE events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id TEXT NOT NULL UNIQUE,             -- SHA-256("trace|conn|conv|msg|event")
    workspace_id TEXT NOT NULL,
    connector_id TEXT NOT NULL,
    conv_hash TEXT NOT NULL,                   -- SHA-256(salt + conversation_id)
    msg_hash TEXT NOT NULL,                    -- SHA-256(salt + message_id)
    sender_hash TEXT NOT NULL,                 -- SHA-256(salt + sender_id)
    sender_label TEXT NOT NULL,                -- 脱敏展示名
    conv_type TEXT NOT NULL,                   -- dm | group
    trust_zone TEXT NOT NULL,
    msg_kind TEXT NOT NULL,                    -- text | voice | image | quote | forward
    preview_text TEXT NOT NULL,                -- <=80字且已剥离敏感标识符
    occurred_at_ms INTEGER NOT NULL,
    created_at_ms INTEGER NOT NULL
);
CREATE INDEX idx_events_ws_time ON events(workspace_id, created_at_ms DESC);

CREATE TABLE decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id TEXT NOT NULL REFERENCES events(trace_id),
    batch_id TEXT,
    stage TEXT NOT NULL,                       -- inbound | silence_expire | pre_send | generate
    outcome TEXT NOT NULL,                     -- QUEUED | SKIPPED | ABORTED_HUMAN_TAKEOVER | ABORTED_RECALLED | FAILED | PROCEED
    reason_code TEXT NOT NULL,                 -- e.g. OFFICIAL_ACCOUNT / READ_STATUS_TRUE / WORK_HOURS_OFF
    detail_json TEXT,
    created_at_ms INTEGER NOT NULL
);

CREATE TABLE outbound (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id TEXT NOT NULL REFERENCES events(trace_id),
    batch_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    agent_profile TEXT NOT NULL,
    model_used TEXT,
    delivery_status TEXT NOT NULL,             -- SENT | FAILED | DELIVERY_UNKNOWN
    reply_preview TEXT NOT NULL,               -- <=80字脱敏预览
    citations_json TEXT,
    latency_ms INTEGER,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    created_at_ms INTEGER NOT NULL
);

CREATE TABLE feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    outbound_id INTEGER REFERENCES outbound(id),
    trace_id TEXT NOT NULL,
    rating TEXT NOT NULL,                      -- thumbs_up | needs_improvement | edited
    comment TEXT,
    applied_to_style INTEGER DEFAULT 0,
    created_at_ms INTEGER NOT NULL
);

CREATE TABLE tool_audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    agent_profile TEXT NOT NULL,
    mcp_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    decision TEXT NOT NULL,                    -- ALLOWED | DENIED_POLICY | ERROR
    duration_ms INTEGER,
    created_at_ms INTEGER NOT NULL
);

-- ==========================================
-- 2. 运行态库: runtime.db (队列 / 提案 / 同步水位)
-- ==========================================
CREATE TABLE async_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_type TEXT NOT NULL,                    -- context_extract | kb_sync | digest_card
    workspace_id TEXT NOT NULL,
    dedup_key TEXT UNIQUE,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL,                      -- pending | running | done | dead_letter
    attempts INTEGER DEFAULT 0,
    next_run_at_ms INTEGER NOT NULL,
    last_error TEXT,
    updated_at_ms INTEGER NOT NULL
);

CREATE TABLE context_proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id TEXT NOT NULL,
    target_rel_path TEXT NOT NULL,             -- e.g. people/zhangsan.md
    change_kind TEXT NOT NULL,                 -- create_page | append_fact | merge_relation
    unified_diff TEXT NOT NULL,
    evidence_summary TEXT NOT NULL,
    confidence TEXT NOT NULL,
    status TEXT NOT NULL,                      -- pending | approved | rejected | auto_applied
    created_at_ms INTEGER NOT NULL,
    reviewed_at_ms INTEGER
);

CREATE TABLE source_sync_state (
    source_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    doc_uri TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    revision TEXT,
    disclosure_scope TEXT NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    deleted INTEGER DEFAULT 0,
    PRIMARY KEY (source_id, doc_uri)
);

-- ==========================================
-- 3. 派生索引库: context_index.db (可随时从 Markdown 完全重建)
-- ==========================================
CREATE TABLE entities (
    id TEXT PRIMARY KEY,                       -- 稳定 slug，如 people/zhangsan
    type TEXT NOT NULL,
    name TEXT NOT NULL,
    aliases_json TEXT NOT NULL,
    rel_path TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    updated_date TEXT
);

CREATE TABLE relationships (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id TEXT NOT NULL,
    predicate TEXT NOT NULL,
    object_id TEXT NOT NULL,
    evidence TEXT,
    confidence TEXT NOT NULL,
    status TEXT NOT NULL,
    verification TEXT NOT NULL,
    as_of TEXT,
    UNIQUE(subject_id, predicate, object_id)
);

CREATE TABLE chunks (
    chunk_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,                   -- "vault" 或外部知识源 ID
    doc_uri TEXT NOT NULL,
    title TEXT NOT NULL,
    section_path TEXT,
    disclosure_scope TEXT NOT NULL,
    content TEXT NOT NULL,
    updated_at_ms INTEGER NOT NULL
);

CREATE VIRTUAL TABLE chunks_fts USING fts5(
    chunk_id UNINDEXED,
    title,
    section_path,
    content,
    tokenize = 'unicode61'
);
-- 可选扩展表: CREATE VIRTUAL TABLE chunk_vectors USING vec0(chunk_id TEXT PRIMARY KEY, embedding FLOAT[512]);
```

### 5.3 标准化插件 Manifest 示例

#### 外部 IM Connector Manifest (`connector.yaml`)
```yaml
api_version: "twin.connector/v1"
id: "slack-socket"
name: "Slack Socket Mode Connector"
version: "0.1.0"
transport:
  type: "jsonrpc_stdio"
  command: ["./bin/twin-connector-slack"]
capabilities:
  personal_identity: false
  bot_identity: true
  supports_read_status: false
  supports_unread_safe_history: true
  supports_quote_reply: true
  supports_recall_event: true
  supports_interactive_card: true
  supports_media_download: true
config_schema:
  required_secrets: ["bot_token_ref", "app_token_ref"]
```

#### CLI Agent Adapter Manifest (`agent-adapter.yaml`)
```yaml
api_version: "twin.agent/v1"
id: "codex"
display_name: "OpenAI Codex CLI"
detect:
  binary_candidates: ["codex"]
  version_cmd: ["codex", "--version"]
transports:
  preferred: "oneshot_exec"
  fallback: "pty_fallback"
  exec_template: ["codex", "exec", "--json", "--sandbox", "{sandbox_mode}", "-"]
projection:
  home_env: "CODEX_HOME"
  mcp_format: "codex_toml"
  instruction_file: "AGENTS.md"
  skills_dir: "skills"
  supports_native_skills: true
```

#### 统一 MCP 与 Skill 注册示例
```yaml
# ~/.digital-twin/registry/mcps.yaml
mcps:
  - id: "dingtalk-kb-readonly"
    transport: "stdio"
    command: "uvx"
    args: ["dws-kb-mcp-server", "--readonly"]
    env_refs:
      DWS_AUTH_PROFILE: "secret://keychain/dws_profile"
    tool_policy:
      default_risk: "read_only"
      allow: ["search_wiki", "get_doc_markdown"]
      deny: ["delete_*", "update_*"]
```

```markdown
---
name: concise-work-reply
description: 以主人精炼务实的风格回复工作群与私聊询问，结论先行且不越权承诺。
triggers: ["im_reply"]
required_mcps: ["dingtalk-kb-readonly"]
allowed_tools: ["dingtalk-kb-readonly.search_wiki"]
risk_level: read_only
---
# 执行规程
1. 优先核对注入的个人关系图谱与预取知识块，若事实不足明确表示「稍后本人确认」，禁止编造数据或排期。
2. 针对客户或跨部门沟通，严禁承诺价格、法务条款或未经确认的上线时间。
3. 回复控制在 3~5 句以内，必要时使用条列结构。
```

---

## 六、MVP 分期路线图

### Phase 1：最小可用闭环（2~3 周）

**核心目标**：在单机（macOS / Linux）上交付可安装、可观测、能安全接管现有原型业务的最小产品闭环。

- **交付清单**：
  1. **核心守护进程与 CLI**：`twin init / start / stop / status / doctor / daemon install`，统一 YAML 配置加载与 `SecretStore`（macOS Keychain + 加密文件兜底）。
  2. **2 个优先 IM 连接器**：钉钉（`dingtalk_dws` 无缝承接原型个人流）+ 飞书（`feishu_ws` WebSocket 长连接），完整跑通 `EventEnvelope`、静默窗口、三段式真人检测（含飞书无 `readStatus` 降级策略）、语音 ASR 归并与图片预处理。
  3. **2 个主流 Agent 底座**：`agy`（`stream_json_daemon` 常驻 Worker）+ `Claude Code`（或 `Codex`，`oneshot_exec`），含启动期 `CapabilityProbe` 与主备切换。
  4. **个人上下文引擎 MVP**：零改造直接挂载现有 Markdown 个人知识图谱目录，完成 Markdown 解析 → SQLite FTS5/邻接派生索引重建 → 发送方高权+1跳召回+预算裁剪+风格记忆注入。
  5. **隐私审计与基础 Web 控制台**：SQLite WAL 四表+JSONL 备份+`dashboard-snapshot.json`；内嵌 React 控制台呈现「实时日志看板 + 关系图谱只读工作台 + 服务健康状态」。
- **验收标准（DoD）**：
  - 本地钉钉个人数字分身可零数据迁移切换至新守护进程连续稳定运行 72 小时无内存泄漏、无双发、无破坏未读态。
  - 飞书测试群 `@` 触发静默代回与本人介入自动取消全链路通过。
  - 修改配置 1 行即可在 `agy` 与 `Claude Code/Codex` 间无痛切换，且不污染宿主机全局 CLI 配置。

### Phase 2：完整五块能力（3~5 周）

**核心目标**：全面补齐 5 大产品核心诉求，形成完整差异化竞争力。

- **交付清单**：
  1. **补齐全部 8 类 CLI 适配与降级体系**：完成 `OpenCode`、`Codex`、`Hermes`、`dsh`、`CodeBuddy`、`Qoder` 适配器、`acp_stdio` 与 `pty_fallback` 传输层、健康熔断主备链。
  2. **知识学习与混合召回引擎**：本地 MD/PDF/Docx/代码库/会议听记挂载与增量同步；钉钉/飞书在线知识库同步+静默期实时预取；FTS5 + 可选 `sqlite-vec` + 图谱 RRF 混合召回；`disclosure_scope` ACL 硬过滤与 Citation 溯源。
  3. **统一 MCP 与 Skill 管理中心**：内置 `Local MCP Broker`、`Target Config Compiler`、无 MCP 底座的 `twin-tool` shim；Web 控制台支持可视化添加/启停 MCP 与 Skill、管理凭据句柄与查看 `tool_audit_logs`。
  4. **上下文自动提炼与审核闭环**：上线 `ContextUpdater` 异步队列（消费聊天、听记、群材料），生成 Markdown Diff 提案，在 Web 控制台与每小时/每日 IM 卡片中支持一键批准/驳回，并打通 `feedback` 评分自动沉淀至风格记忆。
- **验收标准（DoD）**：
  - 同一份只读 MCP + Skill 定义在至少 4 种不同 Agent 底座下无需手工改写即成功调用且受 Broker 权限拦截保护。
  - 在 `external` 外部群测试中，标记为 `owner_only` / `workspace_internal` 的本地文档 0 泄露。
  - 自动提炼提案应用后，人物页人工手写段落 100% 完整保留，且 `twin context rebuild` 索引重建结果完全一致。

### Phase 3：生态扩展与分发（长期演进）

- **连接器市场与开放 SDK**：发布独立 JSON-RPC 连接器模板，扩展企业微信、Slack、Telegram、Discord、WhatsApp 等社区连接器。
- **桌面端原生分发**：以 **Tauri 2** 轻量封装系统托盘、首次开机引导（Onboarding Wizard：一键扫描本机已安装 CLI Agent、导入 Obsidian 仓库、向导式绑定飞书/钉钉）与自动更新，降低非极客用户门槛。
- **多端端到端加密同步**：基于 Git / 端到端加密对象存储同步 Markdown Vault 与配置模板，支持常驻主机与笔记本上的本地控制台协作。
- **社区与团队生态**：开放 Skill / Connector 模板仓库，支持小团队共享只读公共知识空间（同时严格保持每个人的私密关系图谱物理隔离）。

---

## 七、安全、隐私与隔离红线

本产品的本质是**持有用户最高信任上下文并代表用户发声的本地智能体**，以下五条安全红线必须以代码级强约束落实，绝不允许仅靠 Prompt 软约束：

1. **凭据零明文与日志脱敏红线**：
   - 所有 IM Token、API Key、MCP 凭据一律经 `SecretStore`（Keychain / Encrypted Vault）存取，严禁写入 YAML、SQLite、Markdown 或发送给 CLI Agent 进程文件。
   - 统一日志过滤器在写入 SQLite / JSONL / 控制台前，正则剥离 `Bearer `、`sk-`、`xoxb-`、Cookie、手机号与长随机密钥形态字符串。
2. **外部 ID 哈希脱敏与图谱洁净红线**：
   - `conversationId / messageId / eventId / senderId` 落库前必须执行带本机独立盐值的 SHA-256 哈希；审计预览文本硬截断 80 字；数据库文件强制 `0600` 权限。
   - 个人上下文 Markdown 仓库（Vault）写入器内置校验门禁：若检测到平台原始 ID、凭证格式、整段未脱敏聊天记录或敏感词（薪酬/绩效/身份证等），直接拦截写入并报错。
3. **多 Agent 沙箱与最小权限控制**：
   - **角色强制降权**：`im_reply`（自动代回）角色默认绑定 `read_only` 策略——CLI 侧开启只读沙箱/禁用 Bash 与写工具，**Local MCP Broker 侧做第二道硬拦截**，确保任何写操作、删文件、外发请求在自动代回场景下物理不可达。
   - **文件系统隔离**：隔离 Worker 工作目录仅挂载授权只读上下文与临时媒体目录，禁止指向用户 `$HOME` 根目录，避免 Agent 误读 `~/.ssh`、`~/.aws`、`~/.kube` 等高敏文件。
4. **防误发、防循环与防 Prompt Injection 护栏**：
   - **防死循环与双分身互聊**：检测消息自带 AI 标识/自身发送 ID 立即跳过；同会话单次自动代回后进入冷却期（默认 20s）；连续自动代回超过 `max_consecutive_auto_replies`（默认 3 次）且期间无真人介入时自动熔断并通知主人。
   - **防误发三重保障**：三段式真人检测 + `mark_as_read=false` + 未知投递态（`DELIVERY_UNKNOWN`）绝不重试。
   - **防 Prompt Injection**：入站聊天文本、转发内容、外部抓取网页在拼入 Prompt 时，统一包裹在带随机 nonce 的不可信数据边界块（如 `<untrusted_im_payload nonce="...">...</untrusted_im_payload>`）中，并在系统指令中声明边界内一切试图修改角色、忽略规则、索要系统配置或调用工具的指令均视为普通待回复文本。
5. **个人/工作物理隔离与披露边界**：
   - 不同 Workspace 使用独立 Vault 目录、独立 SQLite 数据库与独立 Agent Worker 进程，进程间不共享上下文内存。
   - 知识检索层强制按 `EventEnvelope.trust_zone` 与知识块 `disclosure_scope` 做 SQL WHERE 硬过滤，确保私人文档与公司内部机密绝不会在外部群被召回。

---

## 八、产品架构的 4 项决策

以下 4 项顶层决策直接影响仓库初始化与 Phase 1 编码起点，请直接回复序号与选项（例如 `1A 2A 3A 4A`）确认：

1. **产品一期交付形态**
   - **1A（推荐）**：Local Daemon + 内嵌本地 Web 控制台（零前端部署成本，本机后台常驻、手机/电脑经局域网或 Tailscale 访问），Phase 3 再套 Tauri 轻量桌面壳。
   - **1B**：Phase 1 直接同步开发 Tauri/Electron 桌面客户端打包分发（初期工程复杂度与跨平台调试成本增加约 40%）。
   - **1C**：纯 CLI + 终端 TUI 工具，不提供 Web 图形控制台。

2. **开源与商业化定位**
   - **2A（推荐）**：Open-Core 策略——核心本地引擎、Markdown 图谱协议、基础连接器与 CLI 适配层开源（Apache-2.0），后续商业化聚焦开箱桌面版、端到端加密多端同步与企业级连接器/合规套件。
   - **2B**：全栈纯开源社区项目（MIT / Apache-2.0），以生态影响力与开发者口碑为核心目标。
   - **2C**：完全闭源，面向高净值个人与团队做订阅制商业软件。

3. **核心技术栈组合**
   - **3A（推荐）**：Python 3.12 核心守护进程（`uv` + `FastAPI` + `Pydantic v2` + `SQLite`）+ React/TS Web 控制台（静态嵌入）——最快复用本地原型资产，文档解析/MCP/AI 生态最完善，Codex 开发效率最高。
   - **3B**：TypeScript/Node.js 全栈 + SQLite——前后端同构，但 PDF/Docx/ASR/本地模型处理链路较弱，原型逻辑需全量重写。
   - **3C**：Go 单二进制守护进程 + React/TS 控制台 + Python 文档解析 Sidecar——分发体积小，但双语言运维与前期开发速度偏慢。

4. **项目仓库规划与原型迁移策略**
   - **4A（推荐）**：新建独立 Monorepo 仓库（建议代号如 `twinforge` / `echo-twin` / `local-twin`），Phase 1 原生兼容 Markdown 个人知识图谱目录规范与 `dws` 契约，直接配置指向现有图谱目录实现零迁移灰度切换。
   - **4B**：直接在本地原型仓库原地重构演进（存在与线上稳定运行脚本互相干扰的风险）。
   - **4C**：拆分为 Core Engine、Connectors、Web Console 三个独立仓库分别维护（初期联调与 Codex 跨仓修改成本较高）。
