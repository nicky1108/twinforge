import { useEffect, useRef, useState } from "react";
import {
  Bot,
  ChevronRight,
  Clock3,
  Copy,
  CornerUpRight,
  Inbox,
  MessagesSquare,
  Network,
  Play,
  Radio,
  Send,
  Server,
  ThumbsDown,
  ThumbsUp,
  Timer,
  UserRoundCheck,
} from "lucide-react";
import {
  RunningAgent,
  runningAgents,
  type ConnectorReplyPolicy,
  type MessageFilterMatch,
  type TraceContextMeta,
  type GraphRetrievalMeta,
  type ContextDecisionMeta,
  protocolLabel,
  api,
  clock,
  Connector,
  Empty,
  Heading,
  Health,
  Loading,
  Modal,
  names,
  notify,
  RevProps,
  Tag,
  useData,
} from "./ui";

import { AgentIcon } from "./AgentIcon";
import { ruleSummary } from "./ConnectorRuleCard";
import { MediaSummary } from "./ImageAttachments";

import Pagination, { PageData } from "./Pagination";
type Row = {
  latest_outcome: string;
  latest_reason_code: string;
  model_used: string;
  latency_ms: number;
  reply_preview: string;
  media_meta_json?: string | null;
  id: number;
  trace_id: string;
  created_at_ms: number;
  batch_id?: string;
  event_kind: string;
  connector_id: string;
  conv_type: string;
  stage: string;
  outcome: string;
  reason_code: string;
  delivery_status: string;
  agent_profile: string;
  agent_id?: string;
  meta_json?: string;
  rule_meta_json?: string;
  rating: string;
};
const statuses: Record<string, string> = {
  QUEUED: "静默中",
  MERGED: "已合并",
  PROCEED: "生成中",
  SENT: "已代回",
  ABORTED_BEFORE_SEND: "发送前取消",
  ABORTED_HUMAN_TAKEOVER: "真人介入",
  ABORTED_RECALLED: "撤回取消",
  SKIPPED: "已跳过",
  SIGNAL: "已接收",
  FAILED: "处理失败",
  DELIVERY_UNKNOWN: "投递未知",
  message_received: "收到消息",
  message_recalled: "撤回消息",
  read_receipt: "已读回执",
  thumbs_up: "有帮助",
  needs_improvement: "需改进",
  edited: "已修改",
};
export const reasons: Record<string, string> = {
  CONTEXT_CLOSED_ACK: "语境已闭环确认（无需回复）",
  CONTEXT_PLEASANTRY_CLOSING: "纯礼节收尾（无需回复）",
  CONTEXT_OWNER_HANDLED: "本人前文已处理（无需重复回复）",
  CONTEXT_GROUP_NO_NEED: "群聊语境无需补充",
  CONTEXT_INFO_ONLY: "纯信息同步（无需回复）",
  CONTEXT_NO_REPLY: "结合上下文判断无需回复",
  CLICHE_SUPPRESSED_NO_REPLY: "已拦截客服套话并跳过回复",
  SENSITIVE_HR_TOPIC: "敏感人事话题，固定婉拒",
  SIMULATOR_CLEARED: "模拟会话已清空",
  MEDIA_PARTIAL: "部分图片读取失败（已降级处理）",
  MEDIA_DEGRADED: "图片未能读取（已降级礼貌回复）",
  UNBOUND_CONNECTOR: "连接器未绑定 Agent",
  BOUND_AGENT_NOT_RUNNING: "绑定 Agent 未启动",
  MA_ACTION_REQUIRED: "千问办公 MA 请求人工确认（未自动外发）",
  MA_CONTENT_BLOCKED: "千问办公 MA 内容安全撤回（已中止外发）",
  AGENT_CANCELLED: "Agent 已取消推理",
  CONNECTOR_DISCONNECTED: "通道已断开或切换账号",
  ROUTE_CHANGED: "生成期间连接器归属已变更",
  OWNER_TAKEOVER_PAUSED: "本人接管暂停中",
  READ_IGNORED_BY_POLICY: "已按回复规则忽略已读",
  OWNER_REPLIED: "真人已回复",
  READ_STATUS_TRUE: "真人已读",
  RECALLED: "原消息撤回",
  WINDOW_STARTED: "开始静默",
  WINDOW_RESET: "重置静默",
  FOLLOW_UP: "合并至追问",
  MEDIA_UNAVAILABLE: "未配置媒体处理",
  MEDIA_FAILED: "媒体处理失败",
  SHUTDOWN: "服务停止",
  SENSITIVE_REPLY: "疑似敏感内容",
  LOOP_BREAKER: "连续代回已达上限",
  BLOCKED_SENDER: "发送人受限",
  BLOCKED_CONVERSATION: "会话受限",
  WORK_HOURS_OFF: "非工作时段",
  DELIVERY_UNKNOWN: "投递未知",
  AGENT_DECLINED: "底座放弃回复",
  PREFETCH_FAILED: "上下文检索失败",
  UNSUPPORTED_TYPE: "不支持的消息类型",
  NO_TAKEOVER: "静默到期",
  AUTO_REPLY: "自动代回",
  AGENT_FAILED: "底座调用失败",
  CHECK_FAILED: "复检失败",
  OFFICIAL_ACCOUNT: "官方账号",
  FILTERED_BOT_OR_DIGITAL_EMPLOYEE: "机器人或数字员工",
  FILTERED_SYSTEM_OR_FUNCTIONAL: "系统、工作通知或功能消息",
  FILTERED_ASSISTANT_ACCOUNT: "助手类账号",
  FILTERED_CUSTOM_SENDER: "发送者关键词",
  FILTERED_CUSTOM_MESSAGE_TYPE: "自定义消息类型",
  FILTERED_CUSTOM_TEXT: "内容关键词",
  NOT_DIRECTED: "未定向提及",
  SELF_LOOP: "防循环",
  COOLDOWN: "冷却中",
};
const stages: Record<string, string> = {
  decision: "语境决策",
  route: "消息路由",
  inbound: "入站检查",
  media: "媒体预处理",
  silence: "静默期",
  silence_expire: "静默复检",
  pre_send: "发送终检",
  generate: "生成回复",
};
const tabs = {
  events: "实时事件",
  decisions: "决策记录",
  outbound: "外发记录",
  feedback: "反馈",
};
type Tab = keyof typeof tabs;
type AuditPage = PageData<Row> & { tab: Tab };
type TraceDetail = Record<Tab, Row[]> & {
  event?: Row;
  summary: {
    conversation_context?: TraceContextMeta | null;
    graph_retrieval?: GraphRetrievalMeta | null;
    context_decision?: ContextDecisionMeta | null;
    agent_id?: string;
    model_used?: string;
    applied_rule?: Partial<ConnectorReplyPolicy> & {
      bound_agent_id?: string | null;
      message_filter_match?: MessageFilterMatch;
      effective_takeover_mode?: string;
      degraded?: boolean;
      trigger_mode?: string;
      pause_until_ms?: number;
      running_agent_ids?: string[];
    };
    connector_id: string;
    conv_type: string;
    latest_status: string;
    ratable_outbound_id: number | null;
    can_rate: boolean;
    current_rating: string | null;
  };
};

