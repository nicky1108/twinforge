import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  Bot,
  CheckCheck,
  MessageSquareReply,
  MessagesSquare,
  SlidersHorizontal,
  Timer,
  Undo2,
  UserRound,
} from "lucide-react";
import {
  AgentList,
  useBindingEditor,
  protocolLabel,
  api,
  clock,
  Connector,
  Empty,
  Heading,
  Loading,
  displayName,
  notify,
  type TakeoverPauseState,
  type ContextDecisionMeta,
  type GraphRetrievalMeta,
  type TraceContextMeta,
  RevProps,
  Tabs,
  Tag,
  useData,
} from "./ui";

import { ConnectorConfigModal } from "./ConnectorConfigModal";
import {
  DecisionLine,
  pluginReasons,
  type PluginDecision,
} from "./ReplyPlugins";
import { formatPauseDuration, resume } from "./ConnectorRuleCard";
import { AgentIcon } from "./AgentIcon";
import { TraceModal, tierNames, reasons } from "./Dashboard";
import {
  Attachment,
  AttachmentBadges,
  ImageComposer,
  imageInput,
} from "./ImageAttachments";

const senderLabels: Record<string, string> = {
  user: "普通联系人",
  bot: "机器人",
  digital_employee: "数字员工",
  system: "系统",
  app: "应用",
  assistant: "助手账号",
  unknown: "未知",
};
const messageLabels: Record<string, string> = {
  text: "文本",
  system: "系统消息",
  work_notice: "工作通知",
  notification: "通知",
  functional: "功能消息",
  card: "卡片",
  action_card: "操作卡片",
  interactive: "交互卡片",
  oa: "OA 消息",
  image: "图片",
  voice: "语音",
  video: "视频",
  file: "文件",
  post: "富文本",
};
const ordinary = { sender_type: "user", message_type: "text" };
type MessageTypes = typeof ordinary;
type MaterialChoice = { id: string; index: number; title: string; version?: string };

export function MaterialChoices({
  choices,
  disabled,
  choose,
}: {
  choices: MaterialChoice[];
  disabled: boolean;
  choose: (index: string, id: string) => void;
}) {
  return (
    <div className="row wrap sim-choices" role="group" aria-label="选择材料">
      {choices.map(({ id, index, title, version }) => (
        <button
          type="button"
          key={id}
          disabled={disabled}
          aria-label={`选 ${index}，${title} ${version || ""}`.trim()}
          onClick={() => choose(String(index), id)}
        >
          选 {index}
        </button>
      ))}
    </div>
  );
}

const presets = [
  ["普通联系人", "user", "text", "模拟提问，当前进度如何？"],
  ["数字员工", "digital_employee", "text", "模拟任务已完成"],
  ["系统/工作通知", "system", "work_notice", "模拟工作通知"],
  ["功能/卡片消息", "user", "card", "模拟功能卡片"],
  ["助手账号", "assistant", "text", "模拟日程提醒"],
];

export function FilterScenarios({
  disabled,
  send,
}: {
  disabled: boolean;
  send: (text: string, types: MessageTypes) => void;
}) {
  return (
    <div className="sim-filter-presets" role="group" aria-label="场景预设">
      <small>场景预设 · 点击发送</small>
      <div className="row wrap">
        {presets.map(([label, sender_type, message_type, text]) => (
          <button
            type="button"
            disabled={disabled}
            key={label}
            onClick={() => send(text, { sender_type, message_type })}
          >
            {label}
          </button>
        ))}
      </div>
    </div>
  );
}

const personas = {
  peer: { label: "熟人同事", name: "小林" },
  manager: { label: "上级", name: "南星" },
  client: { label: "外部客户", name: "纸鸢" },
};
const seedText = "今晚我住城东星河酒店，明天一早直接去会场";

