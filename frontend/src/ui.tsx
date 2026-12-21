import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Check, ChevronDown, CircleAlert, LoaderCircle, X } from "lucide-react";

export const workspace = () => localStorage.getItem("tf.workspace") || "";
export function url(path: string) {
  const u = new URL(path, location.origin);
  if (workspace()) u.searchParams.set("workspace", workspace());
  return u;
}
export async function api<T = unknown>(
  path: string,
  method = "GET",
  data?: unknown,
): Promise<T> {
  const res = await fetch(url("/api/" + path), {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  const body = await res.json();
  if (!res.ok) throw Error(body.detail || "请求失败");
  return body;
}
export function useData<T>(path: string, rev = 0) {
  const [data, setData] = useState<T>();
  const [tick, refresh] = useState(0);
  const load = useCallback(() => refresh((x) => x + 1), []);
  useEffect(() => {
    let live = true;
    api<T>(path)
      .then((x) => {
        if (live) setData(x);
      })
      .catch(notify);
    return () => {
      live = false;
    };
  }, [path, rev, tick]);
  return [data, load] as const;
}
export type RevProps = { rev: number };
export type Health = {
  workspace_id: string;
  display_name: string;
  pending: number;
  primary: string;
  counts: Record<string, number>;
  graph: { entities: number; relationships: number; warnings: string[] };
  vault_path: string;
};
export type Connector = {
  id: string;
  available: boolean;
  config: Record<string, string | boolean | number>;
  capabilities: Record<string, boolean>;
};
export const names: Record<string, string> = {
  simulator: "本地模拟器",
  dingtalk: "钉钉",
  feishu: "飞书",
  mock: "Mock",
  agy: "agy",
  "claude-code": "Claude Code",
  codex: "Codex",
  opencode: "OpenCode",
  hermes: "Hermes",
  dsh: "dsh",
  codebuddy: "CodeBuddy",
  qoder: "Qoder",
};
export const clock = (ms: number) =>
  new Date(ms).toLocaleTimeString("zh-CN", { hour12: false });
export const query = (s: string) => encodeURIComponent(s);
export const targets = Object.keys(names).slice(4);
export function notify(message: unknown) {
  window.dispatchEvent(
    new CustomEvent("notice", {
      detail: {
        error: message instanceof Error,
        message: message instanceof Error ? message.message : String(message),
      },
    }),
  );
}
export function Toast() {
  const [msg, set] = useState<{ error: boolean; message: string }>();
  useEffect(() => {
    let timer: number;
    function show(e: Event) {
      set((e as CustomEvent).detail);
      clearTimeout(timer);
      timer = window.setTimeout(() => set(undefined), 3800);
    }
    window.addEventListener("notice", show);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("notice", show);
    };
  }, []);
  return msg ? (
    <div role="status" className={"toast " + (msg.error ? "error" : "")}>
      {msg.error ? <CircleAlert /> : <Check />}
      {msg.message}
    </div>
  ) : null;
}
export function Heading({
  title,
  subtitle,
  children,
}: {
  title: string;
  subtitle: string;
  children?: ReactNode;
}) {
  return (
    <div className="heading">
      <div>
        <h1>{title}</h1>
        <p>{subtitle}</p>
      </div>
      <div className="row">{children}</div>
    </div>
  );
}
export function Loading() {
  return (
    <div className="empty">
      <LoaderCircle className="spin" />
      加载中
    </div>
  );
}
export function Select({
  value,
  onChange,
  choices,
  label,
}: {
  value: string;
  onChange: (s: string) => void;
  choices: Record<string, string>;
  label: string;
}) {
  return (
    <div className="select">
      <select
        aria-label={label}
        value={value}
        onChange={(e) => onChange(e.target.value)}
      >
        {Object.entries(choices).map(([v, n]) => (
          <option key={v} value={v}>
            {n}
          </option>
        ))}
      </select>
      <ChevronDown size={14} />
    </div>
  );
}
export function Modal({
  title,
  children,
  onClose,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
}) {
  useEffect(() => {
    const fn = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", fn);
    return () => window.removeEventListener("keydown", fn);
  }, [onClose]);
  return (
    <div className="overlay" onClick={onClose}>
      <section
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className="card modal"
        onClick={(e) => e.stopPropagation()}
      >
        <header>
          <h2>{title}</h2>
          <button aria-label="关闭" className="ghost icon" onClick={onClose}>
            <X />
          </button>
        </header>
        {children}
      </section>
    </div>
  );
}
export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}
export function Tag({
  children,
  color = "",
}: {
  children: ReactNode;
  color?: string;
}) {
  return <span className={"tag " + color}>{children}</span>;
}
export function Tabs({
  tabs,
  current,
  onChange,
}: {
  tabs: string[];
  current: string;
  onChange: (tab: string) => void;
}) {
  return (
    <div className="tabs">
      {tabs.map((t) => (
        <button
          type="button"
          key={t}
          className={t === current ? "chosen" : ""}
          onClick={() => onChange(t)}
        >
          {t}
        </button>
      ))}
    </div>
  );
}