function Status({ value }: { value: string }) {
  const color = /SENT|thumbs_up/.test(value)
    ? "green"
    : /FAIL|UNKNOWN/.test(value)
      ? "red"
      : /ABORT|SKIP|needs_improvement/.test(value)
        ? "orange"
        : "purple";
  return <Tag color={color}>{statuses[value] || value || "已接收"}</Tag>;
}

function conversation(type: string) {
  return type === "group" ? "群聊" : type === "dm" ? "单聊" : "—";
}

export function TraceRule({ summary }: { summary: TraceDetail["summary"] }) {
  const rule = summary.applied_rule;
  const match = rule?.message_filter_match;
  const agent = summary.agent_id;
  const mode = rule?.effective_takeover_mode;
  const bound = rule?.bound_agent_id;
  const reassigned = bound !== undefined && (bound ?? null) !== (agent ?? null);
  return (
    <section className="trace-rule-grid">
      <h2>路由与命中规则</h2>
      <span>连接器</span>
      <b>{names[summary.connector_id] || summary.connector_id}</b>
      <span>
        {reassigned
          ? "原路由 Agent"
          : summary.model_used
            ? "处理 Agent"
            : "归属 Agent"}
      </span>
      <b>{agent ? names[agent] || agent : "未绑定"}</b>
      {reassigned && (
        <>
          <span>决策时归属</span>
          <b>{bound ? names[bound] || bound : "未绑定"}</b>
        </>
      )}
      <span>处理模型</span>
      <b>{summary.model_used || "—"}</b>
      {match && (
        <div className="trace-filter-match">
          <b>
            消息过滤拦截 · {reasons[match.reason_code] || match.reason_code}
          </b>
          <div>
            <span>命中规则</span> <code>{match.matched_rule}</code>
          </div>
          <div>
            <span>命中值</span> {match.matched_value}
          </div>
          <div>
            <span>发送者 / 消息类型</span> {match.sender_type} /{" "}
            {match.message_type}
          </div>
        </div>
      )}
      {rule?.silence_seconds != null && (
        <>
          <span>静默时长</span>
          <b>{rule.silence_seconds} 秒</b>
          <span>接管方式</span>
          <b>
            {rule.takeover_detection_mode === "owner_read"
              ? "本人已读"
              : "本人回复"}
            {rule.degraded &&
              (mode === "owner_read_polling_fallback"
                ? "（降级 · 未读列表辅助检测）"
                : "（降级 · 按本人回复）")}
          </b>
          <span>接管暂停</span>
          <b>
            {rule.pause_on_owner_takeover
              ? rule.takeover_pause_seconds + " 秒"
              : "关闭"}
            {rule.pause_until_ms ? " · 至 " + clock(rule.pause_until_ms) : ""}
          </b>
          <span>AI 分身标签</span>
          <b>{rule.reply_badge_enabled ? rule.reply_badge_text : "已隐藏"}</b>
        </>
      )}
    </section>
  );
}

