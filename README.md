# TwinForge

TwinForge 是一套本地优先的个人 IM 代回服务。守护进程负责收消息、等待真人介入、检索本地材料、调用绑定的 Agent 和记录决策。浏览器直接访问同一个进程托管的中文控制台。

**初始配置只启用本地模拟器与确定性的 `mock`。** 默认示例完全虚构。演示不需要模型密钥、IM 登录、云端数据库或前端开发服务器。

## 快速启动

使用 macOS 或 Linux、Python 3.12+ 及带 FTS5 的 SQLite。仓库随附已构建的控制台，直接运行只需 Python。克隆本仓库或下载源码后，在项目根目录执行以下命令。

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/twinforge serve
```

打开 [本地控制台](http://127.0.0.1:8787)。要在仓库内隔离运行数据，先在同一终端执行 `export TWINFORGE_HOME="$PWD/.twinforge"`。默认数据根目录为 `~/.twinforge`。按 Ctrl+C 停止服务。

| 命令 | 用途 |
| --- | --- |
| `twinforge serve --host 127.0.0.1 --port 18787` | 在其他本地端口运行，同一数据目录只允许一个守护进程 |
| `twinforge status` | 读取运行中服务的健康信息，停机时显示离线数据库摘要 |
| `twinforge probe` | 探测 8 类本地 Agent 的 ACP / CLI 能力，列出内置 Mock 与千问办公 MA。探测 MA 时仅检查凭据是否已配置 |
| `twinforge index` | 从 Markdown 重建图谱，并增量同步已挂载的本地源 |

表中命令假设已 `source .venv/bin/activate`。后三个命令支持 `--workspace <id>`。

### 试一次代回

1. 在「运行总览」点击「发送测试消息」。默认等待 5 秒，观察「实时事件」「决策记录」「外发记录」。点开已代回的记录可提交反馈。
2. 在「IM 连接器」切到「群聊 @」，将静默窗口设为 2～10 秒。连续点两条预设问题，观察合并条数和倒计时重置。等到期后只生成一条带 `[AI分身代回]` 的回复。
3. 再发一条，在到期前点击「真人手回」或「本人已读」，对应批次立即取消。「撤回」只移除目标消息。单聊和群聊各有独立历史，进程内最多保留 300 项模拟记录。
4. 在「个人图谱」搜索“小林”，查看协作关系的证据。打开“星桥计划”，点「查看原文与上下文」和「试算上下文组装」查看各层内容与 Token 估算。可在「知识源」挂载 `examples/sample-graph` 的绝对路径，切到外部会话验证披露范围。在「MCP 与技能」新增声明、启停并切换投影目标。

## 运行结构

```text
backend/twinforge/
  cli.py  config.py  runtime.py     启动、配置及工作区生命周期
  connectors/  silence.py          平台协议、过滤、批次、三段复检与投递
  agents/                          探针、ACP / CLI 进程、MA 客户端和托管器
  context/  knowledge/             Markdown 图谱和本地文档检索
  registry/                        MCP、Skill 注册及配置投影
  storage/  api/                   SQLite WAL、审计、REST 与 WebSocket
  web_static/                      内嵌的生产前端
backend/tests/                     离线单元、集成及闭环测试
frontend/                          React 19 + TypeScript + Vite
examples/sample-graph/              脱敏图谱和风格规则
docs/PRODUCT_SPEC.md                完整产品设计与后续阶段
```

入站先以连接器内的事件 ID 和「连接器、会话、事件类型、消息 ID」复合键去重。通过过滤后，入队、静默到期、发送前分别复检。窗口内的新消息复用批次并重置截止时间，默认生产窗口 30 秒，最长累计等待 120 秒。生成期间新消息会取消旧任务并重新合并。真人发言、已读与撤回信号随时可以中断未发送任务。

静默期在后台预取图谱和知识。请求把不可信消息与材料封装到带随机标记的边界中，接受结构化回复、跳过或转真人。实际外发先在数据库占用唯一幂等键。超时或回执不明确记 `DELIVERY_UNKNOWN`，禁止重发，需人工核对。真实平台默认冷却 20 秒，连续 3 次自动代回后等待真人介入。模拟器允许连续演示。重启不重放未完成批次。

### 配置与隔离

```text
$TWINFORGE_HOME/
  config.yaml                       绑定地址、端口、默认工作区、hash_salt_ref
  salt                              首次生成的随机盐，权限 0600
  registry/entries.yaml             全局声明，首次添加时创建
  workspaces/<id>/
    workspace.yaml                  vault_path、agents、orchestration、平台设置
    runtime.db                      Agent 链接、双模型配置、模型目录快照、运行态和连接器归属
    audit.db                        events、decisions、outbound、feedback
    audit-YYYYMMDD-HH.jsonl         分时审计备份
    dashboard-snapshot.json          计数快照
    context_index.db  knowledge.db   图谱和文档索引
    runtime/  registry/              隔离的 CLI 工作目录和工作区声明
