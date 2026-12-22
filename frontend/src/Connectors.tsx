import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  Bot,
  CheckCheck,
  ChevronDown,
  MessageSquareReply,
  MessagesSquare,
  Radio,
  Timer,
  Undo2,
  UserRound,
} from "lucide-react";
import {
  AgentList,
  ProtocolTag,
  statusLabels,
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
  type ReplyBadgeConfig,
  RevProps,
  Tabs,
  Tag,
  useData,
} from "./ui";

import CLIConnectorCard from "./CLIConnectorCard";
import ReplyBadgeCard from "./ReplyBadgeCard";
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
  }[];
  pending: null | { count: number; deadline_ms: number; stage: string };
  now_ms: number;
};

function OwnerRow({
  connector: c,
  agents,
  save,
  busy,
}: {
  connector: Connector;
  agents: AgentList["items"];
  save: ReturnType<typeof useBindingEditor>["save"];
  busy: boolean;
}) {
  const b = c.binding;
  const [choice, setChoice] = useState(b.agent_id || "");
  return (
    <div className="owner-row">
      <div className="row">
        <b>{names[c.id]}</b>
        <Tag color={c.available ? "green" : ""}>
          {c.available ? "就绪" : c.config.enabled ? "待配置" : "未启用"}
        </Tag>
      </div>
      <div className="row wrap owner-state">
        {b.agent_status && b.agent_protocol ? (
          <>
            <Tag
              color={
                b.routable
                  ? "green"
                  : b.agent_status === "error"
                    ? "red"
                    : "purple"
              }
            >
              {b.agent_name} ·{" "}
              {b.agent_status === "linked_stopped"
                ? "已停止"
                : statusLabels[b.agent_status]}
            </Tag>
            <ProtocolTag protocol={b.agent_protocol} />
          </>
        ) : (
          <Tag>未绑定</Tag>
        )}
        <small>{b.routable ? "可路由" : "暂停代回"}</small>
      </div>
      <div className="row wrap owner-edit">
        <select
          aria-label={names[c.id] + "归属 Agent"}
          id={"owner-" + c.id}
          value={choice}
          onChange={(e) => setChoice(e.target.value)}
        >
          <option value="">未绑定</option>
          {agents
            .filter((a) => a.linked)
            .map((a) => (
              <option key={a.id} value={a.id}>
                {a.display_name}
              </option>
            ))}
        </select>
        <button
          disabled={busy || choice === (b.agent_id || "")}
          onClick={() => save(c.id, choice)}
        >
          保存归属
        </button>
        {b.agent_id && (
          <button
            className="link"
            disabled={busy}
            onClick={() => save(c.id, "")}
          >
            解绑
          </button>
        )}
      </div>
      <details>
        <summary>
          查看配置
          <ChevronDown size={15} />
        </summary>
        <pre>{JSON.stringify(c.config, null, 2)}</pre>
      </details>
    </div>
  );
}

export default function Connectors({ rev, params }: RevProps) {
  const [agents] = useData<AgentList>("agents", rev);
  const [connectors, refresh] = useData<Connector[]>("connectors", rev);
  const [badge, refreshBadge] = useData<ReplyBadgeConfig>(
    "orchestration/reply-badge",
    rev,
  );
  const editor = useBindingEditor(refresh);
  const binding = connectors?.find((c) => c.id === "simulator")?.binding;
  const [type, setType] = useState("单聊");
  const group = type === "群聊 @";
  const id = group ? "demo-group" : "demo-dm";
  const [history, reload] = useData<History>(
    "simulator/history?limit=40&conversation_id=" + id,
    rev,
  );
  const pending = history?.pending;
  const [duration, adjust] = useState(5);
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
    if (!pending) return;
    const start = Date.now();
    const timer = setInterval(
      () => tick(history.now_ms + Date.now() - start),
      120,
    );
    const poll = setInterval(reload, 1100);
    return () => {
      clearInterval(timer);
      clearInterval(poll);
    };
  }, [history, pending, reload]);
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
        silence_sec: duration,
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
  if (!history || !connectors || !agents || !binding) return <Loading />;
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
      <div className="split">
        <section className="card chat" ref={panel} id="simulator-panel">
          <header>
            <h2 ref={title} tabIndex={-1}>
              <MessagesSquare />
              本地模拟器
            </h2>
            <Tabs tabs={["单聊", "群聊 @"]} current={type} onChange={setType} />
          </header>
          <div className="sim-route">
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
          </div>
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
                  {m.role === "read" ? "本人已读" : "已撤回上一条消息"} ·{" "}
                  {clock(m.time)}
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
                          : "TwinForge"}{" "}
                      · {clock(m.time)}
                    </small>
                    <div className="bubble">
                      {m.role === "inbound" && group ? "@我 " : ""}
                      {m.text}
                      <AttachmentBadges items={m.attachments} />
                    </div>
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
              <Tag color="purple">{duration} 秒</Tag>
            </header>
            <div className="form">
              <input
                type="range"
                min="2"
                max="10"
                aria-label="静默秒数"
                value={duration}
                onChange={(e) => adjust(+e.target.value)}
              />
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
              <p>新消息会重置倒计时。点击下方操作可中止本次代回。</p>
              <div className="row wrap">
                <button
                  disabled={busy || !pending}
                  onClick={() => act("reply", "我来跟进，稍后同步进展。")}
                >
                  <MessageSquareReply />
                  真人手回
                </button>
                <button disabled={busy || !pending} onClick={() => act("read")}>
                  <CheckCheck />
                  本人已读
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
          {badge && <ReplyBadgeCard config={badge} refresh={refreshBadge} />}
          <section className="card">
            <header>
              <h2>
                <Radio />
                平台连接
              </h2>
            </header>
            <p className="owner-help">
              每个连接器只能归属一个 Agent。一个 Agent 可以管理多个连接器。
            </p>
            {connectors.map((c) => (
              <OwnerRow
                key={c.id + "-" + c.binding.agent_id}
                connector={c}
                agents={agents.items}
                save={editor.save}
                busy={editor.busy}
              />
            ))}
            <p className="footnote">
              归属与 CLI 连接保存后立即生效。Webhook 和长连接参数在工作区
              workspace.yaml 中配置，重启服务后生效。
            </p>
          </section>
        </div>
      </div>
      {editor.modal}
    </>
  );
}
