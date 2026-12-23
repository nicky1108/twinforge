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
| `twinforge probe` | 探测 8 类本地 Agent 的 App Server / ACP / CLI 能力，列出内置 Mock 与千问办公 MA。探测 MA 时仅检查凭据是否已配置 |
| `twinforge index` | 从 Markdown 重建图谱，并增量同步已挂载的本地源 |

表中命令假设已 `source .venv/bin/activate`。后三个命令支持 `--workspace <id>`。

### 试一次代回

1. 在「运行总览」点击「发送测试消息」。默认等待 5 秒，观察「实时事件」「决策记录」「外发记录」。点开已代回的记录可提交反馈。
2. 从侧栏「消息模拟器」或总览的「打开模拟器」进入独立模拟器页，切到「群聊 @」。可在右上角「规则配置」弹窗设定 1～600 秒的静默时长并保存。连续点两条预设问题，观察合并条数和倒计时重置。等到期后只生成一条带 `[AI分身代回]` 的回复。
3. 使用默认规则再发一条，在到期前点击「模拟本人回复」或「模拟本人已读」，对应批次立即取消。空闲时也可用这两个按钮触发接管。在暂停倒计时期间发消息可看到跳过原因，点「解除暂停」后再试。「撤回」只移除目标消息。单聊和群聊各有独立历史，进程内最多保留 500 项模拟记录。聊天区首批显示 40 条，向上滚动可加载更早的消息。
4. 在「个人图谱」搜索“小林”，查看协作关系的证据。打开“星桥计划”，点「查看原文与上下文」和「试算上下文组装」查看各层内容与 Token 估算。可在「知识源」挂载 `examples/sample-graph` 的绝对路径，切到外部会话验证披露范围。
5. 打开「Agent 底座」，在目标 Agent 的卡片上点击「MCP 与技能」。可以先查看配置投影，再决定是否同步到本机。旧书签 `#registry` 会跳转至底座页，`#agents?agent=codex&tab=skills` 可直接打开 Codex 的技能列表。

### 验证语境决策

在模拟器选择「熟人同事」，点「本人同步 → 简短确认」。此场景会先加入一条 3 分钟前的本人消息，不触发接管。默认 Mock 会在静默期结束后显示「无需回复」。点「查看追踪」可核对本人消息的相对时间、图谱命中和决策原因。接着试「本人同步 → 含新提问」，确认下一条问题可以正常代回。

同一对象的单聊和群聊分别保留历史。可自行编辑并加入多条本人前文。复测独立场景前可先「清空会话」，以免较新的消息影响判断。清空会取消当前待发批次，保留既有审计和接管暂停。身份预设使用随附虚构图谱，更换图谱后会按实际联系人匹配结果选择语气。

### 分别设置各通道的回复规则

打开「IM 连接器」，点击对应 IM 渠道卡片打开配置弹窗（本地模拟器在独立「消息模拟器」页右上角点「规则配置」），调整后点「保存规则」。同一通道的不同会话分别计时。

| 新工作区默认值 | 静默时长 | 接管判断 | 接管后暂停 |
| --- | --- | --- | --- |
| 钉钉 | 30 秒 | 本人已读 | 30 分钟 |
| 飞书 | 30 秒 | 本人回复 | 30 分钟 |
| 本地模拟器 | 5 秒 | 本人已读 | 5 分钟 |

- 「本人回复」只根据本人发言接管，忽略已读。「本人已读」也会在本人回复时接管。模拟器支持两种信号。钉钉 dws 无实时已读回执，可用未读列表辅助复检。钉钉 Webhook 和飞书各模式没有实时已读回执，缺少明确已读信号时按本人回复判断。配置卡和运行总览会提示降级。
- 接管会取消当前待发批次。暂停可设为 1 秒至 24 小时，再次接管会重新计时。关闭暂停会解除该连接器的全部暂停，此后接管只取消当前批次。暂停期间收到的消息跳过代回，恢复后从下一条消息开始判断。
- 每个连接器可独立显示、隐藏或自定义 AI 分身标签，修改文案时可查看预览。默认显示 `[AI分身代回]`，最多 32 个字符。建议使用带括号的独特文案，避免把以常用短语开头的真人消息识别为代回。每个连接器保留最近 10 个曾用标签。隐藏后优先按平台消息 ID 识别分身回复。

老工作区首次加载时，仅缺少 `reply_policy` 的通道从旧全局配置继承标签、历史标签和静默时长，模拟器的时长取自 `simulator_window_sec`。保存后各段独立生效。

缺少回执 ID 时，仅匹配同一连接器、同一会话中本人或机器人发出的同文消息。为兼容钉钉 `dws` 的整秒时间戳和平台时钟偏差，平台消息时间可比本机发送时间早最多 5 秒、晚最多 30 秒。历史复检按时间正序处理，优先认领窗口内最早发送的未绑定指纹。晚到的回执不会覆盖已绑定的消息 ID。若分身回推缺失且本人恰好在窗口内手回相同内容，仍可能误判。指纹和 ID 均加盐哈希，24 小时后失效。

## 界面预览

以下截图来自 TwinForge v1.9.0 的本地控制台，全部使用随仓 `examples/sample-graph` 与本地模拟器生成的虚构数据。

![运行总览](docs/screenshots/overview-dashboard.png)

**运行总览**：右侧列出同时托管的 Mock、Codex 与 agy，以及每个连接器的归属 Agent 和独立规则。消息流同时呈现正常「已代回」和语境已闭环的「已跳过」，「累计代回」旁单独统计无需回复次数。

![语境决策追踪](docs/screenshots/context-trace.png)

**语境决策追踪**：点开任一记录可查看脱敏的会话上下文时间线（区分本人、对方与分身，并标注相对时间）。「图谱双轨检索」分别给出内容信号与风格信号，下方写明本次判定为 `no_reply` 的原因，例如 `CONTEXT_CLOSED_ACK` 语境已闭环确认。