```

- 左上角工作区菜单可新建与切换。每个工作区独立保存索引、策略、会话和审计。REST 与 WebSocket 均支持 `?workspace=<id>`，省略则使用全局默认工作区。手工修改 YAML 后重启服务。
- 平台凭据字段使用 `${ENV_VAR}` 引用，Agent 托管表单只填写环境变量名，按需在内存解析。启动前通过进程管理器或本机环境注入。不要把令牌粘到命令、模型名、参数、Skill 正文、挂载材料或聊天中。
- SQLite 启用 WAL 和外键，文件权限 `0600`。外部事件、会话、消息及发送者 ID 只以加盐 SHA-256 摘要进入审计，正文只记录长度。可在全局配置设置 `hash_salt_ref: '${TWINFORGE_HASH_SALT}'`。自行计算名单时使用 `SHA256(盐 + "|" + 原始 ID)` 的 UTF-8 十六进制摘要。保留原盐，轮换会影响名单和历史去重。
- 控制台只监听本机回环地址并检查 Host 与浏览器同源。它具有本机文件挂载权限，仅供受信任用户操作。没有面向公网的用户认证。不要把整个服务暴露到公网。需要平台回调时只转发对应 Webhook 路径并保留原始请求体和签名头。
- 审计不包含消息正文，**图谱和知识索引会保存本地材料正文**。请妥善保护数据目录，备份时停服或使用 SQLite 的一致性备份。本地 CLI 或 ACP 工具可能向模型提供方发送提示内容。使用 MA 时，绑定通道的消息和选取的上下文将发送到配置的远端服务。

### 挂载 Markdown 个人知识图谱

在「个人图谱」点击「选择目录」，也可填写绝对路径或 `~/Vaults/personal-graph`。选择新子目录可同时创建标准目录，点击「切换目录」后立即更新工作区配置和索引。内置示例只读。请使用独立的图谱目录，避开系统目录、用户主目录、凭据目录、TwinForge 数据目录及符号链接。

`auto_curate_on_agent_start` 默认开启。托管 Agent 新进入运行状态后，后台使用 `graph_model` 梳理当前目录。新建工作区时初次注册的演示 Mock 不写入已有目录，后续启动 Mock 会生成虚构演示页。可先在副本中试用，或关闭自动开关后按需点击「立即重新梳理」。使用外部 Agent 时，最多 12000 字符的脱敏图谱摘要、交互统计与本人可见的知识片段会交给该 Agent 处理。

梳理会新建或合并实体页，只在自动标记区块更新正文，保留用户手写内容和已有关系，推断关系最高为中置信度。结果写入 `graph/auto-insights.md` 和 `graph/curation-summary.json` 后自动重建索引。「重建索引」本身始终仅读取 Markdown。

- 读取 `people/`、`orgs/`、`projects/`、`topics/`、`knowledge/`、`sources/` 及 `profile/{boundaries,style,habits,ledger}.md`。
- Frontmatter 支持 `id/type/name/aliases/updated/status`。`graph.relationships[]` 使用 `predicate/object/evidence/confidence/status/as_of/verification`。引用可按相对路径、稳定 ID、名称或唯一别名解析。参见[人物样例](examples/sample-graph/people/owner.md)。重建结果的 `warnings` 列出歧义、无效或缺字段的文件。
- 11 个默认谓词为认识、同事、上级、下级、客户、合作、同一部门、同一项目、参与、源自、涉及。工作区 `predicates` 可追加词表。
- 使用 SQLite FTS5 与中文单双字索引，发送人精确匹配优先，再检索正文和一跳邻居。热规则、图谱、资料分别受预算约束。`tokens` 使用 UTF-8 字节数作保守估计，按完整字符截断，预算只针对装配的上下文文本。
- 本地知识源支持 UTF-8 文本、Markdown、Python、TS/JS、JSON、YAML 等。跳过隐藏文件、符号链接、常见产物、目录内 `.gitignore` 规则命中的文件、二进制和大于 8 MiB 的单文件。挂载后立即索引，后续点击增量索引或执行 `twinforge index`。按 SHA-256 跳过未变文件，清理已删除文档，保留原路径、章节、分块序号及字符偏移。
- 检索在 SQL 内限定披露范围。`owner_only` 仅主人可查，`workspace_internal` 对内部单聊与内部群可见，`external_safe` 才能用于外部代回。本地知识源默认仅主人可见。图谱页默认内部可见，草稿仅主人可查，可在 Frontmatter 中指定 `disclosure_scope`。真实 IM 默认按外部处理，只对完全可信的内部连接器设置 `internal: true`。

### 在知识源页面配置询时检索与企业上下文

新工作区没有实时空间，企业上下文默认停用。两项配置分别保存在工作区的 `live_knowledge_spaces` 和 `enterprise_context` 字段。只在部署环境填写空间、账号和服务信息，凭据由本机工具管理。

1. 在「钉钉知识库」添加已授权的空间 ID 或 HTTPS 地址。**新空间默认允许对外引用**，内部资料请在保存前收紧披露级别。账号依次采用试搜请求、空间、工作区配置的 Profile，均留空时使用 dws 当前账号。
2. 用「询时试搜」核对改写词、命中文档和链接。勾选「验证业务触发判定」可复现代回的触发条件。静默期并行检索本地和实时资料，最多合并 10 条、读取 4 篇文字文档。实时摘要只供本次请求使用，TwinForge 不将它写入本地索引或审计。
3. 在「Enterprise Context」配置主服务和白黑名单。代回优先依据本地图谱处理人物关系，优先用实时文档回答业务问题。仅在需要补充企业知识时使用 EC。敏感人事问题不触发实时检索或 EC 授权，分身婉拒代答。
4. ACP 逐次检查只读工具与调用上限。agy CLI 通过工作区私有的 `--settings` 文件隔离服务，单轮次数由提示词约束。请只允许已确认只提供只读工具的服务。图谱梳理、知识召回及敏感轮次均关闭 EC。修改策略后，常驻 agy CLI 会自动轮换。
5. 「刷新状态」只检查本机配置和 OAuth 元数据。过期或缺失时，在本机终端完成授权后刷新。状态页不会代为登录、刷新或复制凭据。

### 使用个人图谱工作台

「个人图谱」读取当前工作区的索引。编辑 Vault 后点击「重建索引」。按 `/` 搜索名称、别名或正文，选中结果可直接查看详情。两张关系图均支持拖拽、滚轮缩放和全屏浏览，按 Esc 收起抽屉或退出弹窗。

| 区域 | 如何准备 Markdown |
| --- | --- |
| 我的工作习惯 | 在 `profile/style.md` 写表达风格，在 [habits.md](examples/sample-graph/profile/habits.md) 写工作节奏、决策偏好，在 `profile/ledger.md` 写关注焦点。可用同名小标题或“工作节奏：…”这样的单行标注。 |
| 协作 | 用 `people/owner.md` 表示本人。本人指向他人的“上级”“下级”“客户”关系决定角色，反向关系会对调上下级。其余人物归入协同方。在人物正文用“职位：…”和“要点”补充介绍。 |
| 我的工作台账 | 在本人、项目、组织或任务页记录事项。未勾选的 `- [ ]` 进入待办，已勾选的 `- [x]` 进入已完成。风险和未标记完成的普通里程碑进入关注。用 `日期 标题｜摘要` 补充细节，省略日期时沿用页面的 `updated`。 |
| 项目与客户 | 参考[项目页](examples/sample-graph/projects/bridge.md)和[客户组织页](examples/sample-graph/orgs/spruce.md)，按里程碑、决策、风险、事项分节。参与人取自直接相连的人物，两个节点共享至少两位参与人时显示虚线。 |

点击人物或在项目全景中选择「查看原文与上下文」，可核对索引中的 Markdown 正文和关系证据。「试算上下文组装」默认使用当前实体，可另设问题、发送人和预算。试算只做检索与裁剪，不调用模型或发送消息。

## 对接平台与 Agent 底座

平台开关默认关闭。先用专用测试账号验证，确认允许自动发送后再启用。

1. 在「IM 连接器」检测或安装本机 CLI。钉钉安装按钮执行官方安装脚本。飞书安装使用 npm，全局目录无权限时回退到 `~/.local`。
2. 在运行守护进程的本机账号下完成授权。钉钉执行 `dws auth login`，飞书按卡片提示执行 `lark-cli config init --new` 和 `lark-cli auth login --recommend`。返回控制台刷新登录态。钉钉有多个活跃 Profile 且无当前账号时，须手动选择。
3. 点击「一键连接并监听消息」切换到 CLI 模式，再核对「平台连接」中的 Agent 归属。连接与断开均保留原归属。服务重启时恢复已启用的监听，主动断开会关闭该平台开关。CLI 凭据由本机工具管理。

需要使用 Webhook 或飞书 SDK 长连接时，在工作区配置中修改对应段并重启。

```yaml
dingtalk:
  enabled: false
  mode: webhook
  signing_secret_ref: "${DING_APP_SECRET}"
  access_token_ref: "${DING_ACCESS_TOKEN}"
  bot_id_ref: "${DING_ROBOT_CODE}"
  owner_id_ref: "${DING_OWNER_ID}"