const contextSources = {
  "remote+local_cache": "远端 + 缓存",
  remote: "远端",
  local_cache: "本地缓存",
  simulator: "模拟器",
  none: "无历史",
};
const roleNames = { self: "本人", other: "对方", assistant: "AI 分身" };
export const tierNames: Record<string, string> = {
  familiar_peer: "熟人同事",
  superior: "上级",
  external_client: "外部客户",
  internal_general: "内部协同",
};
const layerNames: Record<string, string> = {
  hot: "档案",
  sender_fact: "联系人事实",
  graph: "图谱",
  knowledge: "本地知识",
};
const styleSources: Record<string, string> = {
  profile: "图谱档案",
  owner: "中心人物页",
  external_style: "风格文件",
  external_habits: "习惯文件",
  vault_style: "图谱风格页",
};
const signalNames: Record<string, string> = {
  sensitive_hr: "敏感人事",
  has_images: "图片",
  question: "明确提问",
  action_request: "待办请求",
  schedule_change: "日程协调",
  pending_follow_up: "进度追问",
  cold_start_substantive: "新话题",
};
const contextStates: Record<string, string> = {
  closed_ack: "确认收尾",
  open_question: "待解答的问题",
  action_request: "请求协助",
  schedule_change: "日程变更",
  follow_up_pending: "待跟进事项",
  casual_chat: "日常交流",
};
function duration(seconds: number) {
  if (seconds >= 3600) return Math.floor(seconds / 3600) + " 小时";
  if (seconds >= 60) return Math.floor(seconds / 60) + " 分钟";
  return (seconds || 0) + " 秒";
}