export function SimulatorScenarios({
  disabled,
  send,
}: {
  disabled: boolean;
  send: (text: string) => void;
}) {
  return (
    <div className="sim-scenarios">
      <button disabled={disabled} onClick={() => send("可以，我和阿青在一块")}>
        本人同步 → 简短确认
        <small>预期无需回复</small>
      </button>
      <button
        disabled={disabled}
        onClick={() => send("可以，明天几点在大堂碰面？")}
      >
        本人同步 → 含新提问
        <small>预期正常代回</small>
      </button>
    </div>
  );
}

type DecisionSummary = ContextDecisionMeta & {
  context_summary: TraceContextMeta;
  graph_summary: GraphRetrievalMeta;
};

export function SimulatorDecision({
  summary,
  view,
}: {
  summary: DecisionSummary;
  view: () => void;
}) {
  const count = summary.context_summary?.history_count ?? 0;
  const tier = summary.graph_summary?.style_signals?.relation_tier;
  const reply = summary.action === "reply";
  const reason = reasons[summary.reason_code]?.split("（")[0];
  return (
    <div className={"sim-decision row wrap " + (reply ? "sent" : "skipped")}>
      <span>
        {!reply &&
          (summary.action === "no_reply" ? "无需回复 · " : "已跳过 · ")}
        {!reply && reason && reason + " · "}参考 {count} 条历史上下文
        {reply && tier && tierNames[tier] && " · " + tierNames[tier] + "口吻"}
      </span>
      <button className="link" onClick={view}>
        查看追踪
      </button>
    </div>
  );
}

type History = {
  total: number;
  has_more: boolean;
  next_before_seq: number | null;
  active_choices?: Record<string, number>;
  items: {
    seq: number;
    message_id: string;
    conversation_id: string;
    role: string;
    text: string;
    time: number;
    trace_id: string;
    sender_display_name?: string;
    sender_type?: string;
    message_type?: string;
    is_seed?: boolean;
    recalled?: boolean;
    decision_summary?: DecisionSummary;
    plugin_decisions?: PluginDecision[];
    plugin_delivery?: string;
    media_action?: "forward_message" | "emotion";
    media_title?: string;
    choices?: MaterialChoice[];
    attachments?: Attachment[];
    agent_id?: string;
    agent_name?: string;
    model_used?: string;
    takeover_result?: {
      reason: string;
      pause_until_ms?: number;
      matched_rule?: string;
      matched_value?: string;
    };
  }[];
  pending: null | { count: number; deadline_ms: number; stage: string };
  takeover_pause: TakeoverPauseState | null;
  now_ms: number;
};

type Persona = keyof typeof personas;
type Session = {
  type: string;
  persona: Persona;
};
const initialSession: Session = { type: "单聊", persona: "peer" };

function conversationId({ type, persona }: Session) {
  return (
    (type === "群聊 @" ? "demo-group" : "demo-dm") +
    (persona === "peer" ? "" : "-" + persona)
  );
}

export default function Simulator({ rev }: RevProps) {
  const [agents] = useData<AgentList>("agents", rev);
  const [connectors, refresh] = useData<Connector[]>("connectors", rev);
  const [session, select] = useState(initialSession);
  const simulator = connectors?.find((c) => c.id === "simulator");
  if (!connectors || !agents) return <Loading />;
  if (!simulator) return <Empty>当前工作区没有可用的本地模拟器。</Empty>;
  // Keep messages, pause timers and pagination scoped to one conversation.
  return (
    <SimulatorSession
      key={conversationId(session)}
      session={session}
      select={select}
      simulator={simulator}
      agents={agents.items}
      refresh={refresh}
      rev={rev}
    />
  );
}

type SessionProps = {
  session: Session;
  select: (session: Session) => void;
  simulator: Connector;
  agents: AgentList["items"];
  refresh: () => void;
};