![IM 连接器卡片网格](docs/screenshots/connectors-rules.png)

**IM 连接器卡片网格**：以对齐卡片展示钉钉、飞书等真实 IM 渠道的品牌图标、连接/认证状态、1:1 归属 Agent 与核心回复规则摘要，末行「消息过滤」显示该渠道已开启的过滤类别，点开任一卡片即可进入完整配置。

![IM 渠道配置弹窗](docs/screenshots/connector-config-modal.png)

**IM 渠道配置弹窗**：点击卡片后在弹窗中分区管理官方 CLI 安装与认证、1:1 归属 Agent 绑定与改绑，以及独立的静默时长、接管暂停、本人回复/本人已读判断与 AI 分身标签。「消息过滤规则」按渠道独立配置，默认开启「机器人和数字员工」「系统、工作通知和功能消息」「助手类账号」三项，可编辑助手关键词，展开「自定义规则与白名单」可添加忽略发送者关键词、忽略消息类型、忽略内容关键词和白名单例外，也可一键恢复默认过滤。底部吸底条一键保存或恢复默认。

![独立消息模拟器](docs/screenshots/simulator.png)

**独立消息模拟器**：侧栏独立一级入口（`#simulator`），顶部一栏汇总当前归属 Agent 与核心规则，右上角可点开独立「规则配置」；主操作区聚焦多轮会话语境测试，可铺垫本人前文、一键验证「简短确认（无需回复）」与「含新提问（正常代回）」，并随时点开追踪记录。

![消息模拟器过滤拦截](docs/screenshots/simulator-filtered.png)

**消息过滤验证**：模拟器提供「普通联系人」「数字员工」「系统/工作通知」「功能/卡片消息」「助手账号」场景预设，也可手动选择发送者类型和消息类型。被过滤的消息在气泡下标注「已过滤拦截」及命中规则，追踪记录显示命中的规则和类型；普通联系人消息仍按静默窗口正常代回。被过滤的消息不会进入会话上下文或台账。

![Agent 底座与多 Agent 并发](docs/screenshots/agents-multi.png)

**Agent 底座**的运行横幅与卡片显示本机 MCP 同步数和已装技能数。每个连接器只绑定一个 Agent。以下截图采用虚构工作区和示例数据。

![MCP 服务列表](docs/screenshots/agent-mcp.png)

**MCP 服务**按 Agent 显示同步与鉴权状态。可筛选服务、测试连接、重新同步或移除本机配置。

![已管理与已检测的技能](docs/screenshots/agent-skills.png)

**Skills 技能**区分已安装、已下载未装入、本机外部安装与未安装，并标明共享目录。

![skills.sh 技能市场](docs/screenshots/skills-market.png)

在 **skills.sh 技能市场**查看热门榜单，输入至少两个字符搜索，核对来源后可直接安装到当前 Agent。

![个人图谱与知识接入](docs/screenshots/personal-graph.png)

**个人图谱与知识接入**：基于 `examples/sample-graph` 展示本人的表达风格、协作关系图、工作台账和项目与客户。图谱中的内容与风格会在代回时分别作为内容信号和风格信号参与判断。

## 运行结构

```text
backend/twinforge/
  cli.py  config.py  runtime.py     启动、配置及工作区生命周期
  connectors/  silence.py          平台协议、过滤、批次、三段复检与投递
  agents/                          探针、App Server / ACP / CLI 进程、MA 客户端和托管器
  context/  knowledge/             Markdown 图谱和本地文档检索
  registry/                        MCP、Skill 注册和配置投影
    agent_targets.py  extensions.py  本机目录映射、增量同步及底座摘要
    mcp_config.py  mcp_secrets.py    表单与 JSON 校验、凭据加密
    mcp_oauth.py  mcp_probe.py       独立 OAuth 与 tools/list 探测
    skills_hub.py  skills.py         市场与 GitHub 下载、本机技能库和安装检测
  storage/  api/                   SQLite WAL、审计、REST 与 WebSocket
  web_static/                      内嵌的生产前端
backend/tests/                     离线单元、集成及闭环测试
frontend/                          React 19 + TypeScript + Vite
examples/sample-graph/              脱敏图谱和风格规则
docs/PRODUCT_SPEC.md                完整产品设计与后续阶段
```

入站先以连接器内的事件 ID 和「连接器、会话、事件类型、消息 ID」复合键去重。通过过滤后，入队、静默到期、发送前分别复检。窗口内的新消息复用批次并重置截止时间，最长累计等待取 `max_batch_wait_sec`（默认 120 秒）和本通道静默时长的较大值。生成期间新消息会取消旧任务并重新合并。接管和撤回信号可中断未发送任务。

静默期在后台预取图谱和知识。请求把不可信消息与材料封装到带随机标记的边界中，接受结构化回复、跳过或转真人。实际外发先在数据库占用唯一幂等键。超时或回执不明确记 `DELIVERY_UNKNOWN`，禁止重发，需人工核对。真实平台默认冷却 20 秒，连续 3 次自动代回后等待真人介入。模拟器允许连续演示。重启不重放未完成批次。

v1.9.0 复用接管检查的只读历史，合并进程内的短期缓存。每个工作区最多缓存 200 个会话，每会话最近 30 条，读取时过滤超过 6 小时的记录。模型最多收到 10 条前文、合计 2400 字，区分本人、对方和分身。历史中的敏感人事消息会被省略。可选历史查询失败时回退到缓存，必需的接管复检失败时停止发送。

模型可返回 `reply` 或 `no_reply`。无新诉求的确认、致谢等收尾可以不回。提问、待办、日程变化、未完成的追问和图片会触发回复保护。误跳过和机械套话合计最多重试一次，仍无有效正文则放弃发送。敏感人事话题固定婉拒。无需回复计入 `skipped` 和其中的 `no_reply`，不占用连发次数，不触发冷却。审计只保留时间线摘要、图谱命中统计和结构化原因。

### 配置与隔离