export function TraceContextSummary({
  summary,
}: {
  summary: TraceDetail["summary"];
}) {
  const {
    conversation_context: context,
    graph_retrieval: graph,
    context_decision: decision,
  } = summary;
  const content = graph?.content_signals;
  const style = graph?.style_signals;
  if (!context && !content && !style && !decision) return null;
  const reply = decision?.action === "reply";
  return (
    <>
      {decision && (
        <section className="trace-context">
          <div className="row wrap">
            <h2>语境决策</h2>
            <Tag color={reply ? "green" : "orange"}>
              {reply
                ? "发送回复"
                : decision.action === "no_reply"
                  ? "无需回复"
                  : "放弃回复"}
            </Tag>
            {decision.no_reply_overridden && (
              <Tag color="blue">防误跳过保护已触发</Tag>
            )}
            {decision.cliche_guard_triggered && (
              <Tag color="orange">客服套话守卫已触发</Tag>
            )}
          </div>
          <div>
            {reasons[decision.reason_code] || "语境判断"} ·{" "}
            <code>{decision.reason_code}</code>
          </div>
          {contextStates[decision.context_state] && (
            <small>模型判断 · {contextStates[decision.context_state]}</small>
          )}
          {!!decision.must_reply_signals?.length && (
            <small>
              需要回复的信号 ·{" "}
              {decision.must_reply_signals
                .map((s) => signalNames[s] || "其他")
                .join("、")}
            </small>
          )}
        </section>
      )}
      {context && (
        <section className="trace-context">
          <div className="row wrap">
            <h2>会话上下文</h2>
            <Tag color="blue">{contextSources[context.source] || "无历史"}</Tag>
            {context.degraded && (
              <Tag color="orange">
                已降级 ·{" "}
                {context.degrade_reason === "REMOTE_TIMEOUT"
                  ? "历史查询超时"
                  : "历史查询失败"}
              </Tag>
            )}
          </div>
          <div>
            历史 {context.history_count} 条 · 本批 {context.current_batch_count}{" "}
            条 · 跨度 {duration(context.time_span_sec)}
            {context.has_recent_owner_message &&
            context.last_owner_message_age_sec != null
              ? " · 含本人 " +
                duration(context.last_owner_message_age_sec) +
                "前消息"
              : " · 无本人近期消息"}
          </div>
          <ol className="trace-turns">
            {context.preview?.map((turn, i) => (
              <li key={i} className={turn.is_current_batch ? "current" : ""}>
                {roleNames[turn.role]} · {turn.relative_time} ·{" "}
                {turn.char_count} 字
                {turn.kind?.includes("image")
                  ? " · 图片"
                  : turn.kind === "voice"
                    ? " · 语音"
                    : ""}
                {turn.is_current_batch && " · 本批"}
              </li>
            ))}
          </ol>
        </section>
      )}
      {(content || style) && (
        <section className="trace-context">
          <h2>图谱双轨检索</h2>
          <div className="trace-tracks">
            {content && (
              <div>
                <b>内容信号</b>
                <p>
                  {content.entity_count} 个实体 · {content.relation_count}{" "}
                  条关系
                </p>
                <p>
                  {content.sender_matched ? "命中发送人" : "未命中发送人"}
                  {content.sender_match_method === "normalized" &&
                    "（去除备注）"}
                  {content.sender_match_method === "sender_id" &&
                    "（账号别名）"}
                  {" · "}
                  {content.history_expanded ? "已结合历史扩展" : "仅当前消息"}
                </p>
                <small>
                  {Object.entries(content.layer_counts ?? {})
                    .map(
                      ([key, count]) =>
                        (layerNames[key] || "其他") + " " + count,
                    )
                    .join(" · ") || "无内容命中"}
                </small>
              </div>
            )}
            {style && (
              <div>
                <b>风格信号</b>
                <p>
                  {tierNames[style.relation_tier] || "通用语气"}
                  {style.relation_label && " · " + style.relation_label} ·{" "}
                  {style.scene}
                </p>
                <p>{style.tone_strategy}</p>
                <small>
                  本人风格 ·{" "}
                  {style.owner_style_sources
                    ?.map((s) => styleSources[s])
                    .filter(Boolean)
                    .join("、") || "默认策略"}
                </small>
              </div>
            )}
          </div>
        </section>
      )}
    </>
  );
}