function SimulatorSession({ rev, ...props }: SessionProps & RevProps) {
  const [history, reload, error] = useData<History>(
    "simulator/history?limit=40&conversation_id=" +
      conversationId(props.session),
    rev,
  );
  if (error && !history)
    return (
      <Empty>
        {error}
        <button onClick={reload}>重试</button>
      </Empty>
    );
  if (!history) return <Loading />;
  return <SimulatorPanel {...props} history={history} reload={reload} />;
}

export function SimulatorPanel({
  simulator,
  agents,
  history,
  reload,
  refresh,
  session = initialSession,
  select,
}: SessionProps & { history: History; reload: () => void }) {
  const { type, persona } = session;
  const id = conversationId(session);
  const group = type === "群聊 @";
  const { binding, reply_policy: policy } = simulator;
  const [configOpen, setConfigOpen] = useState(false);
  const [types, setTypes] = useState(ordinary);
  const [outcome, setOutcome] = useState("SENT");
  const [seed, setSeed] = useState(seedText);
  const [traceId, view] = useState("");
  function refreshAll() {
    refresh();
    reload();
  }
  const editor = useBindingEditor(refreshAll);
  const conversation = {
    conversation_id: id,
    conversation_type: group ? "group" : "dm",
    trust_zone:
      persona === "client"
        ? "external"
        : group
          ? "internal_group"
          : "internal_dm",
  };
  const { pending, takeover_pause: pause } = history;
  const [now, tick] = useState(history.now_ms);
  const [busy, setBusy] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const [messages, setMessages] = useState(history.items);
  const [older, loadingOlder] = useState(false);
  const anchor = useRef<number | null>(null);
  const bottom = useRef(true);
  useLayoutEffect(() => {
    if (messages === history.items) return;
    const node = box.current;
    bottom.current =
      !node || node.scrollHeight - node.scrollTop - node.clientHeight < 50;
    setMessages((previous) => {
      const first = history.items[0]?.seq;
      const retained = previous.filter((item) => item.seq < first);
      return [...retained, ...history.items].slice(-history.total);
    });
  }, [history]);
  useLayoutEffect(() => {
    const node = box.current;
    if (!node) return;
    if (anchor.current != null)
      node.scrollTop = node.scrollHeight - anchor.current;
    else if (bottom.current) node.scrollTop = node.scrollHeight;
    anchor.current = null;
  }, [messages]);
  async function loadOlder() {
    const before = messages[0]?.seq;
    if (!before || older) return;
    loadingOlder(true);
    try {
      const previous = await api<History>(
        "simulator/history?conversation_id=" +
          id +
          "&limit=40&before_seq=" +
          before,
      );
      if (!box.current) return;
      anchor.current = box.current.scrollHeight - box.current.scrollTop;
      setMessages((items) => [
        ...previous.items.filter((m) => m.seq < items[0]?.seq),
        ...items,
      ]);
    } catch (e) {
      notify(e);
    } finally {
      loadingOlder(false);
    }
  }
  useEffect(() => {
    const expiry = Math.min(...Object.values(history.active_choices ?? {}));
    if (!Number.isFinite(expiry)) return;
    const timer = setTimeout(reload, Math.max(0, expiry - history.now_ms) + 50);
    return () => clearTimeout(timer);
  }, [history, reload]);
  useEffect(() => {
    if (!pending && !pause) return;
    tick(history.now_ms);
    const start = Date.now();
    const timer = setInterval(
      () => tick(history.now_ms + Date.now() - start),
      pending ? 100 : 500,
    );
    const poll = pending ? setInterval(reload, 1100) : undefined;
    const end = pause
      ? setTimeout(
          () => {
            reload();
            refresh();
          },
          Math.max(0, pause.pause_until_ms - history.now_ms) + 50,
        )
      : undefined;
    return () => {
      clearInterval(timer);
      clearInterval(poll);
      clearTimeout(end);
    };
  }, [history, pending, pause, reload, refresh]);
  async function act(
    action: "clear" | "seed" | "inbound" | "read" | "reply" | "recall",
    content = "",
    files: File[] = [],
    previous = "",
    attributes: MessageTypes & { choice_id?: string } = types,
  ) {
    setBusy(true);
    try {
      if (action === "clear") {
        await api(
          "simulator/history?conversation_id=" + encodeURIComponent(id),
          "DELETE",
        );
        setMessages([]);
        notify("已清空当前模拟会话");
        refreshAll();
        return true;
      }
      if (previous) {
        await api("simulator/seed", "POST", {
          ...conversation,
          messages: [{ role: "self", text: previous, age_seconds: 180 }],
        });
        if (action === "seed") {
          reload();
          return true;
        }
      }
      // The default target can be a recalled message in a merged batch.
      const target =
        action === "read" || action === "recall"
          ? [...messages]
              .reverse()
              .find(
                (m) =>
                  m.role === "inbound" &&
                  !m.recalled &&
                  !m.is_seed &&
                  !m.takeover_result?.reason.startsWith("FILTERED_") &&
                  !m.takeover_result?.reason.startsWith("BLOCKED_"),
              )
          : undefined;
      const result = await api<{
        status: string;
        reason?: string;
        message?: string;
      }>("simulator/" + action, "POST", {
        ...conversation,
        message_id: target?.message_id,
        ...(action === "inbound"
          ? {
              ...attributes,
              media_outcome: outcome,
              relation_tier: {
                peer: "familiar_peer",
                manager: "superior",
                client: "external_client",
              }[persona],
            }
          : {}),
        sender_display_name:
          action === "inbound" ? personas[persona].name : undefined,
        text: content,
        images: await Promise.all(files.map(imageInput)),
      });
      if (
        result.status === "skipped" &&
        (result.reason === "UNBOUND_CONNECTOR" ||
          result.reason === "BOUND_AGENT_NOT_RUNNING")
      ) {
        notify(new Error(result.message));
      }
      if (attributes.choice_id && result.reason === "UNSUPPORTED_TYPE")
        notify("该列表已失效，请重新索取材料");
      if (
        action === "read" ||
        action === "reply" ||
        result.status === "skipped"
      )
        refresh();
      reload();
      return true;
    } catch (e) {
      reload();
      notify(e);
      return false;
    } finally {
      setBusy(false);
    }
  }
  const remaining = pending
    ? Math.max(0, (pending.deadline_ms - now) / 1000)
    : 0;
  const pauseSeconds = pause
    ? Math.max(0, Math.ceil((pause.pause_until_ms - now) / 1000))
    : 0;
  const trigger =
    pause?.trigger_mode === "owner_read" ? "本人已读" : "本人回复";
  const takeover = policy.pause_on_owner_takeover
    ? "接管暂停 " + formatPauseDuration(policy.takeover_pause_seconds)
    : "接管仅取消当前批次";
  const openConfig = () => setConfigOpen(true);
  return (
    <>
      <Heading
        title="消息模拟器"
        subtitle="在本地测试单聊、群聊 @ 与多轮语境，验证静默窗口、接管暂停与分身代回决策。"
      >
        <button
          type="button"
          className={binding.routable ? "" : "primary"}
          aria-haspopup="dialog"
          onClick={openConfig}
        >
          <SlidersHorizontal />
          规则配置
        </button>
      </Heading>
      <section className="card sim-status-bar" aria-label="模拟器状态">
        <div className="row wrap">
          {binding.agent_id ? (
            <>
              <AgentIcon agentId={binding.agent_id} />
              <Tag color={binding.routable ? "green" : "orange"}>
                归属 · {binding.agent_name || displayName(binding.agent_id)}
                {binding.routable &&
                  binding.agent_protocol &&
                  " · " + protocolLabel(binding.agent_protocol)}
                {binding.routable ? " · 运行中" : " · 未启动"}
              </Tag>
              {!binding.routable && (
                <a className="link" href="#agents">
                  前往启动
                </a>
              )}
            </>
          ) : (
            <>
              <Tag color="orange">未绑定 Agent · 暂停代回</Tag>
              <button type="button" className="link" onClick={openConfig}>
                立即绑定
              </button>
            </>
          )}
        </div>
        <Tag color="purple">静默 {policy.silence_seconds} 秒</Tag>
        {pause ? (
          <Tag color="orange">
            {trigger} · 暂停中（{pauseSeconds}s）
          </Tag>
        ) : simulator.active_pauses_count > 0 ? (
          <Tag color="orange">{simulator.active_pauses_count} 个会话暂停中</Tag>
        ) : (
          <Tag>{takeover}</Tag>
        )}
        <Tag color={policy.reply_badge_enabled ? "blue" : ""}>
          {policy.reply_badge_enabled
            ? "标签 · " + policy.reply_badge_text
            : "AI 标签已关闭"}
        </Tag>
      </section>
      <div className="split simulator-layout sim-page">
        <section className="card chat">
          <header>
            <h2>
              <MessagesSquare />
              模拟会话
            </h2>
            <Tabs
              tabs={["单聊", "群聊 @"]}
              current={type}
              onChange={(type) => {
                if (!busy) select({ type, persona });
              }}
            />
          </header>
          <div className="sim-controls row wrap">
            <label htmlFor="sim-peer">对话对象</label>
            <select
              id="sim-peer"
              value={persona}
              disabled={busy}
              onChange={(e) =>
                select({ type, persona: e.target.value as Persona })
              }
            >
              {Object.entries(personas).map(([key, item]) => (
                <option key={key} value={key}>
                  {item.label} · {item.name}
                </option>
              ))}
            </select>
            <button
              disabled={busy || older || !messages.length}
              onClick={() => act("clear")}
            >
              清空会话
            </button>
          </div>
          <div className="sim-filter-toolbar">
            <FilterScenarios
              disabled={busy}
              send={(text, preset) => {
                setTypes(preset);
                act("inbound", text, [], "", preset);
              }}
            />
            <div className="sim-type-fields">
              {(["sender_type", "message_type"] as const).map((key) => (
                <label key={key}>
                  {key === "sender_type" ? "发送者类型" : "消息类型"}
                  <select
                    name={key}
                    disabled={busy}
                    value={types[key]}
                    onChange={(e) =>
                      setTypes({ ...types, [key]: e.target.value })
                    }
                  >
                    {Object.entries(
                      key === "sender_type" ? senderLabels : messageLabels,
                    ).map(([value, label]) => (
                      <option key={value} value={value}>
                        {label}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
            </div>
          </div>
          {pause && (
            <div className="takeover-pause-banner row wrap" role="status">
              <b>{trigger} · 接管暂停中</b>
              <span className="tabular">剩余 {pauseSeconds} 秒</span>
              <button
                type="button"
                onClick={() => resume("simulator", refreshAll, id)}
              >
                解除暂停
              </button>
            </div>
          )}
          <div className="history" ref={box}>
            {messages.length > 0 && messages.length < history.total && (
              <button
                type="button"
                className="link"
                disabled={older}
                onClick={loadOlder}
              >
                加载更早消息（剩余 {history.total - messages.length} 条）
              </button>
            )}
            {!messages.length && (
              <Empty>
                <MessagesSquare size={34} />
                <b>开始{group ? "群聊 @" : "单聊"}联调</b>
                发出消息后，可继续追问或模拟真人介入。
              </Empty>
            )}
            {messages.map((m) =>
              m.role === "read" || m.role === "recall" ? (
                <p className="signal" key={m.seq}>
                  {m.role === "read"
                    ? m.takeover_result?.reason === "READ_IGNORED_BY_POLICY"
                      ? "本人已读 · 规则已忽略"
                      : "本人已读 · 已接管"
                    : "已撤回上一条消息"}{" "}
                  · {clock(m.time)}
                </p>
              ) : (
                <div
                  className={
                    "chatrow " + (m.role !== "inbound" ? "own " : "") + m.role
                  }
                  key={m.seq}
                >
                  <div className="tile">
                    {m.role === "assistant" ? <Bot /> : <UserRound />}
                  </div>
                  <div>
                    <small>
                      {m.role === "inbound"
                        ? m.sender_display_name || "对方"
                        : m.role === "reply"
                          ? "本人"
                          : [
                              m.agent_name || m.agent_id || "TwinForge",
                              m.model_used,
                            ]
                              .filter(Boolean)
                              .join(" · ")}{" "}
                      · {clock(m.time)}
                      {m.is_seed && " · 前文"}
                      {m.role === "inbound" &&
                        m.sender_type &&
                        m.sender_type !== "user" && (
                          <Tag color="purple">
                            {senderLabels[m.sender_type] || m.sender_type}
                          </Tag>
                        )}
                      {m.role === "inbound" &&
                        m.message_type &&
                        m.message_type !== "text" && (
                          <Tag color="blue">
                            {messageLabels[m.message_type] || m.message_type}
                          </Tag>
                        )}
                    </small>
                    <div className="bubble">
                      {m.role === "inbound" && group ? "@我 " : ""}
                      {m.recalled
                        ? "已撤回"
                        : m.media_action === "emotion"
                          ? "模拟 GIF · 开心回应"
                          : m.media_action === "forward_message"
                            ? "模拟转发 · " + (m.media_title || "原文件")
                            : m.text}
                      {!m.recalled && (
                        <AttachmentBadges items={m.attachments} />
                      )}
                    </div>
                    {m.role === "assistant" &&
                      !m.recalled &&
                      !!m.choices?.length &&
                      history.active_choices?.[m.choices[0].id] && (
                        <MaterialChoices
                          choices={m.choices}
                          disabled={busy || !!pending || !!pause || !binding.routable}
                          choose={(index, id) =>
                            act("inbound", index, [], "", { ...ordinary, choice_id: id })
                          }
                        />
                      )}
                    {!m.recalled &&
                      m.plugin_decisions?.map((item) => (
                        <DecisionLine key={item.plugin_id} item={item} />
                      ))}
                    {!m.recalled && m.plugin_delivery && (
                      <small>
                        插件投递 ·{" "}
                        {pluginReasons[m.plugin_delivery] || m.plugin_delivery}
                      </small>
                    )}
                    {m.takeover_result?.reason === "OWNER_TAKEOVER_PAUSED" && (
                      <small>接管暂停中 · 已跳过代回</small>
                    )}
                    {m.takeover_result?.reason.startsWith("FILTERED_") && (
                      <div
                        className="sim-decision skipped row wrap"
                        role="status"
                      >
                        <span>
                          已过滤拦截 ·{" "}
                          {reasons[m.takeover_result.reason] ||
                            m.takeover_result.reason}
                          {m.takeover_result.matched_value &&
                            "（命中：" + m.takeover_result.matched_value + "）"}
                        </span>
                        <button
                          className="link"
                          type="button"
                          onClick={() => view(m.trace_id)}
                        >
                          查看追踪
                        </button>
                      </div>
                    )}
                    {!m.is_seed &&
                      !m.takeover_result?.reason.startsWith("FILTERED_") &&
                      m.role === "inbound" &&
                      m.trace_id &&
                      !m.decision_summary && (
                        <button
                          type="button"
                          className="link"
                          onClick={() => view(m.trace_id)}
                        >
                          查看追踪
                        </button>
                      )}
                    {m.decision_summary &&
                      (m.role === "assistant" ||
                        m.decision_summary.action !== "reply") && (
                        <SimulatorDecision
                          summary={m.decision_summary}
                          view={() => view(m.trace_id)}
                        />
                      )}
                  </div>
                </div>
              ),
            )}
          </div>
          <div className="composer">
            <details className="sim-plugin">
              <summary>回复插件演练</summary>
              <div className="row wrap">
                <a href="#reply-plugins">配置插件</a>
                {["产品使用手册发我一下", "产品方案发我", "哈哈太棒了"].map(
                  (t) => (
                    <button
                      key={t}
                      disabled={busy}
                      onClick={() => act("inbound", t)}
                    >
                      {t}
                    </button>
                  ),
                )}
                <select
                  aria-label="模拟媒体投递"
                  value={outcome}
                  onChange={(e) => setOutcome(e.target.value)}
                >
                  <option value="SENT">媒体送达</option>
                  <option value="FAILED">媒体失败</option>
                  <option value="DELIVERY_UNKNOWN">投递未知</option>
                </select>
              </div>
            </details>
            <div className="row presets">
              {["星桥计划进展如何？", "周三谁参加评审？"].map((t) => (
                <button
                  disabled={busy}
                  key={t}
                  onClick={() => act("inbound", t)}
                >
                  {t}
                </button>
              ))}
            </div>
            <ImageComposer
              key={id}
              group={group}
              busy={busy}
              send={(content, files) => act("inbound", content, files)}
            />
          </div>
        </section>
        <div className="stack">
          <section className="card sim-seed">
            <header>
              <h2>
                <MessageSquareReply />
                铺垫本人前文
              </h2>
              <Tag color="blue">3 分钟前</Tag>
            </header>
            <div className="form">
              <textarea
                aria-label="本人前文"
                rows={3}
                maxLength={2000}
                value={seed}
                onChange={(e) => setSeed(e.target.value)}
              />
              <small>
                本人前文不触发接管。下方场景会自动加入示例前文并发送对方消息。复测前可先清空会话。
              </small>
              <button
                disabled={busy || !!pending || !seed.trim()}
                onClick={() => act("seed", "", [], seed)}
              >
                加入本人前文
              </button>
              <SimulatorScenarios
                disabled={busy || !!pending || !!pause}
                send={(text) => act("inbound", text, [], seedText, ordinary)}
              />
            </div>
          </section>
          <section className="card">
            <header>
              <h2>
                <Timer />
                静默窗口
              </h2>
              <Tag color="purple">{policy.silence_seconds} 秒</Tag>
            </header>
            <div className="form">
              <div className="timer">
                <span>
                  {pending
                    ? remaining > 0
                      ? "已合并 " + pending.count + " 条消息"
                      : "复检与生成中"
                    : "等待新消息"}
                </span>
                <strong>{pending ? remaining.toFixed(1) + " s" : "—"}</strong>
              </div>
              <p>
                发送消息后，按模拟器的静默时长倒计时。也可以在空闲时测试接管。
              </p>
              <p>
                {simulator.takeover_runtime.note} {takeover}。
              </p>
              <button type="button" className="link" onClick={openConfig}>
                调整模拟器规则
              </button>
              <div className="row wrap">
                <button
                  disabled={busy}
                  onClick={() => act("reply", "我来跟进，稍后同步进展。")}
                >
                  <MessageSquareReply />
                  模拟本人回复
                </button>
                <button disabled={busy} onClick={() => act("read")}>
                  <CheckCheck />
                  模拟本人已读
                </button>
                <button
                  disabled={busy || !pending}
                  onClick={() => act("recall")}
                >
                  <Undo2 />
                  撤回
                </button>
              </div>
            </div>
          </section>
        </div>
      </div>
      {configOpen && (
        <ConnectorConfigModal
          connector={simulator}
          agents={agents}
          editor={editor}
          refresh={refreshAll}
          onClose={() => setConfigOpen(false)}
        />
      )}
      {traceId && (
        <TraceModal
          traceId={traceId}
          onClose={() => view("")}
          onRated={reload}
        />
      )}
    </>
  );
}