```text
$TWINFORGE_HOME/
  config.yaml                       绑定地址、端口、默认工作区、hash_salt_ref
  salt                              首次生成的随机盐，权限 0600
  mcp_secrets.key                   首次保存私密配置时生成的本机密钥，权限 0600
  skills_library/<id>/              全局技能副本、SKILL.md 和 .twinforge-skill.json
  registry/entries.yaml             全局公开声明
  registry/mcp_secrets.enc.json     全局加密凭据
  registry/mcp_oauth/<id>.json      按服务加密的 OAuth 状态
  registry/agent_sync_state.json    各 Agent 配置路径与同步指纹
  workspaces/<id>/
    workspace.yaml                  vault_path、agents、orchestration、平台设置
    runtime.db                      Agent 链接、双模型配置、模型目录快照、运行态和连接器归属
    audit.db                        events、decisions、outbound、feedback
    audit-YYYYMMDD-HH.jsonl         分时审计备份
    dashboard-snapshot.json          计数快照
    context_index.db  knowledge.db   图谱和文档索引
    runtime/                        隔离的 CLI 工作目录
    registry/entries.yaml           工作区公开声明
    registry/mcp_secrets.enc.json   工作区加密凭据
    registry/mcp_oauth/<id>.json    工作区加密授权状态
    ma_tokens/<id>/ma_token.enc     按底座实例隔离的 MA 加密凭据
```

- 左上角工作区菜单可新建与切换。每个工作区独立保存索引、策略、会话和审计。REST 与 WebSocket 均支持 `?workspace=<id>`，省略则使用全局默认工作区。手工修改 YAML 后重启服务。
- 平台凭据字段使用 `${ENV_VAR}` 引用，本机 Agent 托管表单只填写环境变量名。启动前通过进程管理器或本机环境注入。千问办公 MA 也支持在专用 Token 输入框中填写并加密保存。不要把令牌粘到命令、模型名、参数、Skill 正文、挂载材料或聊天中。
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
- 检索在 SQL 内限定披露范围。`owner_only` 仅主人可查，`workspace_internal` 对内部单聊与内部群可见，`external_safe` 才能用于外部代回。本地知识源默认仅主人可见。图谱页默认内部可见，草稿仅主人可查，可在 Frontmatter 中指定 `disclosure_scope`。
- 真实 IM 默认按外部处理。只有在整个连接器都可信时才设置 `internal: true`。例如在 `workspace.yaml` 的 `dingtalk` 下设置后，重启服务，钉钉单聊进入 `internal_dm`，群聊进入 `internal_group`。控制台保存回复规则、改绑 Agent、连接或断开 CLI 都会保留该设置。

### 在知识源页面配置询时检索与企业上下文

新工作区没有实时空间，企业上下文默认停用。两项配置分别保存在工作区的 `live_knowledge_spaces` 和 `enterprise_context` 字段。只在部署环境填写空间、账号和服务信息，凭据由本机工具管理。

1. 在「实时知识库」添加已授权的空间 ID 或 HTTPS 地址。**新空间默认允许对外引用**，内部资料请在保存前收紧披露级别。账号依次采用试搜请求、空间、工作区配置的 Profile，均留空时使用 dws 当前账号。
2. 用「询时试搜」核对改写词、命中文档和链接。勾选「验证业务触发判定」可复现代回的触发条件。静默期并行检索本地和实时资料，最多合并 10 条、读取 4 篇文字文档。实时摘要只供本次请求使用，TwinForge 不将它写入本地索引或审计。
3. 在「企业上下文」查看授权状态、快速编辑代回策略。点「前往个人图谱配置完整 EC 连接器」进入图谱页，选择「千问办公 EC 模式」配置主服务和白黑名单。代回优先依据本地图谱处理人物关系，优先用实时文档回答业务问题。仅在需要补充企业知识时使用 EC。敏感人事问题不触发实时检索或 EC 授权，分身婉拒代答。
4. TwinForge 直接检索企业上下文，逐次校验服务、工具和调用上限。底座只接收本轮脱敏摘录。兼容字段 `pass_server_in_acp_session` 不再控制会话，EC 地址和凭据不会下发给底座。
5. 「刷新状态」显示本工作区的授权状态、北京时间过期时间、授权域名和权限范围。设置连接和启用代回相互独立。

### 在个人图谱切换千问办公 EC 模式

