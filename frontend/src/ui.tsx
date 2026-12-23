import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
  type KeyboardEvent,
} from "react";
import {
  Check,
  ChevronDown,
  CircleAlert,
  LoaderCircle,
  LockKeyhole,
  X,
} from "lucide-react";

export const workspace = () => localStorage.getItem("tf.workspace") || "";
export function url(path: string) {
  const u = new URL(path, location.origin);
  if (workspace()) u.searchParams.set("workspace", workspace());
  return u;
}
export class ApiError extends Error {
  code: string;
  constructor(
    public status: number,
    public payload: Record<string, unknown>,
  ) {
    super(String(payload.detail || payload.message || "请求失败"));
    this.code = String(payload.code || "");
  }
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
  if (!res.ok) throw new ApiError(res.status, body);
  return body;
}
export function useData<T>(path: string, rev = 0) {
  const [data, setData] = useState<T>();
  const [failure, setFailure] = useState<{ path: string; message: string }>();
  const [tick, refresh] = useState(0);
  const load = useCallback(() => refresh((x) => x + 1), []);
  useEffect(() => {
    let live = true;
    setFailure(undefined);
    api<T>(path)
      .then((x) => {
        if (live) setData(x);
      })
      .catch((error) => {
        if (!live) return;
        setFailure({ path, message: error.message || "加载失败" });
        notify(error);
      });
    return () => {
      live = false;
    };
  }, [path, rev, tick]);
  return [
    data,
    load,
    failure?.path === path ? failure.message : undefined,
  ] as const;
}
export function parseHash(hash = location.hash) {
  const [raw, query] = hash.replace(/^#/, "").split("?", 2);
  const params = new URLSearchParams(query);
  if (raw === "registry") {
    if (!params.has("from")) params.set("from", "registry");
    return { route: "agents", params };
  }
  const route =
    raw === "connectors" && params.get("focus") === "simulator"
      ? "simulator"
      : raw || "overview";
  return { route, params };
}
export type RevProps = { rev: number; params?: URLSearchParams };
export type GraphMode = "local" | "qwenwork_ec";
export type Health = {
  version: string;
  graph_mode: GraphMode;
  twin_id: string;
  active_agent: ActiveAgentSummary | null;
  running_agents: ActiveAgentSummary[];
  running_count: number;
  managed_connectors: ConnectorBinding[];
  workspace_id: string;
  display_name: string;
  pending: number;
  primary: string;
  counts: Record<string, number>;
  graph: { entities: number; relationships: number; warnings: string[] };
  vault_path: string;
  is_sample_graph: boolean;
  auto_curate_on_agent_start: boolean;
  curation: CurationStatus;
};
export type CurationStatus = {
  status:
    | "idle"
    | "running"
    | "completed"
    | "skipped_readonly"
    | "skipped_disabled"
    | "failed";
  run_id: string;
  trigger: "" | "manual" | "agent_start";
  agent_id: string;
  model_used: string;
  model_slot: "graph_model";
  started_at_ms: number | null;
  finished_at_ms: number | null;
  duration_ms: number;
  summary: string;
  entities_created: number;
  entities_updated: number;
  relationships_added: number;
  insights_count: number;
  written_files: string[];
  warnings: string[];
  error: string;
};
export type TakeoverMode = "owner_reply" | "owner_read";
export type TakeoverPauseState = {
  conv_hash: string;
  trigger_mode: TakeoverMode;
  pause_until_ms: number;
  paused_at_ms: number;
  remaining_sec: number;
};
export type TakeoverRuntimeInfo = {
  configured_mode: TakeoverMode;
  effective_mode:
    TakeoverMode | "owner_reply_degraded" | "owner_read_polling_fallback";
  degraded: boolean;
  note: string;
};
export type MessageFilterPolicy = {
  filter_bots_and_digital_employees: boolean;
  filter_system_and_functional_messages: boolean;
  filter_assistant_accounts: boolean;
  assistant_keywords: string[];
  ignored_sender_keywords: string[];
  ignored_message_types: string[];
  ignored_text_patterns: string[];
  allowed_senders: string[];
};
export type MessageFilterMatch = {
  reason_code: string;
  matched_rule: string;
  matched_value: string;
  sender_type: string;
  message_type: string;
};
export type ConnectorReplyPolicy = {
  message_filter: MessageFilterPolicy;
  default_message_filter: MessageFilterPolicy;
  silence_seconds: number;
  pause_on_owner_takeover: boolean;
  takeover_pause_seconds: number;
  takeover_detection_mode: TakeoverMode;
  reply_badge_enabled: boolean;
  reply_badge_text: string;
  default_badge_text: string;
  preview: string;
};
export type SourceStatus = {
  source: string;
  label: string;
  status: "ok" | "unconfigured" | "unavailable" | "empty";
  warning: string;
  updated_at?: string;
  count?: number;
};
export type ReadonlyFile =
  "readonly_habits_file" | "readonly_style_file" | "readonly_ledger_file";
export type GraphContextConfig = Record<ReadonlyFile, string | null> & {
  mode: GraphMode;
  owner_entity_id: string;
  extract_ledger_from_messages: boolean;
  ledger_max_items_per_bucket: number;
};
export type GraphConfig = Pick<
  Health,
  | "graph_mode"
  | "twin_id"
  | "vault_path"
  | "is_sample_graph"
  | "auto_curate_on_agent_start"
  | "curation"
> & {
  writable: boolean;
  index_status: Health["graph"];
  graph_context?: GraphContextConfig;
  external_sources_status?: Record<ReadonlyFile, SourceStatus>;
};
export type BrowseEntry = {
  name: string;
  path: string;
  is_vault_like: boolean;
  selectable: boolean;
  select_block_reason: string;
  writable: boolean;
};
export type BrowseResponse = Pick<
  BrowseEntry,
  "selectable" | "select_block_reason" | "writable"
> & {
  current_path: string;
  parent_path: string | null;
  home_path: string;
  current_vault_path: string;
  entries: BrowseEntry[];
  truncated: boolean;
};
export type CLIProfileInfo = {
  profile: string;
  user_name: string;
  corp_name: string;
  status: string;
  is_current: boolean;
  is_primary: boolean;
  expires_at: string;
};
export type CLIConnectorStatus = {
  platform: "dingtalk" | "feishu";
  binary: "dws" | "lark-cli";
  installed: boolean;
  binary_path: string | null;
  version: string;
  install_status: "idle" | "installing" | "installed" | "failed";
  install_error: string;
  install_log_tail: string[];
  auth_status:
    "uninstalled" | "authenticated" | "needs_auth" | "expired" | "error";
  auth_command: string;
  auth_hint: string;
  auth_identities: string[];
  account_name: string;
  profiles: CLIProfileInfo[];
  current_profile: string | null;
  selected_profile: string | null;
  connection_status:
    | "disconnected"
    | "connecting"
    | "connected"
    | "reconnecting"
    | "needs_auth"
    | "error";
  pid: number | null;
  connected_at_ms: number | null;
  events_received: number;
  last_event_at_ms: number | null;
  reconnect_attempt: number;
  max_reconnect_attempts: number;
  next_retry_at_ms: number | null;
  last_error: string;
  probed_at_ms: number;
};
export type CLIStatusList = { twin_id: string; items: CLIConnectorStatus[] };
export type Connector = {
  cli?: CLIConnectorStatus | null;
  binding: ConnectorBinding;
  id: string;
  available: boolean;
  config: Record<string, string | boolean | number>;
  capabilities: {
    supports_read_status: boolean;
    supports_read_receipt_event: boolean;
    read_detection_support:
      "native_event" | "polling_heuristic" | "unsupported";
    takeover_detection_note: string;
  };
  reply_policy: ConnectorReplyPolicy;
  takeover_runtime: TakeoverRuntimeInfo;
  active_pauses_count: number;
};
export const names: Record<string, string> = {
  simulator: "本地模拟器",
  dingtalk: "钉钉",
  feishu: "飞书",
  wecom: "企业微信",
  mock: "Mock",
  "qwenwork-ma": "千问办公 MA",
  agy: "agy",
  "claude-code": "Claude Code",
  codex: "Codex",
  opencode: "OpenCode",
  hermes: "Hermes",
  dsh: "dsh",
  codebuddy: "CodeBuddy",
  qoder: "Qoder",
};
export const displayName = (id: string) =>
  Object.hasOwn(names, id) ? names[id] : id;
export const clock = (ms: number) =>
  new Date(ms).toLocaleTimeString("zh-CN", { hour12: false });
export const query = (s: string) => encodeURIComponent(s);
export const targets = Object.keys(names).filter(
  (key) =>
    ![
      "mock",
      "simulator",
      "dingtalk",
      "feishu",
      "wecom",
      "qwenwork-ma",
    ].includes(key),
);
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
const focusable =
  'button, a[href], input:not([type="hidden"]), select, textarea, summary, [tabindex], [contenteditable="true"]';

export function trapFocus(container: HTMLElement, event: KeyboardEvent) {
  if (
    event.key !== "Tab" ||
    event.defaultPrevented ||
    (event.target as Element).closest("dialog[open]") !==
      (container.matches("dialog") ? container : null)
  )
    return;
  const targets = [
    ...container.querySelectorAll<HTMLElement>(focusable),
  ].filter(
    (el) =>
      el.tabIndex >= 0 &&
      !el.matches(":disabled") &&
      !el.closest("[inert]") &&
      el.getClientRects().length &&
      getComputedStyle(el).visibility !== "hidden",
  );
  const i = targets.findIndex((el) => el === document.activeElement);
  if (i < 0 || (event.shiftKey ? i === 0 : i === targets.length - 1)) {
    event.preventDefault();
    (event.shiftKey ? targets.at(-1) : targets[0])?.focus();
  }
}

export function Modal({
  title,
  icon,
  children,
  onClose,
  footer,
}: {
  title: string;
  icon?: ReactNode;
  children: ReactNode;
  onClose: () => void;
  footer?: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    const dialog = ref.current!;
    if (!dialog.open) dialog.showModal();
    const input = [
      ...dialog.querySelectorAll<HTMLElement>(
        '.modal-body :is(input:not([type="hidden"]),textarea,select):enabled',
      ),
    ].find((el) => el.getClientRects().length);
    (input || dialog.querySelector<HTMLElement>(".modal-head button"))?.focus({
      preventScroll: true,
    });
    return () => {
      dialog.close();
      requestAnimationFrame(() => {
        if (
          opener?.isConnected &&
          (document.activeElement === document.body ||
            document.activeElement === opener)
        )
          opener.focus({ preventScroll: true });
      });
    };
  }, []);
  return (
    <dialog
      className="tf-dialog card modal"
      ref={ref}
      aria-label={title}
      aria-modal="true"
      onKeyDown={(e) => trapFocus(e.currentTarget, e)}
      onCancel={(e) => {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <header className="modal-head">
        <h2>
          {icon}
          {title}
        </h2>
        <button
          aria-label="关闭"
          className="ghost icon"
          type="button"
          onClick={onClose}
        >
          <X />
        </button>
      </header>
      <div className="modal-body">{children}</div>
      {footer && <div className="modal-foot">{footer}</div>}
      <Toast />
    </dialog>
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

export type Protocol = "app_server" | "mock" | "cli" | "acp" | "ma_openapi";
export type TokenSource = "local_encrypted" | "env" | "none";
export type CLIMode = "oneshot_exec" | "stream_json_daemon";
export type ModelSlots = { reply_model: string; graph_model: string };
export type ModelSource =
  | "acp_protocol"
  | "cli_command"
  | "cli_local_cache"
  | "ma_openapi_session_modes"
  | "ma_openapi_agent"
  | "mock_demo"
  | "unavailable";
export type ModelOption = {
  id: string;
  label: string;
  description: string;
  tier_hint: "flagship" | "fast" | "balanced" | "unknown" | null;
  is_default: boolean | null;
  raw_source: ModelSource;
};
type CatalogInfo = {
  model_list_source: ModelSource;
  model_list_status: "ok" | "empty" | "unsupported" | "error";
  model_list_message: string;
  recommended_reply_model: string | null;
  recommended_graph_model: string | null;
  fetched_at: number;
};
export type ModelCatalog = CatalogInfo & {
  available_models: ModelOption[];
  cached?: boolean;
};
type Lifecycle =
  "uninstalled" | "detected" | "linked_stopped" | "running" | "error";
type RuntimeInfo = {
  hosted_mode: "subprocess" | "logical" | "in_process";
  pid: number | null;
  started_at_ms: number;
  uptime_sec: number;
};
export type ActiveAgentSummary = RuntimeInfo &
  ModelSlots & {
    id: string;
    display_name: string;
    status: "running";
    protocol: Protocol;
    cli_mode: CLIMode | null;
    bound_connectors: string[];
    token_configured: boolean;
    token_source: TokenSource;
    last_models_used: Partial<
      Record<
        "reply" | "recall" | "graph",
        {
          model: string;
          model_slot: keyof ModelSlots;
          at_ms: number;
        }
      >
    >;
  };
export type ConnectorBinding = {
  connector_id: string;
  agent_id: string | null;
  agent_name: string | null;
  agent_status: Lifecycle | null;
  agent_protocol: Protocol | null;
  bound_at_ms: number | null;
  routable: boolean;
  route_block_reason: "UNBOUND_CONNECTOR" | "BOUND_AGENT_NOT_RUNNING" | null;
};
type RemoteAgent = {
  id: string;
  name: string;
  version: number;
  model_mode?: string;
  archived_at?: string;
};
export type HandshakeResult = {
  model_catalog: ModelCatalog;
  protocol: Protocol;
  latency_ms: number;
  version: string;
  token_configured?: boolean;
  token_source?: TokenSource;
  handshake: {
    protocol_version?: number;
    agent_info?: { name?: string };
    access_checked?: boolean;
    remote_agent?: RemoteAgent;
    available_agents?: RemoteAgent[];
  };
};
export type AgentItem = ModelSlots & {
  probe_source:
    | "configured"
    | "path"
    | "openbot_runtime"
    | "chatgpt_app"
    | "common_dir"
    | "builtin"
    | "cloud"
    | "none";
  auth_status:
    "available" | "unknown" | "unauthenticated" | "broken" | "uninstalled";
  auth_detail: string;
  app_server_command: string[];
  checked_locations: string[];
  model_catalog: (CatalogInfo & { available_models_count: number }) | null;
  id: string;
  display_name: string;
  binary: string;
  version: string;
  path: string | null;
  reason: string;
  status: Lifecycle;
  linked: boolean;
  supported_protocols: Protocol[];
  recommended_protocol: Protocol | null;
  supported_cli_modes: CLIMode[];
  recommended_cli_mode: CLIMode | null;
  env_passthrough_defaults: string[];
  bound_connectors: string[];
  token_configured: boolean;
  token_source: TokenSource;
  ma_info: {
    default_base_url?: string;
    default_token_env_var?: string;
    remote_agent?: RemoteAgent;
    last_action_required?: { summary: string; at_ms: number };
  };
  runtime: RuntimeInfo | null;
  link_config:
    | (ModelSlots & {
        protocol: Protocol;
        cli_mode: CLIMode | null;
        binary_path: string;
        command_args: string[];
        model: string;
        reasoning_effort: string;
        workdir: string;
        env_passthrough: string[];
        base_url: string;
        workspace_id: string;
        remote_agent_id: string;
        token_env_var: string;
        token_configured: boolean;
        token_source: TokenSource;
        max_turns: number;
        timeout_sec: number;
        last_error: string;
      })
    | null;
};
export type AgentList = {
  items: AgentItem[];
  active_agent: ActiveAgentSummary | null;
  running_agents: ActiveAgentSummary[];
  running_count: number;
};
export function runningAgents(data: AgentList | Health) {
  return data.running_agents ?? (data.active_agent ? [data.active_agent] : []);
}
export const statusLabels: Record<Lifecycle, string> = {
  running: "运行中",
  linked_stopped: "已链接 · 已停止",
  error: "异常",
  detected: "已识别 · 未链接",
  uninstalled: "未识别",
};
export function protocolLabel(protocol: Protocol, mode?: CLIMode | null) {
  if (protocol === "cli" && mode)
    return mode === "oneshot_exec" ? "CLI · 单次" : "CLI · 常驻";
  return {
    app_server: "App Server",
    acp: "ACP",
    cli: "CLI",
    ma_openapi: "MA OpenAPI",
    mock: "Mock",
  }[protocol];
}
export function ProtocolTag({
  protocol,
  mode,
  selected,
}: {
  protocol: Protocol;
  mode?: CLIMode | null;
  selected?: boolean;
}) {
  return (
    <Tag
      color={
        {
          app_server: "purple",
          acp: "purple",
          cli: "blue",
          ma_openapi: "teal",
          mock: "",
        }[protocol]
      }
    >
      {selected && <Check size={13} />}
      {protocolLabel(protocol, mode)}
    </Tag>
  );
}
export function TokenStatus({ source }: { source: TokenSource }) {
  if (source === "local_encrypted")
    return (
      <Tag color="green">
        <LockKeyhole size={13} />
        已本地加密保存
      </Tag>
    );
  if (source === "env") return <Tag color="green">来自环境变量</Tag>;
  return <Tag color="amber">Token 未配置</Tag>;
}
export function ModelTags({ agent }: { agent: ModelSlots }) {
  return (
    <div className="row wrap model-tags">
      <Tag color="purple">
        回复/召回模型
        <span title={agent.reply_model}>{agent.reply_model || "默认"}</span>
      </Tag>
      <Tag color="teal">
        图谱模型
        <span title={agent.graph_model}>{agent.graph_model || "默认"}</span>
      </Tag>
    </div>
  );
}

export function RunningAgent({
  agent,
  icon,
}: {
  agent: ActiveAgentSummary;
  icon?: ReactNode;
}) {
  const [now, tick] = useState(Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => tick(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const seconds = Math.max(0, Math.floor((now - agent.started_at_ms) / 1000));
  const uptime = [
    Math.floor(seconds / 3600),
    Math.floor(seconds / 60) % 60,
    seconds % 60,
  ]
    .map((n) => String(n).padStart(2, "0"))
    .join(":");
  return (
    <div className="host-summary">
      <div className="row wrap">
        {icon ?? <span className="dot" />}
        <b>{agent.display_name}</b>
        <ProtocolTag protocol={agent.protocol} mode={agent.cli_mode} />
        {agent.protocol === "ma_openapi" && (
          <TokenStatus source={agent.token_source} />
        )}
      </div>
      <small>
        {agent.pid
          ? "PID " + agent.pid
          : agent.protocol === "ma_openapi"
            ? "逻辑托管 · 云端会话"
            : agent.protocol === "mock"
              ? "进程内托管"
              : "逻辑托管 · 单次执行"}{" "}
        · 运行 {uptime}
      </small>
      <ModelTags agent={agent} />
    </div>
  );
}

export function ConfirmModal({
  title,
  children,
  confirm,
  busy,
  onClose,
  onConfirm,
}: {
  title: string;
  children: ReactNode;
  confirm: string;
  busy: boolean;
  onClose: () => void;
  onConfirm: () => void;
}) {
  return (
    <Modal
      title={title}
      onClose={() => {
        if (!busy) onClose();
      }}
    >
      <div className="form host-confirm">
        <div>{children}</div>
        <div className="row wrap">
          <button disabled={busy} onClick={onClose}>
            取消
          </button>
          <button disabled={busy} className="primary" onClick={onConfirm}>
            {busy ? "处理中…" : confirm}
          </button>
        </div>
      </div>
    </Modal>
  );
}

// Shared by the connector editor and the quick management dialog.
export function useBindingEditor(refresh: () => void) {
  const [busy, setBusy] = useState(false);
  const [conflict, setConflict] = useState<{
    cid: string;
    aid: string;
    current: string;
  }>();
  async function save(
    cid: string,
    aid: string,
    reassign = true,
    fromAgent?: string,
  ) {
    setBusy(true);
    try {
      const path = "connectors/" + cid + "/binding";
      if (aid) await api(path, "PUT", { agent_id: aid, reassign });
      else
        await api(
          fromAgent ? "agents/" + fromAgent + "/connectors/" + cid : path,
          "DELETE",
        );
      setConflict(undefined);
      refresh();
      notify(
        displayName(cid) + (aid ? " 已分配给 " + displayName(aid) : " 已解绑"),
      );
    } catch (e) {
      if (aid && e instanceof ApiError && e.code === "CONNECTOR_ALREADY_BOUND")
        setConflict({
          cid,
          aid,
          current: String(e.payload.current_agent_name),
        });
      else {
        notify(e);
        refresh();
      }
    } finally {
      setBusy(false);
    }
  }
  const modal = conflict && (
    <ConfirmModal
      title="确认换绑连接器"
      confirm="确认换绑"
      busy={busy}
      onClose={() => setConflict(undefined)}
      onConfirm={() => save(conflict.cid, conflict.aid, true)}
    >
      <b>{names[conflict.cid]}</b> 当前由 <b>{conflict.current}</b>{" "}
      独占管理。确认换绑至 <b>{names[conflict.aid]}</b> 吗？新消息将交由新的
      Agent 处理。如果它尚未启动，代回将暂停。
    </ConfirmModal>
  );
  return { busy, save, modal };
}

export type LiveKnowledgeSpace = {
  id: string;
  name: string;
  workspace_url: string;
  enabled: boolean;
  disclosure_scope: "owner_only" | "workspace_internal" | "external_safe";
  max_docs: number;
  max_read: number;
  search_timeout_sec: number;
  read_timeout_sec: number;
  topic_keywords: string[];
  cli_profile: string | null;
};
export type LiveSpaceList = {
  twin_id: string;
  items: LiveKnowledgeSpace[];
  default_cli_profile: string | null;
  dws_installed: boolean;
};
export type LiveSpaceSearchResponse = {
  ok: boolean;
  twin_id: string;
  triggered: boolean;
  blocked_reason: string | null;
  rewritten_query: string;
  profile_used: string | null;
  searched_spaces: string[];
  items: {
    space_id: string;
    space_name: string;
    node_id: string;
    title: string;
    url: string;
    extension: string;
    excerpt: string;
    body_loaded: boolean;
  }[];
  formatted_block: string;
  space_errors: { space_id: string; code: string; message: string }[];
  latency_ms: number;
};
export type EnterpriseContextConfig = {
  enabled: boolean;
  server_name: string;
  server_url: string;
  server_url_configured?: boolean;
  display_name: string;
  description: string;
  transport: "streamable_http" | "sse";
  auth_type: "oauth" | "api_key";
  api_key_header: string;
  api_key_configured: boolean;
  headers: { name: string; configured: boolean; sensitive: boolean }[];
  allowed_tools: string[];
  denied_tools: string[];
  allowed_mcp_servers: string[];
  denied_mcp_servers: string[];
  max_calls_per_reply: number;
  preferred_tool: string;
  require_nested_payload_query: boolean;
  pass_server_in_acp_session: boolean;
  custom_guidance: string;
};
export type ECProbeResult = {
  ok: boolean;
  probe_status: string;
  message: string;
  latency_ms: number;
  checked_at_ms: number;
  tools_source: "live_probe" | "cache" | "none";
  auth_required?: boolean;
  tools: {
    name: string;
    description: string;
    read_only: boolean;
    policy_status: string;
    policy_reason: string;
  }[];
  oauth_discovery?: {
    authorization_servers: string[];
    scopes_supported: string[];
  };
};
export type ECImportCandidate = Pick<
  EnterpriseContextConfig,
  "server_name" | "display_name" | "description" | "auth_type" | "transport"
> & {
  name: string;
  header_count: number;
  header_names: string[];
  warning: string;
  allowed_mcp_servers?: string[];
  denied_mcp_servers?: string[];
};
export type ECParseJsonResult = {
  candidates: ECImportCandidate[];
  recommended_server: string;
  config?: ECImportCandidate;
};
export type ECOAuthState =
  "not_configured" | "unauthorized" | "authorizing" | "authorized" | "expired";

export type ECOAuthStatus = {
  managed_by: "twinforge";
  state: ECOAuthState;
  has_token: boolean;
  has_refresh_token: boolean;
  needs_refresh: boolean;
  expires_at: string | null;
  expires_at_ms: number | null;
  authorization_server_host: string;
  scopes: string[];
  client_registered: boolean;
  pending_expires_at: string | null;
  pending_expires_at_ms: number | null;
  last_error: string;
};

export type ECOAuthStartResult = {
  authorization_url: string;
  state: string;
  expires_at: string;
  expires_at_ms: number;
  authorization_server: string;
  scopes: string[];
};
export type EnterpriseContextStatus = {
  connection_state:
    | "not_configured"
    | "unauthorized"
    | "authorizing"
    | "needs_reauth"
    | "connected"
    | "configured";
  oauth: ECOAuthStatus | null;
  auth_type: EnterpriseContextConfig["auth_type"];
  transport: EnterpriseContextConfig["transport"];
  server_url_configured: boolean;
  resolved_server_configured: boolean;
  last_probe: ECProbeResult | null;
  twin_id: string;
  enabled: boolean;
  status: "disabled" | "not_configured" | "needs_reauth" | "ready";
  server_name: string;
  configured_server_url: string;
  resolved_server_url: string;
  token_status: "missing" | "expired" | "valid";
  token_expires_at: string | null;
  running_agents_count: number;
  running_agent_ids: string[];
  active_agent_id: string | null;
  active_agent_protocol: Protocol | null;
  ec_supported_by_active_agent: boolean;
  warnings: string[];
  reauth_hint: string;
  checked_at_ms: number;
};

export const disclosureScopes = {
  owner_only: "仅主人",
  workspace_internal: "工作区内部",
  external_safe: "对外公开",
};
export const trustZones = {
  owner_self: "主人私聊",
  internal_dm: "内部单聊",
  internal_group: "内部群聊",
  external: "外部联系人",
};
export function commaList(value: FormDataEntryValue | null) {
  return String(value || "")
    .split(/[,，\n]/)
    .map((s) => s.trim())
    .filter(Boolean);
}

export type TraceContextMeta = {
  source: "remote+local_cache" | "remote" | "local_cache" | "simulator" | "none";
  history_count: number;
  current_batch_count: number;
  time_span_sec: number;
  has_recent_owner_message: boolean;
  last_owner_message_age_sec: number | null;
  degraded: boolean;
  degrade_reason?: string;
  preview: {
    role: "self" | "other" | "assistant";
    relative_time: string;
    kind: string;
    char_count: number;
    is_current_batch: boolean;
  }[];
};

export type GraphRetrievalMeta = {
  content_signals?: {
    sender_matched: boolean;
    sender_match_method: string;
    history_expanded: boolean;
    entity_count: number;
    relation_count: number;
    layer_counts: Record<string, number>;
  };
  style_signals?: {
    relation_tier: string;
    relation_label: string;
    scene: string;
    tone_strategy: string;
    owner_style_sources: string[];
  };
};

export type ContextDecisionMeta = {
  action: "reply" | "no_reply" | "skip";
  reason_code: string;
  reason: string;
  context_state: string;
  must_reply_signals: string[];
  no_reply_overridden: boolean;
  cliche_guard_triggered: boolean;
};