feishu:
  enabled: false
  mode: webhook
  verification_token_ref: "${FEISHU_VERIFICATION_TOKEN}"
  signing_secret_ref: "${FEISHU_ENCRYPT_KEY}"
  access_token_ref: "${FEISHU_ACCESS_TOKEN}"
  bot_id_ref: "${FEISHU_BOT_ID}"
  owner_id_ref: "${FEISHU_OWNER_ID}"
orchestration:
  silence_window_sec: 30
  max_batch_wait_sec: 120
  work_hours:
    timezone: Asia/Shanghai
    windows:
      - {days: [mon, tue, wed, thu, fri], start: "09:00", end: "20:30"}
  allowed_sender_hashes: []
  blocked_sender_hashes: []
  allowed_conversation_hashes: []
  blocked_conversation_hashes: []
```

- **钉钉个人模式**。`mode: dws` 使用本机已登录的 `dws` 和主人开放 ID，可指定 `dws_profile`。通过 `event consume` 订阅单聊、群 @ 和群消息，优先取 `event_time`，无时区的历史时间按北京时间解析。引用回复用 `chat +messages-reply --as user --message-id … --content … --idempotency-key … --wait-delivery --yes -f json`，仅有消息 ID 时仍记为投递未知。
  - 引擎要求 `mark_as_read=False`，通过只读 `+chat-messages` 复检主人发言与可用的 `readStatus`。明确的已读信号立即生效。
  - 最新消息到达 2 秒后的复检还会查询 `+unread-chats --count 100`。会话未读数明确为零，或完整列表中没有该会话时，停止代回。会话在列表中但缺少计数时仍视为未读。查询失败、结果异常或满 100 条时，不凭会话缺失推断已读。
- **钉钉机器人模式**。`mode: webhook` 在 `POST /api/webhooks/dingtalk` 校验机器人回调时间戳与签名，经 OpenAPI 发送文本。该模式无法主动查询本人已读状态，可见的真人介入信息取决于平台推送范围。
- **飞书 CLI**。`mode: cli` 使用 `lark-cli event consume im.message.receive_v1` 监听事件，支持只读历史、引用回复和图片下载。以连接器当前身份下载图片，找不到资源标识时尝试按消息取回。
- **飞书 Webhook 与 SDK**。`POST /api/webhooks/feishu` 支持 v2、URL 验证、Verification Token 和[签名验证](https://open.feishu.cn/document/event-subscription-guide/callback-subscription/receive-and-handle-callbacks)。配置 Encrypt Key 时填写 `signing_secret_ref`，否则保留默认 `null`。使用应用机器人 Open ID 匹配群 @。配置主人 Open ID 及读取权限后，通过历史发言和撤回事件复检，普通会话不假设有本人已读能力。发送走消息回复接口。可提供访问令牌，也可设置 `FEISHU_APP_ID` 和 `FEISHU_APP_SECRET` 自动获取应用令牌。可选[官方 SDK 长连接](https://open.feishu.cn/document/server-side-sdk/python--sdk/handle-events)使用 `.venv/bin/pip install -e ".[feishu]"`，设置上述两个环境变量和 `mode: ws`。
- **图片消息**。在本地模拟器可选择或粘贴图片，支持纯图和图文。钉钉 dws、飞书 CLI、Webhook 和 SDK 能识别图片和富文本。通过静默复检后才从消息平台下载，忽略正文中的外部图片链接。钉钉机器人 Webhook 无下载能力。未读到图片时请对方用文字补充或重发。
  - 默认每条消息、每个静默批次各最多 4 张，单张 5 MiB、整批 12 MiB，单张最多 2500 万像素。可在工作区的 `media` 段调整限制。引用图默认开启，合并转发图默认关闭。设 `image_enabled: false` 可关闭图片下载。
  - 支持图片的 ACP 底座会收到图片内容。agy 和 Codex CLI 通过本轮工作目录的临时副本读图。Mock 仅演示数量和类型。图片可能随底座请求发送给模型提供方，请只使用获准处理的图片。临时文件用后即删，审计只保存图片元信息。
  - PNG、JPEG、GIF、WebP 的校验使用标准库。已安装 Pillow 时可处理 BMP 和缩放大图。HEIC 在 macOS 上尝试用系统自带的 sips 转为 JPEG。可给 `media.image_to_text` 配置受信任的本地摘要程序绝对路径，在底座无法原生看图时补充文字摘要。
- **语音**。给 `media.voice_to_text` 配置受信任本机转写程序的绝对路径。转写、摘要程序接收一个已暂存的文件路径，向标准输出写 UTF-8 文字，默认超时 20 秒。语音未配置转写时保守跳过。
- **本地 Agent**。在「Agent 底座」选择 ACP 或 CLI。常规能力探针使用隔离的 `HOME`，依据版本、帮助输出与 ACP `initialize` 握手识别能力。CLI 的常驻模式需要支持双向 `stream-json`。托管进程默认在工作区的独立目录运行，复用运行 TwinForge 的系统账号的登录配置。额外环境变量按 Agent 配置的白名单透传。仅配置受信任的可执行文件与工作目录。
- **模板与扩展**。`opencode/hermes/dsh/codebuddy/qoder` 使用[声明式模板](backend/twinforge/agents/templates.yaml)，需针对本机版本验证参数与权限。注册表支持全局和工作区声明，同名工作区声明优先。`env_refs` 格式如 `{"API_KEY":"${MY_API_KEY}"}`。控制台生成配置与技能文件预览，保留凭据引用，不执行 MCP 服务、不修改宿主 CLI 全局配置。钉钉文档支持按需检索，其余在线适配器为预留接口。

### 托管与连接器归属

每个工作区同时最多运行一个 Agent。新工作区首次启动会自动链接并启动 Mock，模拟器归属 Mock。升级旧工作区时，原主底座和已启用平台的归属会迁入 `runtime.db`。外部 Agent 在服务重启后需手动启动。首次迁移后，旧版 `PUT /api/agents` 仍可保存配置和同步模型参数，IM 入站只调用当前绑定的 Agent。

1. 在「Agent 底座」测试握手并链接，点击「启动」。如果已有运行中的 Agent，确认切换会先停止旧实例。新实例启动失败时，当前工作区暂停代回，可手动启动旧实例。
2. 在「管理连接器」或「IM 连接器」分配归属。每个连接器只能绑定一个 Agent，同一 Agent 可以管理多个连接器。启动或切换 Agent 不会自动换绑。平台就绪状态与归属分别显示。
3. 入站、静默到期和发送前检查路由。未绑定或归属 Agent 未启动时，查看「运行总览 → 决策记录」中的 `UNBOUND_CONNECTOR` 或 `BOUND_AGENT_NOT_RUNNING`。编辑、解除链接前请先停止 Agent。

握手成功后，模型调用仍可能因认证、权限或额度问题失败。决策记录显示 `AGENT_FAILED` 时，可在「Agent 底座」卡片或 `GET /api/agents` 对应项的 `link_config.last_error` 查看脱敏原因。下一次生成成功后，运行期错误会清除。

### 选择与切换双模型

测试连接和保存链接都会拉取模型列表。可在链接弹窗内选择，也可从已链接卡片的「配置模型」或运行横幅的「配置双模型」进入。运行中保存后，下次请求立即生效。变更常驻 CLI 的回复模型会自动轮换进程。

| 槽位 | 用途 | 选型建议 |
| --- | --- | --- |
| `reply_model` | 消息回复与知识召回模型 | 建议选择该 Agent 旗舰模型 |
| `graph_model` | 个人图谱梳理模型 | 建议选择最快速和便宜的模型 |

两项都可手动输入模型 ID，千问办公 MA 使用会话模式值。留空表示使用底座默认值。图谱槽位独立，留空时不会继承回复模型。升级至 `runtime.db` v3 时，旧 `model` 回填至 `reply_model` 并继续镜像，图谱槽位留空。

控制台展示实际来源与获取时间。ACP 优先读取协议返回的模型信息，缺失时尝试对应 CLI。agy 和 OpenCode 执行 `models`，Codex 优先只读 `${CODEX_HOME:-~/.codex}/models_cache.json`，其他 CLI 依据帮助中声明的查询命令探测。MA 读取 `/session-modes` 并结合远端 Agent 的 `model.mode`。只有 Mock 提供内置演示选项。列表为空时，界面会说明原因并提供手动输入。点击「重新获取模型列表」可跳过 5 分钟的内存缓存。目录只表示上游返回的选项，实际权限以调用结果为准。

查询本地模型时，TwinForge 保留当前系统账号的 `HOME`、XDG 目录及 `CODEX_HOME` 等配置，让 Agent 能读取已有登录状态和提供商配置。出现认证提示时，请用运行 TwinForge 的系统账号登录对应 CLI，再重新获取列表。

模型查询默认超时为 CLI 20 秒、ACP 12 秒。在 TwinForge 进程环境中设置 `TWINFORGE_MODEL_DISCOVERY_TIMEOUT` 可统一调整，也可用 `TWINFORGE_CLI_MODEL_DISCOVERY_TIMEOUT` 和 `TWINFORGE_ACP_MODEL_DISCOVERY_TIMEOUT` 分别设置。分项设置优先，单位为秒，非法值回退到相应的默认值。

知识召回将指定披露域内检索到的片段交给运行中的 Agent。只读梳理接口 `/api/context/curate` 与 `/api/graph/curate` 使用脱敏材料及关联图谱上下文，返回实体、关系与洞察建议。两个接口在没有运行中 Agent 时均返回 409 `NO_RUNNING_AGENT`。

### 千问办公 MA

在服务端通过受保护环境注入 Workspace Token 或具备相应权限的用户凭据。控制台的「千问办公 MA」固定显示在 10 个底座中，只显示凭据配置状态。选择「配置链接」，填写以下参数。

| 字段 | 含义 |
| --- | --- |
| `base_url` | 默认 `https://managed-agent.qwenwork.cn/v1/managed-agent`，仅使用可信服务地址。HTTP 仅供本机回环测试 |
| `workspace_id` | 千问办公工作空间 UUID，独立于本地工作区名称 |
| `remote_agent_id` | 远端 Agent UUID。测试连接时可留空，先从列表中选择 |
| `token_env_var` | 只填变量名，默认 `MA_WORKSPACE_TOKEN`。严禁粘贴 Token |