export function TraceModal({
  traceId,
  onClose,
  onRated,
}: {
  traceId: string;
  onClose: () => void;
  onRated: () => void;
}) {
  const [trace, setTrace] = useState<TraceDetail>();
  const [error, setError] = useState("");
  const [tick, retry] = useState(0);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let live = true;
    setError("");
    setTrace(undefined);
    api<TraceDetail>("traces/" + encodeURIComponent(traceId))
      .then((data) => {
        if (live) setTrace(data);
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [traceId, tick]);
  async function rate(rating: string) {
    if (!trace || busy) return;
    setBusy(true);
    try {
      const saved = await api<Row>("feedback", "POST", {
        outbound_id: trace.summary.ratable_outbound_id,
        rating,
      });
      const feedback = [
        ...trace.feedback.filter((row) => row.id !== saved.id),
        saved,
      ].sort((a, b) => a.id - b.id);
      setTrace({
        ...trace,
        feedback,
        summary: { ...trace.summary, current_rating: saved.rating },
      });
      notify("已记录反馈");
      onRated();
    } catch (e) {
      notify(e);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal title="事件追踪" onClose={onClose}>
      {error ? (
        <div className="form">
          <div className="host-note failure" role="alert">
            {error}
          </div>
          <button onClick={() => retry((t) => t + 1)}>重试</button>
        </div>
      ) : !trace ? (
        <Loading />
      ) : (
        <div className="form trace-detail">
          <button
            className="copy"
            onClick={() =>
              navigator.clipboard
                .writeText(traceId)
                .then(() => notify("已复制追踪 ID"))
                .catch(notify)
            }
          >
            <Copy size={15} />
            {traceId}
          </button>
          <div className="row wrap">
            <Tag>{names[trace.summary.connector_id] || "—"}</Tag>
            <Tag>{conversation(trace.summary.conv_type)}</Tag>
            <Status value={trace.summary.latest_status} />
          </div>
          <TraceRule summary={trace.summary} />
          <TraceContextSummary summary={trace.summary} />
          {trace.events.map((e) => (
            <MediaSummary key={e.id} json={e.media_meta_json} />
          ))}
          {trace.decisions.map((d) => (
            <div className="row wrap" key={d.id}>
              <Clock3 size={16} />
              <time>{clock(d.created_at_ms)}</time>
              <b>{stages[d.stage] || d.stage}</b>
              <Status value={d.outcome} />
              <span>{reasons[d.reason_code] || d.reason_code}</span>
            </div>
          ))}
          {trace.outbound.map((o) => (
            <div className="host-note" key={o.id}>
              <div className="row wrap">
                <b>
                  {names[o.agent_id || o.agent_profile] ||
                    o.agent_id ||
                    o.agent_profile}
                </b>
                {o.model_used}
                <Status value={o.delivery_status} />
              </div>
              <small>
                {o.latency_ms} ms · {o.reply_preview}
              </small>
            </div>
          ))}
          {trace.summary.can_rate && (
            <div className="row wrap">
              回复反馈
              <button
                aria-disabled={busy}
                aria-pressed={trace.summary.current_rating === "thumbs_up"}
                onClick={() => rate("thumbs_up")}
              >
                <ThumbsUp size={14} />
                有帮助
              </button>
              <button
                aria-disabled={busy}
                aria-pressed={
                  trace.summary.current_rating === "needs_improvement"
                }
                onClick={() => rate("needs_improvement")}
              >
                <ThumbsDown size={14} />
                需改进
              </button>
            </div>
          )}
          <details>
            <summary>查看脱敏原始记录</summary>
            <pre>{JSON.stringify(trace, null, 2)}</pre>
          </details>
        </div>
      )}
    </Modal>
  );
}

function imageBadge(json?: string | null) {
  if (!json) return null;
  try {
    const { items } = JSON.parse(json);
    if (Array.isArray(items) && items.length)
      return (
        <Tag
          color={
            items.some((i) =>
              ["failed", "unsupported", "skipped_limit"].includes(i.status),
            )
              ? "orange"
              : "blue"
          }
        >
          图片 ×{items.length}
        </Tag>
      );
  } catch {
    /* Older events may lack structured attachment metadata. */
  }
  return null;
}

export function AuditRows({
  rows,
  tab,
  view,
}: {
  rows: Row[];
  tab: Tab;
  view: (traceId: string) => void;
}) {
  const items = rows.map((r) => {
    const status =
      r.latest_outcome ||
      r.outcome ||
      r.rating ||
      r.delivery_status ||
      "SIGNAL";
    const reason = r.latest_reason_code || r.reason_code;
    const label =
      tab === "events"
        ? (reason?.startsWith("CONTEXT_") ||
          reason === "CLICHE_SUPPRESSED_NO_REPLY"
            ? reasons[reason]
            : statuses[r.event_kind]) || r.event_kind
        : tab === "decisions"
          ? reasons[reason] || reason
          : names[r.agent_id || r.agent_profile] ||
            r.agent_id ||
            r.agent_profile ||
            "回复反馈";
    const agent = r.agent_id && (names[r.agent_id] || r.agent_id);
    const title =
      agent && (tab === "events" || tab === "decisions")
        ? label + " · " + agent
        : label;
    return {
      r,
      status,
      label: title,
      reason: reasons[reason] || reason,
      source: names[r.connector_id] || r.connector_id || "—",
      type: conversation(r.conv_type),
      badge: imageBadge(r.media_meta_json),
    };
  });
  return (
    <>
      <div className="audit-table-wrap">
        <table>
          <thead>
            <tr>
              {["时间", "连接器", "会话", "事件与决策", "结果", ""].map((t) => (
                <th key={t}>{t}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {items.map(({ r, status, label, source, type, badge }) => (
              <tr
                key={r.id}
                tabIndex={0}
                onClick={(e) => {
                  e.currentTarget.focus({ preventScroll: true });
                  view(r.trace_id);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    view(r.trace_id);
                  }
                }}
              >
                <td>
                  <time>{clock(r.created_at_ms)}</time>
                </td>
                <td>{source}</td>
                <td>{type}</td>
                <td>
                  <span className="audit-title">
                    <span title={label}>{label}</span>
                    {badge}
                  </span>
                </td>
                <td>
                  <Status value={status} />
                </td>
                <td>
                  <button
                    tabIndex={-1}
                    aria-label="查看追踪"
                    className="ghost icon"
                  >
                    <ChevronRight size={15} />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <ul className="audit-cards">
        {items.map(({ r, status, label, reason, source, type, badge }) => (
          <li key={r.id}>
            <button
              type="button"
              className="audit-card-row"
              onClick={() => view(r.trace_id)}
            >
              <span className="audit-card-top">
                <span className="audit-title">
                  <span>{label}</span>
                  {badge}
                </span>
                <Status value={status} />
                <ChevronRight size={15} />
              </span>
              <span className="audit-card-meta">
                <time>{clock(r.created_at_ms)}</time> · {source} · {type}
                {/FAIL|SKIP|ABORT/.test(status) && <span>{reason}</span>}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </>
  );
}

function AuditLog({ rev, counts }: { rev: number; counts: Health["counts"] }) {
  const [tab, setTab] = useState<Tab>("events");
  const [page, changePage] = useState(1);
  const [pageSize, resize] = useState(() => {
    const n =
      typeof sessionStorage === "undefined"
        ? 20
        : Number(sessionStorage.getItem("tf.audit.pageSize"));
    return [20, 50, 100].includes(n) ? n : 20;
  });
  const [trace, view] = useState("");
  const panel = useRef<HTMLElement>(null);
  const [result, reload, error] = useData<AuditPage>(
    `audit?tab=${tab}&page=${page}&page_size=${pageSize}`,
    page === 1 ? rev : 0,
  );
  const data =
    result?.tab === tab && result.page === page && result.page_size === pageSize
      ? result
      : undefined;
  const delta = page > 1 && data ? (counts[tab] || 0) - data.total : 0;
  function jump(next: number) {
    changePage(next);
    if ((panel.current?.getBoundingClientRect().top || 0) < 0)
      panel.current?.scrollIntoView({ block: "start" });
  }
  async function send() {
    try {
      const result = await api<{ message?: string }>(
        "simulator/inbound",
        "POST",
        { text: "星桥计划的原型评审有哪些结论？" },
      );
      notify(result.message ? new Error(result.message) : "已发送到本地模拟器");
      if (page === 1) reload();
    } catch (e) {
      notify(e);
    }
  }
  return (
    <section className="card audit" ref={panel}>
      <header className="tabbar">
        {(Object.keys(tabs) as Tab[]).map((k) => (
          <button
            key={k}
            className={tab === k ? "selected" : ""}
            aria-pressed={tab === k}
            onClick={() => {
              setTab(k);
              changePage(1);
            }}
          >
            {tabs[k]}
          </button>
        ))}
        <button
          className="link"
          onClick={send}
          aria-label="发送测试消息"
          title="发送测试消息"
        >
          <Send size={16} />
          <span>发送测试消息</span>
        </button>
      </header>
      {delta > 0 && (
        <div className="new-records" role="status">
          有 {delta} 条新记录
          <button className="link" onClick={() => jump(1)}>
            回到第 1 页
          </button>
        </div>
      )}
      {!data && error ? (
        <Empty>
          <span role="alert">{error}</span>
          <button onClick={reload}>重试</button>
        </Empty>
      ) : !data ? (
        <Loading />
      ) : !data.items.length ? (
        <Empty>
          <span className="radar">
            <Radio />
          </span>
          <b>{tab === "events" ? "正在等待新事件" : "暂无" + tabs[tab]}</b>
          {tab === "events"
            ? "发送一条测试消息，查看完整代回过程"
            : "收到相关记录后会在此显示"}
        </Empty>
      ) : (
        <AuditRows rows={data.items} tab={tab} view={view} />
      )}
      {data && (
        <Pagination
          total={data.total}
          page={page}
          pageSize={pageSize}
          totalPages={data.total_pages}
          onPageChange={jump}
          onPageSizeChange={(size) => {
            resize(size);
            sessionStorage.setItem("tf.audit.pageSize", String(size));
          }}
        />
      )}
      {trace && (
        <TraceModal
          traceId={trace}
          onClose={() => view("")}
          onRated={() => {
            if (page === 1) reload();
          }}
        />
      )}
    </section>
  );
}
const steps = [
  [MessagesSquare, "消息接入", "IM 连接器", "blue"],
  [Timer, "静默等待", "真人介入检测", "purple"],
  [Bot, "生成回复", "Agent 底座", "indigo"],
  [Send, "安全外发", "发送前复检", "green"],
] as const;
function Pipeline({ health }: { health: Health }) {
  const running = runningAgents(health);
  const generation =
    running
      .map(
        (a) => a.display_name + " · " + protocolLabel(a.protocol, a.cli_mode),
      )
      .join("、") || "未启动 Agent";
  const [expanded, setExpanded] = useState<boolean>();
  const open = expanded ?? health.counts.events === 0;
  return (
    <section className="card pipeline pipeline-collapse">
      <header>
        <h2>自动代回流程</h2>
        <small>
          {health.pending ? health.pending + " 个会话等待中" : "空闲"} ·
          当前底座 {running.map((a) => a.display_name).join("、") || "未启动"}
        </small>
        <button
          className="link"
          aria-expanded={open}
          onClick={() => setExpanded(!open)}
        >
          {open ? "收起流程图" : "展开流程图"}
        </button>
      </header>
      {open && (
        <div className="flow">
          {steps.map(([Icon, title, desc, color], i) => (
            <div
              className={
                "node " + color + (i === 1 && health.pending ? " working" : "")
              }
              key={title}
            >
              <div className="block">
                <div />
                <div />
                <div />
                <Icon size={33} strokeWidth={1.8} />
              </div>
              {i !== 3 && (
                <span className="circuit">
                  <ChevronRight size={15} />
                </span>
              )}
              <b>{title}</b>
              <small title={i === 2 ? generation : undefined}>
                {i === 1 && health.pending
                  ? health.pending + " 个会话等待中"
                  : i === 2
                    ? generation
                    : desc}
              </small>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

export default function Dashboard({ rev }: RevProps) {
  const [health] = useData<Health>("health", rev);
  const [connectors] = useData<Connector[]>("connectors", rev);
  if (!health || !connectors) return <Loading />;
  return <Overview health={health} connectors={connectors} rev={rev} />;
}

export function Overview({
  health,
  connectors,
  rev,
}: {
  health: Health;
  connectors: Connector[];
  rev: number;
}) {
  const stats = [
    [Inbox, "累计接收", health.counts.events, "blue", "全部已记录事件"],
    [Timer, "当前等待", health.pending, "purple", "实时等待会话数"],
    [
      CornerUpRight,
      "累计代回",
      health.counts.sent,
      "green",
      health.counts.no_reply
        ? "另有 " + health.counts.no_reply + " 次无需回复"
        : "已成功发出回复",
    ],
    [
      UserRoundCheck,
      "累计取消",
      health.counts.aborted,
      "orange",
      "含介入与撤回",
    ],
  ] as const;
  const running = runningAgents(health);
  const routes = health.managed_connectors;
  const summary =
    routes.filter((c) => c.routable).length + "/" + routes.length + " 可路由";
  return (
    <>
      <Heading
        title="运行总览"
        subtitle="实时查看消息流转、代回决策与服务状态。"
      >
        <a className="button primary" href="#simulator">
          <Play fill="currentColor" size={15} />
          打开模拟器
        </a>
      </Heading>
      <div className="stats">
        {stats.map(([Icon, title, value, color, detail]) => (
          <div className={"card stat " + color} key={title}>
            <div>
              <span title={detail}>
                {title}
                <small>{detail}</small>
              </span>
              <strong>{value.toLocaleString()}</strong>
            </div>
            <div className="tile">
              <Icon />
            </div>
          </div>
        ))}
      </div>
      <div className="mobile-ops-summary card">
        <span className={"dot" + (running.length ? "" : " off")} />
        <b>
          {running.map((a) => a.display_name).join("、") || "未启动 Agent"}
        </b>{" "}
        · {summary}
        <a className="link" href="#agents">
          管理
          <ChevronRight size={14} />
        </a>
      </div>
      <div className="overview-main">
        <AuditLog counts={health.counts} rev={rev} />
        <section className="card ops-rail">
          <header>
            <h2>
              <Bot />
              托管 Agent ({running.length})
            </h2>
            <a className="link" href="#agents">
              {running.length ? "管理底座" : "前往启动"}
              <ChevronRight size={14} />
            </a>
          </header>
          <div className="ops-agent">
            {running.length ? (
              running.map((a) => (
                <div className="ops-instance" key={a.id}>
                  <RunningAgent agent={a} icon={<AgentIcon agentId={a.id} />} />
                  <small>
                    {a.bound_connectors.map((cid) => names[cid]).join("、") ||
                      "未绑定连接器"}
                  </small>
                </div>
              ))
            ) : (
              <Tag color="orange">未启动 Agent，代回已暂停</Tag>
            )}
          </div>
          <header>
            <a href="#connectors">
              <h2>
                连接器与路由归属
                <ChevronRight size={15} />
              </h2>
            </a>
            <small>{summary}</small>
          </header>
          {routes.map((c) => {
            const channel = connectors.find(
              (item) => item.id === c.connector_id,
            );
            const available = channel?.available ?? false;
            const enabled =
              channel?.config.enabled || c.connector_id === "simulator";
            return (
              <div key={c.connector_id} className="ops-route">
                <div>
                  <b>{names[c.connector_id]}</b>
                  {c.agent_name && <small>{c.agent_name}</small>}
                </div>
                <Tag color={available ? "green" : enabled ? "orange" : ""}>
                  {available ? "已就绪" : enabled ? "已断开" : "未配置"}
                </Tag>
                <Tag
                  color={
                    c.routable
                      ? "green"
                      : c.agent_id
                        ? c.agent_status === "error"
                          ? "red"
                          : "orange"
                        : ""
                  }
                >
                  {c.routable
                    ? "可路由"
                    : c.agent_id
                      ? c.agent_status === "error"
                        ? "异常"
                        : "未启动"
                      : "未绑定"}
                </Tag>
                {channel?.reply_policy && (
                  <small className="ops-rule">
                    {ruleSummary(channel)}
                    {channel.active_pauses_count > 0 && (
                      <Tag color="orange">
                        接管暂停中 · {channel.active_pauses_count}
                      </Tag>
                    )}
                  </small>
                )}
              </div>
            );
          })}
          <div className="service">
            <Server size={17} />
            守护进程<Tag color="green">运行中</Tag>
          </div>
          <a className="service" href="#context">
            <Network size={17} />
            图谱索引<strong>{health.graph.entities} 个实体</strong>
            <ChevronRight size={14} />
          </a>
        </section>
      </div>
      <Pipeline health={health} />
    </>
  );
}
