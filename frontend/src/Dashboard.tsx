import { useState } from "react";
import {
  ArrowRight,
  Bot,
  Cable,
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
  ShieldCheck,
  ThumbsDown,
  ThumbsUp,
  Timer,
  UserRoundCheck,
} from "lucide-react";
import {
  ProtocolTag,
  RunningAgent,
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

import { MediaSummary } from "./ImageAttachments";

type Row = {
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
  rating: string;
};
type Audit = {
  events: Row[];
  decisions: Row[];
  outbound: Row[];
  feedback: Row[];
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
  MEDIA_PARTIAL: "部分图片读取失败（已降级处理）",
  MEDIA_DEGRADED: "图片未能读取（已降级礼貌回复）",
  UNBOUND_CONNECTOR: "连接器未绑定 Agent",
  BOUND_AGENT_NOT_RUNNING: "绑定 Agent 未启动",
  MA_ACTION_REQUIRED: "千问办公 MA 请求人工确认（未自动外发）",
  MA_CONTENT_BLOCKED: "千问办公 MA 内容安全撤回（已中止外发）",
  AGENT_CANCELLED: "Agent 已取消推理",
  CONNECTOR_DISCONNECTED: "通道已断开或切换账号",
  ROUTE_CHANGED: "生成期间连接器归属已变更",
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
  NOT_DIRECTED: "未定向提及",
  SELF_LOOP: "防循环",
  COOLDOWN: "冷却中",
};
const stages: Record<string, string> = {
  route: "消息路由",
  inbound: "入站检查",
  media: "媒体预处理",
  silence: "静默期",
  silence_expire: "静默复检",
  pre_send: "发送终检",
  generate: "生成回复",
};
function AuditLog({ data, refresh }: { data: Audit; refresh: () => void }) {
  const tabs = {
    events: "实时事件",
    decisions: "决策记录",
    outbound: "外发记录",
    feedback: "反馈",
  };
  const [tab, set] = useState<keyof Audit>("events");
  const [row, view] = useState<Row>();
  const rows = data[tab];
  const send = async () => {
    try {
      const result = await api<{ message?: string }>(
        "simulator/inbound",
        "POST",
        {
          text: "星桥计划的原型评审有哪些结论？",
        },
      );
      notify(result.message ? new Error(result.message) : "已发送到本地模拟器");
      refresh();
    } catch (e) {
      notify(e);
    }
  };
  const batch =
    row?.batch_id ||
    data.decisions.find((decision) => decision.trace_id === row?.trace_id)
      ?.batch_id;
  const linked = data.outbound.find(
    (item) =>
      (item.trace_id === row?.trace_id || (batch && item.batch_id === batch)) &&
      item.delivery_status === "SENT",
  );
  async function rate(rating: string) {
    try {
      await api("feedback", "POST", { outbound_id: linked?.id, rating });
      notify("已记录反馈");
      refresh();
      view(undefined);
    } catch (e) {
      notify(e);
    }
  }
  return (
    <section className="card audit">
      <header className="tabbar">
        {Object.entries(tabs).map(([k, label]) => (
          <button
            key={k}
            className={tab === k ? "selected" : ""}
            onClick={() => set(k as keyof Audit)}
          >
            {label}
          </button>
        ))}
        <button className="link" onClick={send}>
          <Send size={14} />
          发送测试消息
        </button>
      </header>
      {!rows.length ? (
        <Empty>
          <span className="radar">
            <Radio />
          </span>
          <b>{tab === "events" ? "正在等待新事件" : "暂无" + tabs[tab]}</b>
          <span>
            {tab === "events"
              ? "发送一条测试消息，查看完整代回过程"
              : "收到相关记录后会在此显示"}
          </span>
        </Empty>
      ) : (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                {[
                  "时间",
                  "连接器",
                  "会话",
                  "事件与决策",
                  "状态",
                  "追踪 ID",
                  "",
                ].map((t) => (
                  <th key={t}>{t}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const ev = data.events.find((e) => e.trace_id === r.trace_id);
                const dec =
                  tab === "events"
                    ? data.decisions.find((d) => d.trace_id === r.trace_id)
                    : r;
                const status =
                  dec?.outcome || r.delivery_status || r.rating || "RECEIVED";
                return (
                  <tr key={r.id} onClick={() => view(r)}>
                    <td>{clock(r.created_at_ms)}</td>
                    <td>{names[ev?.connector_id || ""] || "—"}</td>
                    <td>
                      {ev ? (ev.conv_type === "group" ? "群聊" : "单聊") : "—"}
                    </td>
                    <td>
                      {tab === "events"
                        ? statuses[r.event_kind]
                        : tab === "decisions"
                          ? reasons[r.reason_code] || r.reason_code
                          : names[r.agent_profile] || "回复反馈"}
                      {tab === "events" && <MediaSummary json={r.media_meta_json} />}
                    </td>
                    <td>
                      <Tag
                        color={
                          status === "SENT"
                            ? "green"
                            : /FAIL|UNKNOWN/.test(status)
                              ? "red"
                              : /ABORT|SKIP/.test(status)
                                ? "orange"
                                : "purple"
                        }
                      >
                        {statuses[status] || "已接收"}
                      </Tag>
                    </td>
                    <td>
                      <code>{r.trace_id.slice(0, 10)}</code>
                    </td>
                    <td>
                      <button aria-label="查看追踪" className="ghost icon">
                        <ChevronRight size={15} />
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {row && (
        <Modal title="事件追踪" onClose={() => view(undefined)}>
          <div className="form">
            <button
              className="copy"
              onClick={() =>
                navigator.clipboard
                  .writeText(row.trace_id)
                  .then(() => notify("已复制追踪 ID"))
                  .catch(notify)
              }
            >
              <Copy size={15} />
              {row.trace_id}
            </button>
            <MediaSummary json={data.events.find((e) => e.trace_id === row.trace_id)?.media_meta_json} />
            {data.decisions
              .filter(
                (d) =>
                  d.trace_id === row.trace_id ||
                  (batch && d.batch_id === batch),
              )
              .reverse()
              .map((d) => (
                <div key={d.id} className="row wrap">
                  <Clock3 size={16} />
                  {clock(d.created_at_ms)}
                  <b>{stages[d.stage]}</b>
                  <Tag>{reasons[d.reason_code] || d.reason_code}</Tag>
                </div>
              ))}
            {linked && (
              <div className="row">
                回复反馈
                <button onClick={() => rate("thumbs_up")}>
                  <ThumbsUp size={14} />
                  有帮助
                </button>
                <button onClick={() => rate("needs_improvement")}>
                  <ThumbsDown size={14} />
                  需改进
                </button>
              </div>
            )}
            <pre>{JSON.stringify(row, null, 2)}</pre>
          </div>
        </Modal>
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
  const a = health.active_agent;
  const generation = a
    ? a.display_name + " · " + protocolLabel(a.protocol, a.cli_mode)
    : "未启动 Agent";
  return (
    <section className="card pipeline">
      <header>
        <h2>自动代回流程</h2>
        <a className="link" href="#connectors">
          前往模拟器
          <ArrowRight size={15} />
        </a>
      </header>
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
    </section>
  );
}

export default function Dashboard({ rev }: RevProps) {
  const [health] = useData<Health>("health", rev);
  const [audit, reload] = useData<Audit>("audit", rev);
  const [connectors] = useData<Connector[]>("connectors", rev);
  if (!health || !audit || !connectors) return <Loading />;
  const stats = [
    [Inbox, "接收事件", health.counts.events, "blue"],
    [Timer, "静默等待", health.pending, "purple"],
    [CornerUpRight, "自动代回", health.counts.sent, "green"],
    [UserRoundCheck, "介入取消", health.counts.aborted, "orange"],
  ] as const;
  const active = health.active_agent;
  const services = [
    [Server, "守护进程", "运行中", ""],
    [
      Cable,
      "IM 连接器",
      connectors.filter((c) => c.available).length +
        " / " +
        connectors.length +
        " 已就绪",
      "connectors",
    ],
    [Bot, "Agent 底座", active?.display_name || "未启动", "agents"],
    [Network, "图谱索引", health.graph.entities + " 个实体", "context"],
  ] as const;
  return (
    <>
      <Heading
        title="运行总览"
        subtitle="实时查看消息流转、代回决策与服务状态。"
      >
        <a className="button primary" href="#connectors">
          <Play fill="currentColor" size={15} />
          打开模拟器
        </a>
      </Heading>
      <div className="stats">
        {stats.map(([Icon, title, value, color]) => (
          <div className={"card stat " + color} key={title}>
            <div>
              <span>{title}</span>
              <strong>{value.toLocaleString()}</strong>
            </div>
            <div className="tile">
              <Icon />
            </div>
          </div>
        ))}
      </div>
      <div className="dashgrid">
        <Pipeline health={health} />
        <section className="card services">
          <header>
            <h2>服务状态</h2>
            <ShieldCheck size={19} />
          </header>
          {services.map(([Icon, title, value, link]) => (
            <a
              key={title}
              href={link ? "#" + link : undefined}
              className="service"
            >
              <Icon size={17} />
              {title}
              {link === "agents" ? (
                active ? (
                  <strong className="service-agent">
                    {value} <ProtocolTag protocol={active.protocol} />
                  </strong>
                ) : (
                  <Tag color="orange">未启动</Tag>
                )
              ) : link ? (
                <strong>{value}</strong>
              ) : (
                <Tag color="green">
                  <span className="dot" />
                  {value}
                </Tag>
              )}
              {link && <ChevronRight size={14} />}
            </a>
          ))}
        </section>
      </div>
      <section className="card host-overview">
        <div>
          <a className="row" href="#agents">
            <h2>托管 Agent</h2>
            <ChevronRight size={16} />
          </a>
          {active ? (
            <RunningAgent agent={active} />
          ) : (
            <p>
              暂无运行中的 Agent，代回已暂停。{" "}
              <a href="#agents" className="link">
                前往启动
              </a>
            </p>
          )}
        </div>
        <div>
          <a className="row" href="#connectors">
            <h2>连接器归属</h2>
            <ChevronRight size={16} />
          </a>
          {health.managed_connectors.map((c) => (
            <div key={c.connector_id} className="row owner-line">
              {names[c.connector_id]}
              <ArrowRight size={14} />
              <b>{c.agent_name || "未绑定"}</b>
              <Tag color={c.routable ? "green" : c.agent_id ? "orange" : ""}>
                {c.routable ? "可路由" : c.agent_id ? "未启动" : "未绑定"}
              </Tag>
            </div>
          ))}
        </div>
      </section>
      <AuditLog data={audit} refresh={reload} />
    </>
  );
}