连接校验使用只读的准入、空间 Agent 列表和目标详情接口。用户级准入查询返回 403 或 404 时，仍会验证空间与目标权限。链接成功后，按上面的步骤启动并绑定。建议先用模拟器和虚构内容验证远端 Agent 能按要求返回结构化 JSON。

MA 采用逻辑托管，首轮创建会话，后续任务在同一对话内复用，默认 25 轮后轮换。默认轮询事件。需要接收实时撤回通知时，在服务端设置 `TWINFORGE_MA_SSE=1` 启用 SSE。撤回帧不会在轮询或断线后重放。遇到人工确认时，服务记录脱敏提示、拒绝代答并取消轮次。审计中的 `MA_ACTION_REQUIRED` 和 `MA_CONTENT_BLOCKED` 均表示未外发。停止或切换会定向取消在途轮次，远端发生网络故障时需核对取消结果。

## 接口与测试

```bash
base=http://127.0.0.1:8787
curl -fsS "$base/api/health"
curl -fsS "$base/api/agents"
curl -fsS "$base/api/context/workbench"
curl -fsSG "$base/api/context/search" --data-urlencode "q=星桥"
curl -fsS "$base/api/simulator/inbound" -H 'Content-Type: application/json' \
  -d '{"text":"周三谁参加评审？","silence_sec":2}'
sleep 3
curl -fsS "$base/api/simulator/history"
curl -fsS "$base/api/audit"
```

