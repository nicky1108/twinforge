import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Activity,
  BotMessageSquare,
  Box,
  Check,
  ChevronRight,
  ChevronsUpDown,
  Database,
  FlaskConical,
  LayoutDashboard,
  Menu,
  MessagesSquare,
  Network,
  PanelLeft,
  Plus,
  Puzzle,
  Radio,
  RefreshCw,
  Server,
  X,
} from "lucide-react";
import {
  api,
  parseHash,
  Health,
  trapFocus,
  Modal,
  notify,
  Toast,
  url,
  useData,
  workspace,
} from "./ui";
import Dashboard from "./Dashboard";
import Connectors from "./Connectors";
import Simulator from "./Simulator";
import Agents from "./Agents";
import Graph from "./Graph";
import Knowledge from "./Knowledge";
import ReplyPlugins from "./ReplyPlugins";
import "./style.css";
import "./agents/extensions.css";

const navigation = [
  {
    id: "overview",
    name: "运行总览",
    Icon: LayoutDashboard,
    Page: Dashboard,
    group: "工作台",
  },
  {
    id: "connectors",
    name: "IM 连接器",
    Icon: MessagesSquare,
    Page: Connectors,
    group: "工作台",
  },
  {
    id: "simulator",
    name: "消息模拟器",
    Icon: FlaskConical,
    Page: Simulator,
    group: "工作台",
  },
  {
    id: "agents",
    name: "Agent 底座",
    Icon: BotMessageSquare,
    Page: Agents,
    group: "工作台",
  },
  {
    id: "context",
    name: "个人图谱",
    Icon: Network,
    Page: Graph,
    group: "上下文与扩展",
  },
  {
    id: "knowledge",
    name: "知识源",
    Icon: Database,
    Page: Knowledge,
    group: "上下文与扩展",
  },
  {
    id: "reply-plugins",
    name: "回复插件",
    Icon: Puzzle,
    Page: ReplyPlugins,
    group: "上下文与扩展",
  },
] as const;
function useEvents() {
  const [connected, set] = useState(false);
  const [rev, update] = useState(0);
  useEffect(() => {
    let live = true,
      socket: WebSocket,
      timer: number,
      tick: number;
    function connect() {
      const endpoint = url("/ws/events");
      endpoint.protocol = location.protocol === "https:" ? "wss:" : "ws:";
      socket = new WebSocket(endpoint);
      socket.onopen = () => set(true);
      socket.onmessage = () => {
        clearTimeout(tick);
        tick = window.setTimeout(() => update((i) => i + 1), 90);
      };
      socket.onclose = () => {
        set(false);
        if (live) timer = window.setTimeout(connect, 2500);
      };
    }
    connect();
    return () => {
      live = false;
      clearTimeout(timer);
      clearTimeout(tick);
      socket.close();
    };
  }, []);
  return { connected, rev, refresh: () => update((i) => i + 1) };
}

function Workspaces() {
  const [list] = useData<{
    default: string;
    items: { id: string; name: string }[];
  }>("workspaces");
  const [open, toggle] = useState(false);
  const [create, show] = useState(false);
  const current = workspace() || list?.default;
  function choose(id: string) {
    localStorage.setItem("tf.workspace", id);
    location.reload();
  }
  useEffect(() => {
    if (list && !list.items.find((w) => w.id === current)) choose(list.default);
  }, [list, current]);
  const selected = list?.items.find((w) => w.id === current);
  return (
    <div className="workspaces">
      <button
        className="switcher"
        aria-expanded={open}
        onClick={() => toggle(!open)}
      >
        <span className="tile">
          <Box size={19} />
        </span>
        <span>{selected?.name || "工作区"}</span>
        <ChevronsUpDown size={15} />
      </button>
      {open && (
        <div className="dropdown card">
          {list?.items.map((w) => (
            <button key={w.id} onClick={() => choose(w.id)}>
              {w.name}
              {w.id === current && <Check size={14} />}
            </button>
          ))}
          <button
            onClick={() => {
              show(true);
            }}
          >
            <Plus size={15} />
            新建工作区
          </button>
        </div>
      )}
      {create && (
        <Modal title="新建工作区" onClose={() => show(false)}>
          <form
            className="form"
            onSubmit={async (e) => {
              e.preventDefault();
              const values = Object.fromEntries(new FormData(e.currentTarget));
              if (!values.vault_path) delete values.vault_path;
              try {
                await api("workspaces", "POST", values);
                choose(String(values.workspace_id));
              } catch (err) {
                notify(err);
              }
            }}
          >
            <label>
              名称
              <input required name="display_name" placeholder="个人工作区" />
            </label>
            <label>
              标识
              <input
                required
                pattern="[a-zA-Z0-9][a-zA-Z0-9_\-]{0,63}"
                name="workspace_id"
                placeholder="personal"
              />
            </label>
            <label>
              本地图谱目录
              <input name="vault_path" placeholder="留空使用示例图谱" />
            </label>
            <div className="modal-sticky-actions">
              <button className="primary">创建并切换</button>
            </div>
          </form>
        </Modal>
      )}
    </div>
  );
}