旧工作区和新工作区默认使用「本地模式」。切换到「千问办公 EC 模式」会保存页面选择，保留本地目录、索引、外部来源与事项，不触发梳理。两种模式都沿用同一套代回策略。「启用企业上下文」单独控制代回权限，与「知识源」页共用配置。企业图谱正文请在 [千问办公 EC 控制台](https://ec.dingtalk.com) 查看。

1. 在「填写配置」输入名称、服务标识、传输方式和请求地址。支持 Streamable HTTP 和 SSE。直连检测需要用户提供地址，仅允许 HTTPS 公网或明确指定的本机回环地址，禁止网址携带凭据、查询参数或片段。
2. 也可在「JSON 配置」粘贴下列格式或单个服务对象。输入框仅支持粘贴，内容自动隐藏，可重新粘贴替换或点「清空」。多服务需确认选择。「导入」回填表单供检查，「导入并保存」直接替换连接设置、密钥和请求头。导入 `contextui` 时提取连接信息，映射到安全主服务（默认 `ec-oauth`），保留 `contextui` 黑名单。不会自动扩大白名单。

   ```json
   {"mcpServers":{"ec-oauth":{"url":"https://mcp.example.com/oauth/server/demo","headers":{}}}}
   ```

3. 选择 OAuth 2.0 并保存地址，点「发起 OAuth 授权」，在新窗口完成登录。若浏览器拦截弹窗，点击卡片内的链接。授权链接 10 分钟内有效，服务需支持动态客户端注册和 PKCE S256。请在运行 TwinForge 的本机用回环地址打开控制台。授权成功后自动加载工具，支持自动续期的连接会在下次调用时刷新。
4. 「连接器检测」使用当前表单，不保存草稿。「保存/连接」保存后再检测。「重新加载工具」通过 MCP 握手和 `tools/list` 获取名称、简介和只读判定，不执行业务工具。已保存连接的成功检测结果缓存在工作区的 `ec_tools_cache.json`。
5. 工具白名单留空时使用默认只读规则，指定白名单后须包含首选工具。只有可信只读服务才能加入代回白名单。TwinForge 拦截写操作、`personal_context_search`、黑名单和超预算调用。启用后，实时知识库未命中时，符合条件的消息会作为查询发送给所配置的服务。

远程请求地址在控制台与 API 中隐藏。OAuth 凭据存入工作区的 `ec_oauth.json`，API Key 和请求头值存入 `ec_secrets.json`，均为权限 `0600` 的本机文件，供检测和检索使用。请保护数据目录和备份。「清除授权」移除本机授权与工具缓存。更换地址或鉴权方式会清除旧授权，已保存的密钥或请求头需要重新填写或移除。

### 使用个人图谱工作台

「个人图谱」读取当前工作区的索引。编辑 Vault 后点击「重建索引」。按 `/` 搜索名称、别名或正文，选中结果可直接查看详情。两张关系图均支持拖拽、滚轮缩放和全屏浏览，按 Esc 收起抽屉或退出弹窗。

| 区域 | 如何准备 Markdown |
| --- | --- |
| 我的工作习惯 | 在 `profile/style.md` 写表达风格，在 [habits.md](examples/sample-graph/profile/habits.md) 写工作节奏、决策偏好，在 `profile/ledger.md` 写关注焦点。可用同名小标题或“工作节奏：…”这样的单行标注。 |
| 协作 | 可用 `people/owner.md` 表示本人，或在根目录 `index.md` 声明中心人物。本人指向他人的“上级”“下级”“客户”“同事”关系决定角色，反向关系会对调上下级。在人物正文用“职位：…”和“要点”补充介绍。 |
| 我的工作台账 | 在本人、项目、组织或任务页记录事项。未勾选的 `- [ ]` 进入待办，已勾选的 `- [x]` 进入已完成。风险和未标记完成的普通里程碑进入关注。用 `日期 标题｜摘要` 补充细节，省略日期时沿用页面的 `updated`。 |
| 项目与客户 | 参考[项目页](examples/sample-graph/projects/bridge.md)和[客户组织页](examples/sample-graph/orgs/spruce.md)，按里程碑、决策、风险、事项分节。参与人取自直接相连的人物，两个节点共享至少两位参与人时显示虚线。 |

点击人物或在项目全景中选择「查看原文与上下文」，可核对索引中的 Markdown 正文和关系证据。「试算上下文组装」默认使用当前实体，可另设问题、发送人和预算。试算只做检索与裁剪，不调用模型或发送消息。

### 补充中心人物、沟通风格和事项

展开「个人图谱 → 中心人物与外部只读数据源」。按工作区指定值、`index.md`、`FORMAT.md`、`people/owner.md`、本人标记或别名依次识别中心人物。同一文件优先采用 Frontmatter 声明，其次是带双括号链接的声明，最后才取冒号标注的纯文本。例如在 `index.md` 中写 `中心人物：[[people/owner]]`。重名时建议直接指定实体 ID。

```yaml
graph_context:
  mode: local  # local 或 qwenwork_ec
  owner_entity_id: ""
  readonly_habits_file: null
  readonly_style_file: null
  readonly_ledger_file: null
  extract_ledger_from_messages: true
  ledger_max_items_per_bucket: 50
```

三个文件均可选，使用本机绝对路径或以 `~/` 开头的路径。支持 UTF-8 的 JSON、Markdown 和 TXT，单个文件最多 2 MiB。拒绝符号链接、多重硬链接、系统目录、凭据目录（含 `.gemini` 和 `.codex`）与工作区数据目录。任何目录下的 `ec_secrets.json`、`mcp_config.json` 和 `mcp_oauth_tokens.json` 均不能用作外部来源。文件只读，不会写回。保存后检查可读状态，清空路径再保存即可解除关联。

- 习惯卡先查 `profile/`，再查本人页、有效的图谱风格页和外部文件。只记录查看行为的页面会被跳过。习惯 JSON 支持 `items` 列表，每项可写 `key`、`title` 和 `text`。风格 JSON 支持 `notes` 列表，每项可写 `rating` 和 `comment`。
- **内外部代回都可能将只读风格和习惯文件中的表达偏好发给绑定的模型。** 在 `readonly_style_file` 中填写语气、措辞、句长和标点规则。在 `readonly_habits_file` 中使用「表达风格」小节，或在 JSON 的 `items` 中添加 `{"key": "expression", "text": "少用感叹号。"}`。系统会过滤敏感人事内容、凭据和越权指令。请勿在表达偏好中写入人名、项目名、聊天原文或内部事实。敏感人事回合不注入个人风格，外部台账文件不参与代回。
- 外部单聊和群聊只从上述两份配置文件提取本人风格，跳过兼作图谱页或台账的文件。混合文档只取表达类小节。对外回复保持专业、简洁、直接，不默认用「您」「您好」，避免过度客气和客服腔。图谱内容仅限可公开的姓名和可披露材料，不引用个人档案、别名、人物关系或往来事实。
- 内部代回优先采用图谱档案中的表达偏好，再依次补充配置的风格文件、本人页、图谱风格页和习惯文件。按显示名、去掉括号备注或部门后缀的姓名、账号别名依次匹配联系人。重名时不猜测。人物页的「职责」「与主人的往来事实」「历史约定」等用作事实依据。近期对话仅扩展本地图谱检索，关系证据随图谱材料一起进入不可信数据区。「称呼习惯」「表达样本」「句长偏好」等字段经净化后用于语气指导。
- `knowledge/` 页仅提取复选框和明确的事项章节，如「行动项」「风险」「已完成」。同类最多保留 40 个知识页事项。台账 JSON 支持 `items` 列表，每项填写 `title`、`bucket`（`todo`、`watch` 或 `done`），可选 `summary`、`tags`、`updated_at`、`source_label`。同类同标题优先使用图谱，其次是近期消息和外部台账。
- 默认从后续消息按本地规则提炼事项。标题最多 36 字，脱敏摘要最多 80 字，短消息可能完整出现在摘要里。摘要单独保存在 `context_index.db` 的 `ledger_signals`，不进入审计或自动梳理。每类最多存 60 条，展示近 30 天，写入时清理过期记录。重建索引保留这些记录。关闭开关会停止提炼并隐藏近期来源。旧版只含字数的审计预览无法恢复成历史事项。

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
  reply_policy:
    silence_seconds: 30
    pause_on_owner_takeover: true
    takeover_pause_seconds: 1800
    takeover_detection_mode: owner_read
    reply_badge_enabled: true
    reply_badge_text: "[AI分身代回]"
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

- **钉钉个人模式**。`mode: dws` 使用本机已登录的 `dws` 和主人开放 ID，可指定 `cli_profile`。通过 `event consume` 订阅单聊、群 @ 和群消息，优先取 `event_time`，无时区的历史时间按北京时间解析。引用回复用 `chat +messages-reply --as user --message-id … --content … --idempotency-key … --wait-delivery --yes -f json`，仅有消息 ID 时仍记为投递未知。
  - 引擎要求 `mark_as_read=False`，通过只读 `+chat-messages` 复检主人发言与可用的 `readStatus`。选「本人已读」时，明确的已读信号立即生效。
  - 选「本人已读」时，最新消息到达 2 秒后的复检还会查询 `+unread-chats --count 100`。会话未读数明确为零，或完整列表中没有该会话时，停止代回。会话在列表中但缺少计数时仍视为未读。查询失败、结果异常或满 100 条时，不凭会话缺失推断已读。
- **钉钉机器人模式**。`mode: webhook` 在 `POST /api/webhooks/dingtalk` 校验机器人回调时间戳与签名，经 OpenAPI 发送文本。该模式无法主动查询本人已读状态，可见的真人介入信息取决于平台推送范围。
- **飞书 CLI**。`mode: cli` 使用 `lark-cli event consume im.message.receive_v1` 监听事件，支持只读历史、引用回复和图片下载。以连接器当前身份下载图片，找不到资源标识时尝试按消息取回。
- **飞书 Webhook 与 SDK**。`POST /api/webhooks/feishu` 支持 v2、URL 验证、Verification Token 和[签名验证](https://open.feishu.cn/document/event-subscription-guide/callback-subscription/receive-and-handle-callbacks)。配置 Encrypt Key 时填写 `signing_secret_ref`，否则保留默认 `null`。使用应用机器人 Open ID 匹配群 @。配置主人 Open ID 及读取权限后，通过历史发言和撤回事件复检，普通会话不假设有本人已读能力。发送走消息回复接口。可提供访问令牌，也可设置 `FEISHU_APP_ID` 和 `FEISHU_APP_SECRET` 自动获取应用令牌。可选[官方 SDK 长连接](https://open.feishu.cn/document/server-side-sdk/python--sdk/handle-events)使用 `.venv/bin/pip install -e ".[feishu]"`，设置上述两个环境变量和 `mode: ws`。
- **图片消息**。在本地模拟器可选择或粘贴图片，支持纯图和图文。钉钉 dws、飞书 CLI、Webhook 和 SDK 能识别图片和富文本。通过静默复检后才从消息平台下载，忽略正文中的外部图片链接。钉钉机器人 Webhook 无下载能力。未读到图片时请对方用文字补充或重发。
  - 默认每条消息、每个静默批次各最多 4 张，单张 5 MiB、整批 12 MiB，单张最多 2500 万像素。可在工作区的 `media` 段调整限制。引用图默认开启，合并转发图默认关闭。设 `image_enabled: false` 可关闭图片下载。
  - 支持图片的 ACP 底座会收到图片内容。agy 和 Codex CLI 通过本轮工作目录的临时副本读图。Mock 仅演示数量和类型。图片可能随底座请求发送给模型提供方，请只使用获准处理的图片。临时文件用后即删，审计只保存图片元信息。
  - PNG、JPEG、GIF、WebP 的校验使用标准库。已安装 Pillow 时可处理 BMP 和缩放大图。HEIC 在 macOS 上尝试用系统自带的 sips 转为 JPEG。可给 `media.image_to_text` 配置受信任的本地摘要程序绝对路径，在底座无法原生看图时补充文字摘要。
- **语音**。给 `media.voice_to_text` 配置受信任本机转写程序的绝对路径。转写、摘要程序接收一个已暂存的文件路径，向标准输出写 UTF-8 文字，默认超时 20 秒。语音未配置转写时保守跳过。
- **本地 Agent**。在「Agent 底座」选择 App Server、ACP 或 CLI。常规能力探针使用隔离的 `HOME`，依据版本、帮助输出与 ACP `initialize` 握手识别能力。CLI 的常驻模式需要支持双向 `stream-json`。托管进程默认在工作区的独立目录运行，复用运行 TwinForge 的系统账号的登录配置。额外环境变量按 Agent 配置的白名单透传。仅配置受信任的可执行文件与工作目录。
- **模板与扩展**。`opencode/hermes/dsh/codebuddy/qoder` 使用[声明式模板](backend/twinforge/agents/templates.yaml)，需针对本机版本验证参数与权限。注册表支持全局和工作区声明，同名工作区声明优先。`env_refs` 格式如 `{"API_KEY":"${MY_API_KEY}"}`。投影预览保留凭据引用。同步会写入所选 Agent 的真实配置。钉钉文档支持按需检索，其余在线适配器为预留接口。

### 管理本机 MCP 与技能

- 进入「Agent 底座 → MCP 与技能」查看目标路径。未安装的底座也可预配置。Mock 和千问办公 MA 不支持本机文件同步。需要隔离测试时，在启动前设置 `TWINFORGE_HOME` 与 `TWINFORGE_AGENT_TARGETS_HOME` 为不同的临时目录。后者会覆盖各底座用户目录及其环境变量。
- 读取本机 Agent 的 MCP 配置时，允许配置文件或其父目录是受信 Agent 目录内的合法符号链接（例如 agy 的 `~/.gemini/antigravity/mcp_config.json` 链接到 `~/.gemini/config/mcp_config.json`），写入会落到解析后的真实文件并保留原链接。指向受信目录之外、循环链接、包含 `..` 的路径，以及解析后落在 TwinForge 数据目录内的目标会被拒绝。TwinForge 自身的数据文件仍然不允许任何符号链接。
- MCP 支持填写表单或粘贴单服务 JSON、`mcpServers`。远程服务使用 HTTPS 或本机回环地址，可选无鉴权、Bearer、API Key 或 OAuth 2.0。选择 OAuth 后先保存，再点「发起 OAuth 授权」。授权成功会自动探测工具。更换地址或认证方式后需要重新输入或清除凭据。
- 「测试连接」执行初始化与 `tools/list`。**测试 stdio 会以当前系统账号启动命令**，临时工作目录无法隔离该账号的文件访问权限。仅测试自己信任的命令。环境变量只填引用。
- 支持本机同步的底座默认勾选「保存后同步」。同步按服务标识合并配置，例如 `~/.codex/config.toml` 或 `~/.claude.json`。默认不写鉴权头。显式勾选同步鉴权头会把明文写入本机 Agent 配置并设为 `0600`。OAuth 令牌始终留在 TwinForge。删除注册项会保留已同步副本，需在对应底座单独移除。同步不改变托管会话原有的权限限制。
- 技能可手写，或从 skills.sh 查找并从 GitHub 下载。请确认仓库来源可信。每个技能最多 50 个文件、总计 5 MiB，单文件最大 512 KiB。GitHub 限流时可能只下载 `SKILL.md`，页面会提示附件缺失。安装会把全局库副本复制到选定底座的主目录。「刷新检测」会同时扫描主目录和兼容目录。卸载保留全局库副本，删除共享目录中的技能会影响其他使用该目录的底座。

### 连接本机 Codex

1. 用运行 TwinForge 的系统账号执行 `codex login`，在「Agent 底座」点击「重新探测」。控制台按手动路径、PATH、OpenBot 运行时、ChatGPT.app、常见安装目录的顺序检查，跳过版本检查失败的安装。可通过 `TWINFORGE_OPENBOT_RUNTIMES_DIR` 或 `TWINFORGE_CHATGPT_CODEX_PATH` 指定搜索位置。登录状态来自 `codex login status`。
2. 点「配置链接」。支持 App Server 时优先使用此协议，留空路径可在重新探测时跟随运行时升级。每轮生成独立启动临时只读会话，禁用全局 MCP、命令执行和联网工具。旧版仍可选择 CLI 单次模式运行 `codex exec`。
3. 「测试连接」验证协议握手。「冒烟测试」会用固定测试内容调用模型，可能产生模型费用，可在启动前使用。测试不切换运行实例、不发送 IM 消息，也不写入外发记录。

### 托管与连接器归属

同一工作区可同时运行多个 Agent。新工作区首次启动会自动链接并启动 Mock，模拟器归属 Mock。升级旧工作区时，原主底座和已启用平台的归属会迁入 `runtime.db`。外部 Agent 在服务重启后需手动启动。首次迁移后，旧版 `PUT /api/agents` 仍可保存配置和同步模型参数，IM 入站只调用当前绑定的 Agent。

1. 在「Agent 底座」测试握手并链接，点击「启动」。每个运行实例都有独立的模型配置、冒烟测试、运行信息和停止按钮。单个实例启动失败、停止或退出不会停止其他实例。
2. 在「管理连接器」或「IM 连接器」分配归属。每个连接器只能绑定一个 Agent，同一 Agent 可以管理多个连接器。从连接器下拉框改绑会在同一事务中解除旧归属。启动 Agent 不会自动换绑。平台就绪状态与归属分别显示。
3. 入站、静默到期和发送前检查路由。未绑定或归属 Agent 未启动时，查看「运行总览 → 决策记录」中的 `UNBOUND_CONNECTOR` 或 `BOUND_AGENT_NOT_RUNNING`。其他运行实例不会接手。编辑、解除链接前请先停止目标 Agent。

**升级与回滚**。v1.9.0 沿用 v5 运行库及现有审计列，旧追踪记录没有语境摘要。钉钉与实时知识空间的账号配置统一为 `cli_profile`，读取配置及接口入参时兼容原字段，保存和返回时采用新字段。升级前停服，备份工作区的 `workspace.yaml`、`runtime.db` 和 `audit.db`。v1.8 将 `runtime.db` 从 v4 升为 v5，移除单活索引，保留连接器唯一约束与外键。暂停记录只保存会话的加盐哈希和接管状态，重启后继续计时。如需回退到 v1.7，停服后恢复对应代码、静态资源、原工作区配置和 v4 运行库。审计库新增列可空，兼容历史数据。

握手成功后，模型调用仍可能因认证、权限或额度问题失败。决策记录显示 `AGENT_FAILED` 时，可在「Agent 底座」卡片或 `GET /api/agents` 对应项的 `link_config.last_error` 查看脱敏原因。下一次生成成功后，运行期错误会清除。

### 选择与切换双模型

测试连接和保存链接都会拉取模型列表。可在链接弹窗内选择，也可从已链接卡片的「配置模型」或运行实例卡片的「配置双模型」进入。支持切换模型的底座在运行中保存后，下次请求立即生效。变更常驻 CLI 的回复模型会自动轮换进程。

| 槽位 | 用途 | 选型建议 |
| --- | --- | --- |
| `reply_model` | 消息回复与知识召回模型 | 建议选择该 Agent 旗舰模型 |
| `graph_model` | 个人图谱梳理模型 | 建议选择最快速和便宜的模型 |

两项都可手动输入模型 ID，留空表示使用底座默认值。图谱槽位独立，留空时不会继承回复模型。升级至 `runtime.db` v3 时，旧 `model` 回填至 `reply_model` 并继续镜像，图谱槽位留空。

**千问办公 MA 的实际模型由远端 Agent 版本决定。** `POST /sessions` 不接受模型覆盖，控制台选择回复模型或图谱模型都不会改变 MA 实际使用的模型。诊断中的 `configured_model` 保留所选值，`model_used` 记录 `GET /sessions/{sid}` 返回的 `mode`，无法确认时留空。

控制台展示实际来源与获取时间。ACP 优先读取协议返回的模型信息，缺失时尝试对应 CLI。agy 和 OpenCode 执行 `models`，Codex 优先只读 `${CODEX_HOME:-~/.codex}/models_cache.json`，其他 CLI 依据帮助中声明的查询命令探测。MA 读取 `/session-modes` 并结合远端 Agent 的 `model.mode`。只有 Mock 提供内置演示选项。列表为空时，界面会说明原因并提供手动输入。点击「重新获取模型列表」可跳过 5 分钟的内存缓存。目录只表示上游返回的选项，实际权限以调用结果为准。

查询本地模型时，TwinForge 保留当前系统账号的 `HOME`、XDG 目录及 `CODEX_HOME` 等配置，让 Agent 能读取已有登录状态和提供商配置。出现认证提示时，请用运行 TwinForge 的系统账号登录对应 CLI，再重新获取列表。

模型查询默认超时为 CLI 20 秒、ACP 12 秒。在 TwinForge 进程环境中设置 `TWINFORGE_MODEL_DISCOVERY_TIMEOUT` 可统一调整，也可用 `TWINFORGE_CLI_MODEL_DISCOVERY_TIMEOUT` 和 `TWINFORGE_ACP_MODEL_DISCOVERY_TIMEOUT` 分别设置。分项设置优先，单位为秒，非法值回退到相应的默认值。

知识召回将指定披露域内检索到的片段交给运行中的 Agent。知识召回、手动和自动图谱梳理可传 `agent_id`。未指定时优先选择已配置对应模型槽位的运行实例，同等条件下优先工作区主底座，再优先非 Mock 实例。只读梳理接口 `/api/context/curate` 与 `/api/graph/curate` 使用脱敏材料及关联图谱上下文，返回实体、关系与洞察建议。两个接口在没有运行中 Agent 时均返回 409 `NO_RUNNING_AGENT`。

### 千问办公 MA

进入「Agent 底座 → 千问办公 MA → 配置链接」，确认 API 地址可信后，在 **Token** 密码框粘贴 Workspace Token。点击「测试连接」可用新输入的 Token 查询可选 Agent 和模型，不会保存。选择远端 Agent 并保存链接，验证成功后 TwinForge 才会在本机加密保存 Token。编辑时留空保留原值，点击「更换」可更新。更换 API 基础地址时，请重新输入或先清除本地 Token。

凭据按本地工作区和底座实例隔离，使用与 MCP 相同的 Fernet 加密机制。请保护好 `TWINFORGE_HOME` 下的密钥和密文文件。控制台只显示「已本地加密保存」「来自环境变量」或「Token 未配置」，不会回显已保存的值。

本地 Token 优先。未保存或点击「清除」后，服务端会回退到「高级选项」指定的环境变量。没有后备值时，链接仍保留，重新配置凭据后才能连接。解除链接会同时清除该实例的本地 Token。原有环境变量配置、CLI 和 CI 可继续使用。

| 字段 | 含义 |
| --- | --- |
| `base_url` | 默认 `https://managed-agent.qwenwork.cn/v1/managed-agent`，仅使用可信服务地址。HTTP 仅供本机回环测试 |
| `workspace_id` | 千问办公工作空间 UUID，独立于本地工作区名称 |
| `remote_agent_id` | 远端 Agent UUID。测试连接时可留空，先从列表中选择 |
| `ma_token` | 可选，只写。测试连接时临时使用，保存链接时加密保存 |
| `token_env_var` | 可选，后备环境变量名，默认 `MA_WORKSPACE_TOKEN`。此处只填写变量名 |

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
| `GET /api/events` | 仅传 `limit` 或不传参时返回数组及分页响应头。传 `page`、`page_size`、`offset` 或 `envelope=true` 时返回含 `items` 的分页对象 |
| `GET /api/audit` | 按 `tab=events`、`decisions`、`outbound` 或 `feedback` 分页。省略 `tab` 同时返回四张表及各自的分页信息。支持 `page` 和 `page_size`，也可用 `limit` 和 `offset` |
| `GET /api/traces/{trace_id}` | 查看事件、决策、同批次外发、反馈及可评价状态。`summary` 包含 `conversation_context`、`graph_retrieval` 和 `context_decision` |
| `POST /api/simulator/seed` | 注入 `messages`，每条含 `role`（`self`、`other` 或 `assistant`）、`text`，可选 `age_seconds` 和 `sender_name`。最多 20 条，不触发接管 |
| `POST /api/simulator/inbound` | 可通过 `context_messages` 一并加入前文，支持指定 `sender_display_name`、`trust_zone` 和 `conversation_id` |
| `DELETE /api/simulator/history` | 清空 `conversation_id` 指定的模拟会话和短期缓存，默认 `demo-dm` |
| `GET /api/simulator/history` | 通过 `decision_summary` 查看本轮结果。可使用 `conversation_id`、`limit` 和上一批的 `next_before_seq` 作为 `before_seq` 向前翻页 |
| `GET /api/context/ledger` | 用 `bucket=todo`、`watch` 或 `done` 选择分类，按 `page` 和 `page_size` 分页 |
| `POST /api/agents/{id}/test` | 对已链接底座执行一次只读冒烟测试，返回模型、耗时和脱敏结果 |
| `GET/PUT/PATCH /api/connectors/{cid}/reply-policy` | 查询或更新指定连接器的静默、接管与标签规则，返回预览、能力、实际判断方式和暂停会话数 |
| `GET/DELETE /api/connectors/{cid}/pauses` | 查看或解除暂停。可传 `conversation_id` 限定某个会话，省略时作用于该通道所有会话 |
| `GET/PUT /api/orchestration/reply-badge` | 旧接口返回 `Deprecation: true`。GET 的 `per_connector` 包含各通道设置。PUT 会把新标签开关和文案写入所有通道 |
| `GET /api/context/workbench` | 返回习惯、协作、项目、台账，以及 `owner_resolution`、`style_profile` 和 `ledger_meta` |
| `GET /api/agents`、`GET /api/agents/{id}`、`POST /api/agents/probe` | 查询全部或单个底座、重新探测。列表与 `GET /api/health` 返回 `running_count` 和 `running_agents`，各实例有独立的 `last_models_used`。保留 `active_agent` 兼容旧客户端 |
| `GET /api/agents/{id}/models?refresh=true` | 强制重新获取模型、来源、状态与推荐值。省略参数时可使用有效内存缓存 |
| `PATCH /api/agents/{id}/models` | 设置 `reply_model` 或 `graph_model`，可同时修改。传空串重置，省略的槽位保持不变 |
| `GET/POST /api/knowledge/live-spaces`、`PUT/PATCH/DELETE /api/knowledge/live-spaces/{space_id}` | 查询、新增、替换、局部更新或删除空间配置 |
| `POST /api/knowledge/live-spaces/search` | 提交 `query` 试搜，可指定 `space_ids`、`cli_profile`、`zone`、`bypass_trigger` 与 `read_body`。敏感人事拦截始终生效 |
| `GET/PUT /api/knowledge/enterprise-context`、`GET /api/knowledge/enterprise-context/status` | 读取和增量更新 EC 配置，或查看授权状态与上次检测。省略字段时保留原值，`clear_api_key: true` 清除密钥，`headers: []` 清除请求头 |
| `POST /api/knowledge/enterprise-context/parse-json`、`POST /api/knowledge/enterprise-context/import-json` | 传 `raw_json` 字符串预览或导入。多个候选时需通过 `selected_server` 指定原服务名，未选择就保存返回 409 |
| `POST /api/knowledge/enterprise-context/test` | 传 `{}` 检测已保存配置，或传表单字段检测草稿 |
| `POST /api/context/ec/oauth/start`、`GET /api/context/ec/oauth/callback`、`POST /api/context/ec/oauth/disconnect` | 发起授权、接收浏览器回调、清除本机授权。回调通过一次性状态值定位工作区，无需指定工作区参数 |
| `POST /api/knowledge/recall` | 传 `{"query":"试点","zone":"owner_self","limit":5}`，返回回答、引用、片段与模型诊断 |
| `GET /api/connectors/cli/status` | 查询两种 CLI 的状态，`refresh=true` 重新探测 |
| `POST /api/connectors/{platform}/cli/{action}` | 平台使用 `dingtalk` 或 `feishu`，操作使用 `install`、`connect`、`disconnect`。连接时可传 `profile` 或 `identity` |
| `GET/PUT /api/graph/config`、`GET /api/graph/browse` | 查询目录、自动梳理、`graph_context` 及文件状态。传 `{"graph_mode":"qwenwork_ec"}` 或 `{"graph_mode":"local"}` 切换模式。更新时将要修改的来源字段直接放在请求体顶层，空串清除路径。浏览接口支持 `path` 和 `show_hidden` |
| `POST /api/graph/curate/auto` | 触发写入并重建，默认等待结果。传 `{"wait":false}` 后立即返回 202 |
| `POST /api/context/curate`、`POST /api/graph/curate` | 传 `{"source_text":"项目已进入试点","focus":"entities_and_relations"}`，返回摘要、提案与模型诊断 |
| `POST /api/agents/{id}/verify`、`POST/PUT/DELETE /api/agents/{id}/link` | 预检、链接、编辑和解除链接。解除已有绑定需确认 `?force=true` |
| `POST /api/agents/{id}/start`、`POST /api/agents/{id}/stop` | 默认独立启停。仅显式传 `{"switch":true}` 启动时先停其他实例 |
| `GET/PUT/DELETE /api/connectors/{cid}/binding` | 查询、分配或解除归属。PUT 指定 `agent_id` 即可原子改绑。显式传 `"reassign":false` 时冲突返回 409 `CONNECTOR_ALREADY_BOUND` |
| `GET/POST /api/agents/{id}/connectors`、`DELETE /api/agents/{id}/connectors/{cid}` | 查询受管连接器、按 `connector_ids` 原子批量绑定或逐项解绑。批量绑定默认检查冲突，确认改绑传 `"reassign":true` |
| `GET /api/agents/extensions/summary`、`GET /api/agents/{id}/mcps`、`GET /api/agents/{id}/skills` | 聚合统计、本机同步与安装检测 |
| `POST /api/registry/mcp`、`POST /api/registry/mcp/parse-json`、`POST /api/registry/mcp/test` | 新增服务、脱敏预览与工具探测 |
| `GET /api/skills-hub/popular`、`GET /api/skills-hub/search?q=pdf`、`POST /api/skills-hub/download` | 热门、搜索与下载，可用 `install_to_agent_id` 指定安装目标 |

`/ws/events` 按工作区推送审计变更及 `agent_extensions_updated`、`agent_state`、`agent_models_updated`、`connector_binding`、`connector_policy_updated`、`takeover_pause_updated`、`agent_action_required`、`cli_connector_status`、`graph_config_updated`、`graph_curation_updated`、`live_spaces_updated`、`enterprise_context_updated`。`POST /api/simulator/reply`、`/read`、`/recall` 与入站接口使用相同的会话标识。API 调用 `GET /api/registry/projection?target=codex` 可查看投影。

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