完整接口见 [Agent 托管规范](docs/AGENT_HOSTING_SPEC.md) 和 `/openapi.json`。以下路径均支持 `?workspace=<id>`。

| 接口 | 用途 |
| --- | --- |
| `GET /api/agents`、`GET /api/agents/{id}`、`POST /api/agents/probe` | 查询全部或单个底座、重新探测。最近调用见 `GET /api/health` 中的 `active_agent.last_models_used` |
| `GET /api/agents/{id}/models?refresh=true` | 强制重新获取模型、来源、状态与推荐值。省略参数时可使用有效内存缓存 |
| `PATCH /api/agents/{id}/models` | 设置 `reply_model` 或 `graph_model`，可同时修改。传空串重置，省略的槽位保持不变 |
| `GET/POST /api/knowledge/live-spaces`、`PUT/PATCH/DELETE /api/knowledge/live-spaces/{space_id}` | 查询、新增、替换、局部更新或删除空间配置 |
| `POST /api/knowledge/live-spaces/search` | 提交 `query` 试搜，可指定 `space_ids`、`dws_profile`、`zone`、`bypass_trigger` 与 `read_body`。敏感人事拦截始终生效 |
| `GET/PUT /api/knowledge/enterprise-context`、`GET /api/knowledge/enterprise-context/status` | 获取和替换 EC 策略或读取本机授权状态 |
| `POST /api/knowledge/recall` | 传 `{"query":"试点","zone":"owner_self","limit":5}`，返回回答、引用、片段与模型诊断 |
| `GET /api/connectors/cli/status` | 查询两种 CLI 的状态，`refresh=true` 重新探测 |
| `POST /api/connectors/{platform}/cli/{action}` | 平台使用 `dingtalk` 或 `feishu`，操作使用 `install`、`connect`、`disconnect`。连接时可传 `profile` 或 `identity` |
| `GET/PUT /api/graph/config`、`GET /api/graph/browse` | 查询或切换本机目录及自动梳理开关，浏览接口支持 `path` 和 `show_hidden` |
| `POST /api/graph/curate/auto` | 触发写入并重建，默认等待结果。传 `{"wait":false}` 后立即返回 202 |
| `POST /api/context/curate`、`POST /api/graph/curate` | 传 `{"source_text":"项目已进入试点","focus":"entities_and_relations"}`，返回摘要、提案与模型诊断 |
| `POST /api/agents/{id}/verify`、`POST/PUT/DELETE /api/agents/{id}/link` | 预检、链接、编辑和解除链接。解除已有绑定需确认 `?force=true` |
| `POST /api/agents/{id}/start`、`POST /api/agents/{id}/stop` | 启停。冲突返回 409 `TWIN_AGENT_ALREADY_RUNNING`，确认后发送 `{"switch":true}` |
| `GET/PUT/DELETE /api/connectors/{cid}/binding` | 查询、分配或解除归属。冲突返回 409 `CONNECTOR_ALREADY_BOUND`，确认换绑时在 `agent_id` 外加 `"reassign":true` |
| `GET/POST /api/agents/{id}/connectors`、`DELETE /api/agents/{id}/connectors/{cid}` | 查询受管连接器、按 `connector_ids` 原子批量绑定或逐项解绑 |

