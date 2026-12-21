# TwinForge

TwinForge 是一套本地优先的个人 IM 代回服务。守护进程负责收消息、等待真人介入、检索本地材料、调用 CLI Agent 和记录决策。浏览器直接访问同一个进程托管的中文控制台。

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
| `twinforge probe` | 探测 8 类外部 CLI 及内置 Mock，显示路径、版本和协议 |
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
  agents/                          探针、CLI 进程、主备路由、声明式模板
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
    audit.db                        events、decisions、outbound、feedback
    audit-YYYYMMDD-HH.jsonl         分时审计备份
    dashboard-snapshot.json          计数快照
    context_index.db  knowledge.db   图谱和文档索引
    runtime/  registry/              隔离的 CLI 工作目录和工作区声明
```

- 左上角工作区菜单可新建与切换。每个工作区独立保存索引、策略、会话和审计。REST 与 WebSocket 均支持 `?workspace=<id>`，省略则使用全局默认工作区。手工修改 YAML 后重启服务。
- 凭据字段只能填写 `${ENV_VAR}` 引用，按需在内存解析。启动前通过进程管理器或本机环境注入。不要把令牌粘到命令、模型名、参数、Skill 正文、挂载材料或聊天中。
- SQLite 启用 WAL 和外键，文件权限 `0600`。外部事件、会话、消息及发送者 ID 只以加盐 SHA-256 摘要进入审计，正文只记录长度。可在全局配置设置 `hash_salt_ref: '${TWINFORGE_HASH_SALT}'`。自行计算名单时使用 `SHA256(盐 + "|" + 原始 ID)` 的 UTF-8 十六进制摘要。保留原盐，轮换会影响名单和历史去重。
- 控制台只监听本机回环地址并检查 Host 与浏览器同源。它具有本机文件挂载权限，仅供受信任用户操作。没有面向公网的用户认证。不要把整个服务暴露到公网。需要平台回调时只转发对应 Webhook 路径并保留原始请求体和签名头。
- 审计不包含消息正文，**图谱和知识索引会保存本地材料正文**。请妥善保护数据目录，备份时停服或使用 SQLite 的一致性备份。调用外部 CLI 后，提示内容可能由其发送给模型提供方。

### 挂载 Markdown 个人知识图谱

在控制台新建工作区并填写已有仓库的绝对路径，或在目标 `workspace.yaml` 修改 `vault_path: "~/Vaults/personal-graph"`，重启后执行 `twinforge index --workspace default`。索引器仅读取源文件，重建会替换派生图表，不改写原 Markdown。可以先对仓库副本验证。

- 读取 `people/`、`orgs/`、`projects/`、`topics/`、`knowledge/`、`sources/` 及 `profile/{boundaries,style,habits,ledger}.md`。
- Frontmatter 支持 `id/type/name/aliases/updated/status`。`graph.relationships[]` 使用 `predicate/object/evidence/confidence/status/as_of/verification`。引用可按相对路径、稳定 ID、名称或唯一别名解析。参见[人物样例](examples/sample-graph/people/owner.md)。重建结果的 `warnings` 列出歧义、无效或缺字段的文件。
- 11 个默认谓词为认识、同事、上级、下级、客户、合作、同一部门、同一项目、参与、源自、涉及。工作区 `predicates` 可追加词表。
- 使用 SQLite FTS5 与中文单双字索引，发送人精确匹配优先，再检索正文和一跳邻居。热规则、图谱、资料分别受预算约束。`tokens` 使用 UTF-8 字节数作保守估计，按完整字符截断，预算只针对装配的上下文文本。
- 本地知识源支持 UTF-8 文本、Markdown、Python、TS/JS、JSON、YAML 等。跳过隐藏文件、符号链接、常见产物、目录内 `.gitignore` 规则命中的文件、二进制和大于 8 MiB 的单文件。挂载后立即索引，后续点击增量索引或执行 `twinforge index`。按 SHA-256 跳过未变文件，清理已删除文档，保留原路径、章节、分块序号及字符偏移。
- 检索在 SQL 内限定披露范围。`owner_only` 仅主人可查，`workspace_internal` 对内部单聊与内部群可见，`external_safe` 才能用于外部代回。知识源默认仅主人可见。图谱页默认内部可见，草稿仅主人可查，可在 Frontmatter 中指定 `disclosure_scope`。真实 IM 默认按外部处理，只对完全可信的内部连接器设置 `internal: true`。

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

平台开关默认关闭。先使用专用测试账号验证，确认确实允许自动发送后再启用。下面是自动生成的工作区配置中的可选字段示例，修改对应段即可。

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

- **钉钉个人模式**。`mode: dws` 使用本机已登录的 `dws` 和主人开放 ID，可指定 `dws_profile`。通过 `+listen-im` 订阅单聊和群 @，优先取 `event_time`，无时区的历史时间按北京时间解析。引用回复用 `+messages-reply --content … --wait-delivery`，仅有消息 ID 时仍记为投递未知。
  - 引擎要求 `mark_as_read=False`，通过只读 `+chat-messages` 复检主人发言与可用的 `readStatus`。明确的已读信号立即生效。
  - 最新消息到达 2 秒后的复检还会查询 `+unread-chats --count 100`。会话未读数明确为零，或完整列表中没有该会话时，停止代回。会话在列表中但缺少计数时仍视为未读。查询失败、结果异常或满 100 条时，不凭会话缺失推断已读。
- **钉钉机器人模式**。`mode: webhook` 在 `POST /api/webhooks/dingtalk` 校验机器人回调时间戳与签名，经 OpenAPI 发送文本。该模式无法主动查询本人已读状态，可见的真人介入信息取决于平台推送范围。
- **飞书**。`POST /api/webhooks/feishu` 支持 v2、URL 验证、Verification Token 和[签名验证](https://open.feishu.cn/document/event-subscription-guide/callback-subscription/receive-and-handle-callbacks)。配置 Encrypt Key 时填写 `signing_secret_ref`，否则保留默认 `null`。使用应用机器人 Open ID 匹配群 @。配置主人 Open ID 及读取权限后，通过历史发言和撤回事件复检，普通会话不假设有本人已读能力。发送走消息回复接口。可提供访问令牌，也可设置 `FEISHU_APP_ID` 和 `FEISHU_APP_SECRET` 自动获取应用令牌。可选[官方 SDK 长连接](https://open.feishu.cn/document/server-side-sdk/python--sdk/handle-events)使用 `.venv/bin/pip install -e ".[feishu]"`，设置上述两个环境变量和 `mode: ws`。
- **媒体**。可给 `media.voice_to_text` 和 `media.image_to_text` 分别配置受信任本机可执行文件的绝对路径。处理器接收一个临时文件路径，向标准输出写 UTF-8 转写或摘要。支持含媒体句柄的 dws 和飞书消息，默认超时 20 秒，未配置时保守跳过。仓库不捆绑 ASR 或视觉模型。
- **Agent 底座**。在同名页面配置主备、模型、思考档位、超时和轮次。`agy` 支持常驻 `stream-json` 或单次模式，`claude-code` 调用 `claude`，`codex` 调用只读 `codex exec`。探针仅运行版本及帮助命令，不验证付费调用权限。每个底座使用独立 HOME，按需配置对应 CLI 支持的环境认证或在隔离目录完成登录。主底座不可用、超时或输出无效时尝试备用，连续失败 3 次熔断 60 秒。常驻会话切换会话标识、达到默认 25 轮或异常时重置。
- **模板与扩展**。`opencode/hermes/dsh/codebuddy/qoder` 使用[声明式模板](backend/twinforge/agents/templates.yaml)，需针对本机版本验证参数与权限。注册表支持全局和工作区声明，同名工作区声明优先。`env_refs` 格式如 `{"API_KEY":"${MY_API_KEY}"}`。控制台生成配置与技能文件预览，保留凭据引用，不执行 MCP 服务、不修改宿主 CLI 全局配置。在线文档四类适配器为预留接口，当前不联网同步。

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

接口清单可在 `/openapi.json` 查看。`/ws/events` 按工作区推送审计变更。`POST /api/simulator/reply`、`/read`、`/recall` 与入站接口使用相同的会话标识。API 调用 `GET /api/registry/projection?target=codex` 可查看投影。

```bash
.venv/bin/pytest -q
.venv/bin/ruff check backend
cd frontend
npm install
npm run build
```

重新构建前端需要 Node.js 22.12+ 和 npm。Vite 只向 `../backend/twinforge/web_static` 输出。测试使用临时工作区、虚构事件、模拟 HTTP 请求和临时 CLI 进程，不会向实际 IM 发送消息。真实平台账号兼容测试和 72 小时稳定性验收需在目标部署环境另行执行。

## 开源

采用 Open-Core 模式。此仓库的本地引擎、图谱协议、基础连接器、底座适配层与控制台按 [Apache-2.0](LICENSE) 开源。外部 CLI、模型和平台服务遵循各自的许可与使用条款。完整设计与后续计划见[产品规格](docs/PRODUCT_SPEC.md)。

