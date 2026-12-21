import { useState } from "react";
import {
  RefreshCw,
  Save,
  SlidersHorizontal,
  SquareTerminal,
} from "lucide-react";
import {
  api,
  Heading,
  Loading,
  Modal,
  names,
  notify,
  RevProps,
  Select,
  Tag,
  useData,
} from "./ui";

type Profile = {
  model: string;
  effort: string;
  max_turns: number;
  timeout_sec: number;
  transport: string;
};
type Routing = {
  primary: string;
  fallback: string | null;
  profiles: Record<string, Profile>;
};
type Manifest = {
  id: string;
  path: string | null;
  protocol: string;
  reason: string;
  version: string;
  template: boolean;
  available: boolean;
};
const defaults = {
  model: "",
  effort: "",
  max_turns: 25,
  timeout_sec: 45,
  transport: "auto",
};
export default function Agents({ rev }: RevProps) {
  const [data, load] = useData<{ items: Manifest[]; routing: Routing }>(
    "agents",
    rev,
  );
  const [draft, change] = useState<Routing>();
  const [edit, select] = useState("");
  const [busy, set] = useState(false);
  if (!data) return <Loading />;
  const { items } = data;
  const routing = draft || data.routing;
  const options = Object.fromEntries(items.map((a) => [a.id, names[a.id]]));
  const current = routing.profiles[edit] || defaults;
  async function submit(body?: Routing) {
    set(true);
    try {
      await api(body ? "agents" : "agents/probe", body ? "PUT" : "POST", body);
      if (body) {
        change(undefined);
        select("");
      }
      load();
      notify(body ? "Agent 底座配置已保存" : "已完成探测");
    } catch (e) {
      notify(e);
    } finally {
      set(false);
    }
  }
  return (
    <>
      <Heading
        title="Agent 底座"
        subtitle="配置主备 Agent 底座，探测本机可执行文件与协议。登录状态以实际调用为准。"
      >
        <button onClick={() => submit()} disabled={busy}>
          <RefreshCw className={busy ? "spin" : ""} />
          重新探测
        </button>
      </Heading>
      <section className="card routing">
        <label>
          默认底座
          <Select
            label="默认底座"
            value={routing.primary}
            choices={options}
            onChange={(v) => change({ ...routing, primary: v })}
          />
        </label>
        <span>→</span>
        <label>
          备用底座
          <Select
            label="备用底座"
            value={routing.fallback || ""}
            choices={{ "": "不启用", ...options }}
            onChange={(v) => change({ ...routing, fallback: v || null })}
          />
        </label>
        <button
          className="primary"
          disabled={!draft || busy}
          onClick={() => submit(routing)}
        >
          <Save />
          保存路由
        </button>
      </section>
      <section className="card">
        <header>
          <h2>可用性探测</h2>
          <Tag color="green">
            {items.filter((a) => a.available).length} / {items.length} 可用
          </Tag>
        </header>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                {[
                  "Agent 底座",
                  "探测状态",
                  "版本",
                  "执行协议",
                  "模型 / 思考档位",
                  "",
                ].map((t) => (
                  <th key={t}>{t}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {items.map((a) => (
                <tr key={a.id}>
                  <td>
                    <b>
                      <SquareTerminal size={16} /> {names[a.id]}
                    </b>
                    {a.id === routing.primary ? (
                      <Tag color="purple">默认</Tag>
                    ) : a.id === routing.fallback ? (
                      <Tag>备用</Tag>
                    ) : null}
                    <small>{a.path || (a.template ? "声明式模板" : "")}</small>
                  </td>
                  <td>
                    <Tag color={a.available ? "green" : ""}>
                      {a.available ? "可用" : a.reason}
                    </Tag>
                  </td>
                  <td>{a.version || "—"}</td>
                  <td>
                    <code>{a.protocol}</code>
                  </td>
                  <td>
                    {routing.profiles[a.id]?.model || "默认"} /{" "}
                    {routing.profiles[a.id]?.effort || "默认"}
                  </td>
                  <td>
                    {a.id !== "mock" && (
                      <button
                        aria-label={"配置 " + a.id}
                        className="link"
                        onClick={() => select(a.id)}
                      >
                        <SlidersHorizontal />
                        配置
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      {edit && (
        <Modal title={"配置 " + names[edit]} onClose={() => select("")}>
          <form
            className="form"
            onSubmit={(e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              const profile = {
                model: String(f.get("model")),
                effort: String(f.get("effort")),
                transport: String(f.get("transport") || "auto"),
                max_turns: Number(f.get("turns")),
                timeout_sec: Number(f.get("timeout")),
              };
              submit({
                ...routing,
                profiles: { ...routing.profiles, [edit]: profile },
              });
            }}
          >
            <label>
              模型
              <input
                name="model"
                defaultValue={current.model}
                placeholder="留空使用默认模型"
              />
            </label>
            <label>
              思考档位
              <input
                name="effort"
                defaultValue={current.effort}
                list="efforts"
                placeholder="留空使用默认档位"
              />
              <datalist id="efforts">
                {["none", "low", "medium", "high", "xhigh", "max"].map((x) => (
                  <option key={x}>{x}</option>
                ))}
              </datalist>
            </label>
            {edit === "agy" && (
              <label>
                运行方式
                <select name="transport" defaultValue={current.transport}>
                  <option value="auto">自动</option>
                  <option value="stream_json_daemon">常驻 Worker</option>
                  <option value="oneshot_exec">单次调用</option>
                </select>
              </label>
            )}
            <div className="pair">
              <label>
                重置轮次
                <input
                  name="turns"
                  required
                  type="number"
                  min="1"
                  max="500"
                  defaultValue={current.max_turns}
                />
              </label>
              <label>
                超时秒数
                <input
                  required
                  name="timeout"
                  type="number"
                  min="1"
                  max="600"
                  defaultValue={current.timeout_sec}
                />
              </label>
            </div>
            <button className="primary" disabled={busy}>
              保存配置
            </button>
          </form>
        </Modal>
      )}
    </>
  );
}