`/ws/events` 按工作区推送审计变更及 `agent_state`、`agent_models_updated`、`connector_binding`、`agent_action_required`、`cli_connector_status`、`graph_config_updated`、`graph_curation_updated`、`live_spaces_updated`、`enterprise_context_updated`。`POST /api/simulator/reply`、`/read`、`/recall` 与入站接口使用相同的会话标识。API 调用 `GET /api/registry/projection?target=codex` 可查看投影。

```bash
.venv/bin/pytest -q
.venv/bin/ruff check .
.venv/bin/ruff format --check .
cd frontend
npm install
npm test
npm run build
```

重新构建前端需要 Node.js 22.12+ 和 npm。Vite 只向 `../backend/twinforge/web_static` 输出。测试使用临时工作区、虚构事件、模拟 HTTP 请求和临时 CLI 进程，不会向实际 IM 发送消息。真实平台账号兼容测试和 72 小时稳定性验收需在目标部署环境另行执行。

## 开源

采用 Open-Core 模式。此仓库的本地引擎、图谱协议、基础连接器、底座适配层与控制台按 [Apache-2.0](LICENSE) 开源。外部 CLI、模型和平台服务遵循各自的许可与使用条款。完整设计与后续计划见[产品规格](docs/PRODUCT_SPEC.md)。

