import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  Bot,
  CheckCheck,
  MessageSquareReply,
  MessagesSquare,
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
  names,
  notify,
  type TakeoverPauseState,
  RevProps,
  Tabs,
  Tag,
  useData,
} from "./ui";

import CLIConnectorCard from "./CLIConnectorCard";
import ConnectorRuleCard, { resume, ruleSummary } from "./ConnectorRuleCard";
import { AgentIcon } from "./AgentIcon";
import {
  Attachment,
  AttachmentBadges,
  ImageComposer,
  imageInput,
} from "./ImageAttachments";

type History = {
  total: number;
  has_more: boolean;
  next_before_seq: number | null;
  items: {
    seq: number;
    conversation_id: string;
    role: string;
    text: string;
    time: number;
    trace_id: string;
    attachments?: Attachment[];
    agent_id?: string;
    agent_name?: string;
    model_used?: string;
    takeover_result?: { reason: string; pause_until_ms?: number };
  }[];
  pending: null | { count: number; deadline_ms: number; stage: string };
  takeover_pause: TakeoverPauseState | null;
  now_ms: number;
};

export default function Connectors({ rev, params }: RevProps) {
  const [agents] = useData<AgentList>("agents", rev);
  const [connectors, refresh] = useData<Connector[]>("connectors", rev);
  const editor = useBindingEditor(refresh);
  const simulator = connectors?.find((c) => c.id === "simulator");
  const binding = simulator?.binding;
  const [type, setType] = useState("单聊");
  const group = type === "群聊 @";
  const id = group ? "demo-group" : "demo-dm";
  const [history, reload] = useData<History>(
    "simulator/history?limit=40&conversation_id=" + id,
    rev,
  );
  const pending = history?.pending;
  const pause = history?.takeover_pause;
  const [now, tick] = useState(Date.now());
  const [busy, setBusy] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLElement>(null);
  const title = useRef<HTMLHeadingElement>(null);
  const focus = params?.get("focus");
  const handled = useRef(false);
  const ready = Boolean(history && connectors && agents && binding);
  useEffect(() => {
    if (focus !== "simulator") {
      handled.current = false;
      return;
    }
    if (!ready || handled.current) return;
    const frame = requestAnimationFrame(() => {
      handled.current = true;
      const node = panel.current;
      node?.scrollIntoView({
        block: "start",
        behavior: matchMedia("(prefers-reduced-motion: reduce)").matches
          ? "auto"
          : "smooth",
      });
      title.current?.focus({ preventScroll: true });
      node?.classList.add("focus-ring-pulse");
      window.setTimeout(() => node?.classList.remove("focus-ring-pulse"), 1200);
    });
    return () => cancelAnimationFrame(frame);
  }, [focus, ready]);

  const [messages, setMessages] = useState<History["items"]>([]);
  const [older, loadingOlder] = useState(false);
  const anchor = useRef<number | null>(null);
  const bottom = useRef(true);
  const current = useRef(id);
  useLayoutEffect(() => {
    current.current = id;
    setMessages([]);
    bottom.current = true;
  }, [id]);
  useLayoutEffect(() => {
    if (!history || history.items.some((item) => item.conversation_id !== id))
      return;
    const node = box.current;
    bottom.current =
      !node || node.scrollHeight - node.scrollTop - node.clientHeight < 50;
    setMessages((previous) => {
      const first = history.items[0]?.seq;
      const retained = previous.filter((item) => item.seq < first);
      return [...retained, ...history.items].slice(-history.total);
    });
  }, [id, history]);
  useLayoutEffect(() => {
    const node = box.current;
    if (!node) return;
    if (anchor.current != null)
      node.scrollTop = node.scrollHeight - anchor.current;
    else if (bottom.current) node.scrollTop = node.scrollHeight;
    anchor.current = null;
  }, [messages, ready]);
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
      if (current.current !== id || !box.current) return;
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
    if (!history || (!pending && !pause)) return;
    const start = Date.now();
    const timer = setInterval(
      () => tick(history.now_ms + Date.now() - start),
      120,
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
  async function act(action: string, content = "", files: File[] = []) {
    setBusy(true);
    try {
      const result = await api<{
        status: string;
        reason?: string;
        message?: string;
      }>("simulator/" + action, "POST", {
        conversation_id: id,
        conversation_type: group ? "group" : "dm",
        text: content,
        images: await Promise.all(files.map(imageInput)),
      });
      if (
        result.status === "skipped" &&
        (result.reason === "UNBOUND_CONNECTOR" ||
          result.reason === "BOUND_AGENT_NOT_RUNNING")
      ) {
        notify(new Error(result.message));
        refresh();
      }
      reload();
      return true;
    } catch (e) {
      notify(e);
      return false;
    } finally {
      setBusy(false);
    }
  }
  if (!history || !connectors || !agents || !binding || !simulator)
    return <Loading />;
  const remaining = pending
    ? Math.max(0, (pending.deadline_ms - now) / 1000)
    : 0;
  return (
    <>
      <Heading
        title="IM 连接器"
        subtitle="连接本机账号并指定代回 Agent，也可以用模拟器测试消息流转。"
      />
      <section className="cli-section" aria-label="官方 CLI 连接器（推荐）">
        <h2>官方 CLI 连接器</h2>
        <div className="pair cli-grid">
          {connectors.map(
            (c) =>
              c.cli && (
                <CLIConnectorCard
                  key={c.id}
                  connector={c}
                  status={c.cli}
                  refresh={refresh}
                />
              ),
          )}
        </div>
      </section>
      <section className="connector-rules" aria-label="IM 连接器独立配置">
        <h2>IM 连接器独立配置</h2>
        <p>
          每个连接器仅归属一个 Agent，切换后立即改绑。一个 Agent
          可以管理多个连接器。回复规则保存后生效。
        </p>
        <div className="connector-rule-grid">
          {["dingtalk", "feishu", "simulator"].map((cid) => {
            const c = connectors.find((item) => item.id === cid);
            return (
              c && (
                <ConnectorRuleCard
                  key={cid}
                  connector={c}
                  agents={agents.items}
                  editor={editor}
                  refresh={() => {
                    refresh();
                    reload();
                  }}
                />
              )
            );
          })}
        </div>
      </section>
      <div className="split simulator-layout">
        <section className="card chat" ref={panel} id="simulator-panel">
          <header>
            <h2 ref={title} tabIndex={-1}>
              <MessagesSquare />
              本地模拟器
            </h2>
            <Tabs tabs={["单聊", "群聊 @"]} current={type} onChange={setType} />
          </header>
          <div className="sim-route row wrap">
            {binding.agent_id && <AgentIcon agentId={binding.agent_id} />}
            {binding.routable && binding.agent_protocol ? (
              <Tag color="green">
                归属 · {binding.agent_name} ·{" "}
                {protocolLabel(binding.agent_protocol)} · 运行中
              </Tag>
            ) : binding.agent_id ? (
              <div className="host-note">
                归属 Agent（{binding.agent_name}）当前未启动，消息将暂停代回。{" "}
                <a className="link" href="#agents">
                  前往启动
                </a>
              </div>
            ) : (
              <div className="host-note">
                本地模拟器尚未绑定 Agent，消息不会被代回。{" "}
                <button
                  className="link"
                  onClick={() =>
                    document.getElementById("owner-simulator")?.focus()
                  }
                >
                  立即绑定
                </button>
              </div>
            )}
            <small>{ruleSummary(simulator)}</small>
          </div>
          {pause && (
            <div className="takeover-pause-banner row wrap" role="status">
              <b>
                {pause.trigger_mode === "owner_read" ? "本人已读" : "本人回复"}{" "}
                · 接管暂停中
              </b>
              <span>
                剩余{" "}
                {Math.max(0, Math.ceil((pause.pause_until_ms - now) / 1000))} 秒
              </span>
              <button
                onClick={() =>
                  resume(
                    "simulator",
                    () => {
                      reload();
                      refresh();
                    },
                    id,
                  )
                }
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
                        ? "小林"
                        : m.role === "reply"
                          ? "本人"
                          : [
                              m.agent_name || m.agent_id || "TwinForge",
                              m.model_used,
                            ]
                              .filter(Boolean)
                              .join(" · ")}{" "}
                      · {clock(m.time)}
                    </small>
                    <div className="bubble">
                      {m.role === "inbound" && group ? "@我 " : ""}
                      {m.text}
                      <AttachmentBadges items={m.attachments} />
                    </div>
                    {m.takeover_result?.reason === "OWNER_TAKEOVER_PAUSED" && (
                      <small>接管暂停中 · 已跳过代回</small>
                    )}
                  </div>
                </div>
              ),
            )}
          </div>
          <div className="composer">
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
          <section className="card">
            <header>
              <h2>
                <Timer />
                静默窗口
              </h2>
              <Tag color="purple">
                {simulator.reply_policy.silence_seconds} 秒
              </Tag>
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
                {simulator.takeover_runtime.note}{" "}
                {simulator.reply_policy.pause_on_owner_takeover
                  ? "接管后暂停 " +
                    simulator.reply_policy.takeover_pause_seconds +
                    " 秒。"
                  : "接管仅取消当前批次。"}
              </p>
              <a
                className="link"
                href="#connectors"
                onClick={(e) => {
                  e.preventDefault();
                  document.getElementById("rules-simulator")?.scrollIntoView();
                }}
              >
                调整模拟器规则
              </a>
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
      {editor.modal}
    </>
  );
}