function App() {
  const [{ route, params }, change] = useState(() => parseHash());
  const menuBtnRef = useRef<HTMLButtonElement>(null);
  const asideRef = useRef<HTMLElement>(null);
  const mainRef = useRef<HTMLElement>(null);
  const navigating = useRef(false);
  const [menu, toggle] = useState(false);
  const [compact, collapse] = useState(false);
  const [rotating, setSpin] = useState(false);
  const { connected, rev, refresh } = useEvents();
  const [health] = useData<Pick<Health, "version">>("health");
  useLayoutEffect(() => {
    if (!menu) return;
    const main = mainRef.current!;
    navigating.current = false;
    asideRef.current
      ?.querySelector<HTMLElement>('[aria-label="关闭菜单"]')
      ?.focus();
    main.inert = true;
    main.setAttribute("aria-hidden", "true");
    const mq = matchMedia("(max-width: 960px)");
    const resized = () => {
      if (!mq.matches) toggle(false);
    };
    mq.addEventListener("change", resized);
    return () => {
      mq.removeEventListener("change", resized);
      main.inert = false;
      main.removeAttribute("aria-hidden");
      if (!navigating.current)
        menuBtnRef.current?.focus({ preventScroll: true });
    };
  }, [menu]);
  useEffect(() => {
    function onHash() {
      const next = parseHash();
      navigating.current = true;
      change(next);
      toggle(false);
      if (next.route === "simulator" || !next.params.get("focus"))
        window.scrollTo(0, 0);
    }
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  useLayoutEffect(() => {
    if (
      route === "agents" &&
      (location.hash === "#registry" || location.hash.startsWith("#registry?"))
    ) {
      history.replaceState(
        history.state,
        "",
        "#agents" + (params.size ? "?" + params : ""),
      );
    }
    if (route === "simulator" && location.hash.startsWith("#connectors?")) {
      const query = new URLSearchParams(params);
      query.delete("focus");
      history.replaceState(
        history.state,
        "",
        "#simulator" + (query.size ? "?" + query : ""),
      );
    }
  }, [route, params]);
  const {
    id: key,
    name: label,
    Page,
  } = navigation.find((n) => n.id === route) || navigation[0];
  return (
    <div
      className={
        "shell " + (compact ? "compact " : "") + (menu ? "menu-open" : "")
      }
    >
      <Toast />
      {menu && <div className="shade" onClick={() => toggle(false)} />}
      <aside
        ref={asideRef}
        onKeyDown={(e) => {
          if (!menu || document.querySelector("dialog[open]")) return;
          if (e.key === "Escape") {
            e.preventDefault();
            toggle(false);
          } else trapFocus(e.currentTarget, e);
        }}
      >
        <div className="brand">
          <img src="/mark.svg" width="34" alt="" />
          TwinForge
          <button
            className="mobile icon ghost"
            aria-label="关闭菜单"
            onClick={() => toggle(false)}
          >
            <X />
          </button>
        </div>
        <Workspaces />
        <nav>
          {navigation.map(({ id, name, Icon, group }, i) => (
            <div key={id}>
              {(i === 0 || group !== navigation[i - 1].group) && (
                <small>{group}</small>
              )}
              <a
                href={"#" + id}
                aria-current={id === key ? "page" : undefined}
                className={id === key ? "active" : ""}
                onClick={() => {
                  navigating.current = true;
                  toggle(false);
                  if (location.hash === "#" + id) window.scrollTo(0, 0);
                }}
              >
                <Icon />
                {name}
              </a>
            </div>
          ))}
        </nav>
        <div className="sidefoot">
          <Server />
          <div>
            本地守护进程
            <small>TwinForge v{health?.version || __APP_VERSION__}</small>
          </div>
          <span className={connected ? "dot" : "dot off"} />
        </div>
      </aside>
      <main ref={mainRef}>
        <div className="topbar">
          <div className="row">
            <button
              className="mobile icon ghost"
              ref={menuBtnRef}
              aria-expanded={menu}
              aria-label="展开菜单"
              onClick={() => toggle(true)}
            >
              <Menu />
            </button>
            <button
              className="desktop icon ghost"
              aria-label="切换边栏"
              onClick={() => collapse(!compact)}
            >
              <PanelLeft />
            </button>
            <i />
            <span className="crumb">控制台</span>
            <ChevronRight className="crumb" size={14} />
            <strong>{label}</strong>
          </div>
          <div className="row">
            <span className={"live " + (connected ? "" : "offline")}>
              {connected ? <Radio size={16} /> : <Activity size={16} />}
              {connected ? "事件流已连接" : "事件流重连中"}
            </span>
            <i />
            <button
              className="ghost icon"
              aria-label="刷新数据"
              title="刷新数据"
              onClick={() => {
                refresh();
                setSpin(true);
                setTimeout(() => setSpin(false), 650);
              }}
            >
              <RefreshCw className={rotating ? "spin" : ""} />
            </button>
          </div>
        </div>
        <article>
          <Page rev={rev} params={params} />
        </article>
      </main>
    </div>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
