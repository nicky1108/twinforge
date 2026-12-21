import { useEffect, useRef, useState } from "react";
import {
  Bot,
  CheckCheck,
  ChevronDown,
  MessageSquareReply,
  MessagesSquare,
  Radio,
  Send,
  Timer,
  Undo2,
  UserRound,
} from "lucide-react";
import {
  api,
  clock,
  Connector,
  Empty,
  Heading,
  Loading,
  names,
  notify,
  RevProps,
  Tabs,
  Tag,
  useData,
} from "./ui";

type History = {
  items: { role: string; text: string; time: number; trace_id: string }[];
  pending: null | { count: number; deadline_ms: number; stage: string };
  now_ms: number;
};

export default function Connectors({ rev }: RevProps) {
  const [connectors] = useData<Connector[]>("connectors", rev);
  const [type, setType] = useState("单聊");
  const group = type === "群聊 @";
  const id = group ? "demo-group" : "demo-dm";
  const [history, reload] = useData<History>(
    "simulator/history?conversation_id=" + id,
    rev,
  );
  const pending = history?.pending;
  const [text, setText] = useState("");
  const [duration, adjust] = useState(5);
  const [now, tick] = useState(Date.now());
  const [busy, setBusy] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [history]);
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
  async function act(action: string, content = "") {
    setBusy(true);
    try {
      await api("simulator/" + action, "POST", {
        conversation_id: id,
        conversation_type: group ? "group" : "dm",
        text: content,
        silence_sec: duration,
      });
      if (action === "inbound") setText("");
      reload();
    } catch (e) {
      notify(e);
    } finally {
      setBusy(false);
    }
  }
  if (!history || !connectors) return <Loading />;
  const remaining = pending
    ? Math.max(0, (pending.deadline_ms - now) / 1000)
    : 0;
  return (
    <>
      <Heading
        title="IM 连接器"
        subtitle="在本地模拟消息与真人介入，或检查已配置的平台。"
      />
      <div className="split">
        <section className="card chat">
          <header>
            <h2>
              <MessagesSquare />
              本地模拟器
            </h2>
            <Tabs tabs={["单聊", "群聊 @"]} current={type} onChange={setType} />
          </header>
          <div className="history" ref={box}>
            {!history.items.length && (
              <Empty>
                <MessagesSquare size={34} />
                <b>开始{group ? "群聊 @" : "单聊"}联调</b>
                发出消息后，可继续追问或模拟真人介入。
              </Empty>
            )}
            {history.items.map((m) =>
              m.role === "read" || m.role === "recall" ? (
                <p className="signal" key={m.trace_id}>
                  {m.role === "read" ? "本人已读" : "已撤回上一条消息"} ·{" "}
                  {clock(m.time)}
                </p>
              ) : (
                <div
                  className={
                    "chatrow " + (m.role !== "inbound" ? "own " : "") + m.role
                  }
                  key={m.trace_id + m.role}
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
            <form
              className="row"
              onSubmit={(e) => {
                e.preventDefault();
                act("inbound", text);
              }}
            >
              <input
                value={text}
                onChange={(e) => setText(e.target.value)}
                placeholder={
                  group ? "输入群聊消息，将自动 @ 我" : "输入消息或连续追问…"
                }
                maxLength={4000}
              />
              <button disabled={!text.trim() || busy} className="primary">
                <Send size={15} />
                发送
              </button>
            </form>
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
          <section className="card">
            <header>
              <h2>
                <Radio />
                平台连接
              </h2>
            </header>
            {connectors.map((c) => (
              <details key={c.id}>
                <summary>
                  {names[c.id]}
                  <Tag color={c.available ? "green" : ""}>
                    {c.available
                      ? "就绪"
                      : c.config.enabled
                        ? "待配置"
                        : "未启用"}
                  </Tag>
                  <ChevronDown size={15} />
                </summary>
                <pre>{JSON.stringify(c.config, null, 2)}</pre>
              </details>
            ))}
            <p className="footnote">
              在工作区 workspace.yaml 中配置，重启服务后生效。
            </p>
          </section>
        </div>
      </div>
    </>
  );
}
