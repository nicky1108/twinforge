import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  Blocks,
  X,
  Cable,
  Play,
  RefreshCw,
  SlidersHorizontal,
  Square,
  Unlink,
} from "lucide-react";
import { AgentExtensionsModal } from "./agents/AgentExtensionsModal";
import { MATokenFields } from "./agents/MATokenFields";
import type { ExtensionSummaryMap } from "./agents/extensions";
import { AgentIcon } from "./AgentIcon";
import {
  AgentItem,
  AgentList,
  runningAgents,
  ApiError,
  CLIMode,
  ConfirmModal,
  Connector,
  HandshakeResult,
  Heading,
  Loading,
  Modal,
  ModelCatalog,
  ModelSlots,
  ModelTags,
  Protocol,
  ProtocolTag,
  RevProps,
  RunningAgent,
  Tag,
  TokenStatus,
  api,
  clock,
  names,
  notify,
  statusLabels,
  useBindingEditor,
  useData,
} from "./ui";
import {
  DualModelFields,
  DualModelModal,
  ModelEditor,
  useModelCatalog,
} from "./DualModels";

const priority = {
  running: 0,
  linked_stopped: 1,
  error: 1,
  detected: 2,
  uninstalled: 3,
};
const colors = {
  running: "green",
  linked_stopped: "purple",
  error: "red",
  detected: "blue",
  uninstalled: "",
};
const modes: Record<CLIMode, string> = {
  stream_json_daemon: "常驻进程 · Stream JSON",
  oneshot_exec: "单次执行",
};
const localProtocols: Protocol[] = ["acp", "cli"];

function Chips({ ids }: { ids: string[] }) {
  return ids.length ? (
    ids.map((id) => <Tag key={id}>{names[id]}</Tag>)
  ) : (
    <small>暂未绑定任何连接器</small>
  );
}

export function LinkAgentModal({
  agent: a,
  onClose,
  onSaved,
  onTokenCleared,
}: {
  agent: AgentItem;
  onClose: () => void;
  onSaved: (next?: ModelEditor) => void;
  onTokenCleared: (agent: AgentItem) => void;
}) {
  const config = a.link_config;
  const codex = a.id === "codex";
  const ma = a.id === "qwenwork-ma";
  const local = !ma && a.id !== "mock";
  const [protocol, choose] = useState<Protocol>(
    config?.protocol ||
      a.recommended_protocol ||
      (codex ? "app_server" : "cli"),
  );
  const firstServer = !config && protocol === "app_server";
  const [test, setTest] = useState<HandshakeResult>();
  const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState(false);
  const testButton = useRef<HTMLButtonElement>(null);
  const [changed, setChanged] = useState(
    !config && (ma || a.status === "uninstalled"),
  );
  const catalog = useModelCatalog(a);
  const [models, setModels] = useState<ModelSlots>({
    reply_model: a.reply_model || (firstServer ? "gpt-6.3-astra" : ""),
    graph_model: a.graph_model,
  });
  const tokenInput = useRef<HTMLInputElement>(null);
  const [source, setSource] = useState(a.token_source);
  const [confirmClear, setConfirmClear] = useState(false);
  const [otherPath, setOtherPath] = useState(false);
  const [remote, setRemote] = useState(config?.remote_agent_id || "");
  const envName =
    config?.token_env_var ||
    a.ma_info.default_token_env_var ||
    "MA_WORKSPACE_TOKEN";
  const [checkedEnv, setCheckedEnv] = useState(envName);
  const availableModes =
    a.supported_cli_modes.length && !otherPath
      ? a.supported_cli_modes
      : ((["agy", "claude-code"].includes(a.id)
          ? Object.keys(modes)
          : ["oneshot_exec"]) as CLIMode[]);
  function reset() {
    setFailure("");
    setTest(undefined);
  }
  function connectionChanged() {
    reset();
    setChanged(true);
    catalog.replace(
      undefined,
      "连接参数已变化，请重新获取模型列表或手动输入模型 ID。",
    );
  }
  async function clearToken() {
    setBusy(true);
    try {
      const agent = await api<AgentItem>("agents/" + a.id + "/token", "DELETE");
      setSource(agent.token_source);
      setCheckedEnv(agent.link_config?.token_env_var || "MA_WORKSPACE_TOKEN");
      connectionChanged();
      onTokenCleared(agent);
      notify("已清除本地 Token");
    } catch (error) {
      setFailure(error instanceof Error ? error.message : "清除失败");
    } finally {
      setConfirmClear(false);
      setBusy(false);
    }
  }
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const save =
      (e.nativeEvent as SubmitEvent).submitter?.getAttribute("value") !==
      "test";
    const form = new FormData(e.currentTarget);
    const field = (key: string) => String(form.get(key) || "").trim();
    reset();
    if (ma && save && !remote.trim()) {
      setFailure("链接时请填写远端 Agent ID，或先测试连接并从列表中选择。");
      return;
    }
    const payload = {
      protocol,
      reply_model: models.reply_model.trim(),
      graph_model: models.graph_model.trim(),
      max_turns: Number(field("turns")),
      timeout_sec: Number(field("timeout")),
      ...(ma
        ? {
            base_url: field("base"),
            workspace_id: field("workspace"),
            remote_agent_id: remote.trim() || undefined,
            token_env_var: field("env") || undefined,
            ma_token: field("ma_token") || undefined,
          }
        : local
          ? {
              cli_mode: protocol === "cli" ? field("mode") : null,
              binary_path: field("path"),
              command_args: field("args").split(/\s+/).filter(Boolean),
              workdir: field("workdir"),
              reasoning_effort: field("effort"),
              env_passthrough: field("env")
                .split(/[,，\s]+/)
                .filter(Boolean),
            }
          : {}),
    };
    setBusy(true);
    catalog.replace();
    try {
      if (save) {
        const result = await api<{
          agent: AgentItem;
          model_catalog: ModelCatalog;
        }>("agents/" + a.id + "/link", config ? "PUT" : "POST", payload);
        if (tokenInput.current) tokenInput.current.value = "";
        notify(a.display_name + " 已验证并保存");
        onSaved(
          !config && (!payload.reply_model || !payload.graph_model)
            ? { agent: result.agent, initial: result.model_catalog }
            : undefined,
        );
      } else {
        const result = await api<HandshakeResult>(
          "agents/" + a.id + "/verify",
          "POST",
          payload,
        );
        setTest(result);
        catalog.replace(result.model_catalog);
        if (result.token_source) {
          setSource(result.token_source);
          setCheckedEnv(field("env") || "MA_WORKSPACE_TOKEN");
        }
      }
    } catch (error) {
      const info = error instanceof ApiError ? error.payload : {};
      catalog.replace(
        undefined,
        "连接验证失败，未能获取模型列表。请检查参数后重试。",
      );
      const source = info.token_source;
      if (source === "local_encrypted" || source === "env" || source === "none") {
        setSource(source);
        setCheckedEnv(field("env") || "MA_WORKSPACE_TOKEN");
      }
      setFailure(
        [
          error instanceof Error ? error.message : "连接失败",
          String(info.stderr_tail || "")
            .trim()
            .split("\n")
            .at(-1),
        ]
          .filter(Boolean)
          .join(" · "),
      );
    } finally {
      setBusy(false);
    }
  }
  const handshake = test?.handshake;
  const agent = handshake?.remote_agent;
  return (
    <Modal
      title={(config ? "编辑链接 · " : "配置链接 · ") + a.display_name}
      icon={<AgentIcon agentId={a.id} />}
      onClose={() => {
        if (!busy) onClose();
      }}
    >
      <form
        className="form link-agent"
        method="post"
        onSubmit={submit}
        onChange={(e) => {
          const target = e.target;
          if (target.closest(".dual-fields")) return;
          if (["turns", "timeout", "effort"].includes(target.name)) reset();
          else connectionChanged();
        }}
        autoComplete="off"
      >
        <fieldset disabled={busy}>
          <div className="protocol-choices">
            {(codex
              ? (["app_server", "cli", "acp"] as Protocol[])
              : local
                ? localProtocols
                : a.supported_protocols
            ).map((p) => {
              const disabled =
                p === "acp" &&
                !a.supported_protocols.includes("acp") &&
                !otherPath &&
                config?.protocol !== "acp";
              return (
                <label key={p} className={disabled ? "disabled" : ""}>
                  <input
                    type="radio"
                    name="protocol"
                    checked={protocol === p}
                    disabled={disabled}
                    onChange={() => choose(p)}
                  />
                  <ProtocolTag protocol={p} />
                  {p === "app_server" && (
                    <small>
                      {a.recommended_protocol === p ? "推荐" : "只读会话"}
                    </small>
                  )}
                  {p === "cli" && codex && <small>兼容 codex exec</small>}
                  {p === "acp" && (
                    <small>
                      {disabled
                        ? "未检测到"
                        : a.recommended_protocol === "acp"
                          ? "推荐"
                          : "常驻会话"}
                    </small>
                  )}
                </label>
              );
            })}
          </div>
          {local ? (
            <>
              <label>
                可执行文件路径
                <input
                  name="path"
                  defaultValue={
                    config?.binary_path || (codex ? "" : a.path) || ""
                  }
                  required={!a.path}
                  onChange={(e) =>
                    setOtherPath(!!e.target.value && e.target.value !== a.path)
                  }
                  placeholder={
                    codex && a.path
                      ? "自动探测 · " + a.path
                      : "输入本机可执行文件路径"
                  }
                />
              </label>
              {protocol === "cli" ? (
                <label>
                  运行模式
                  <select
                    name="mode"
                    defaultValue={
                      config?.cli_mode ||
                      a.recommended_cli_mode ||
                      "oneshot_exec"
                    }
                  >
                    {availableModes.map((mode) => (
                      <option key={mode} value={mode}>
                        {modes[mode]}
                      </option>
                    ))}
                  </select>
                </label>
              ) : protocol === "app_server" ? (
                <p>
                  独立只读 JSON-RPC 会话，自动隔离全局 MCP
                  与写工具。握手不生成回复。
                </p>
              ) : (
                <p>
                  标准 JSON-RPC 2.0
                  常驻会话，支持流式交互与取消。无人值守时拒绝工具授权请求。
                </p>
              )}
              <label>
                附加启动参数
                <input
                  name="args"
                  placeholder="以空格分隔"
                  defaultValue={config?.command_args.join(" ")}
                />
              </label>
              <label>
                思考档位
                <input
                  name="effort"
                  list="efforts"
                  key={protocol}
                  defaultValue={
                    config?.reasoning_effort ?? (firstServer ? "xhigh" : "")
                  }
                  placeholder="默认档位"
                />
              </label>
              <datalist id="efforts">
                {["none", "low", "medium", "high", "xhigh", "max"].map((v) => (
                  <option key={v} value={v} />
                ))}
              </datalist>
              <label>
                工作目录
                <input
                  name="workdir"
                  defaultValue={config?.workdir}
                  placeholder="留空使用隔离目录"
                />
              </label>
              <label>
                透传环境变量名
                <input
                  name="env"
                  key={protocol}
                  defaultValue={(
                    config?.env_passthrough ??
                    (firstServer ? [] : a.env_passthrough_defaults)
                  ).join(", ")}
                  placeholder="多个名称用逗号分隔"
                />
                <small className="credential-note">
                  仅填写环境变量名，如 OPENAI_API_KEY。禁止输入密钥明文。
                </small>
              </label>
            </>
          ) : ma ? (
            <>
              <p>
                通过服务端 Bearer
                鉴权，逻辑托管云端会话。启动后，绑定通道的消息和所需上下文将发送到该服务。
              </p>
              <label>
                API 基础地址（base_url）
                <input
                  name="base"
                  type="url"
                  required
                  defaultValue={config?.base_url || a.ma_info.default_base_url}
                />
                <small>默认地址已包含 /v1/managed-agent，请勿重复拼接。</small>
              </label>
              <label>
                工作空间 ID（workspace_id）
                <input
                  name="workspace"
                  required
                  defaultValue={config?.workspace_id}
                  placeholder="千问办公工作空间 UUID"
                />
              </label>
              <label>
                远端 Agent ID（remote_agent_id）
                <input
                  name="remote"
                  value={remote}
                  onChange={(e) => setRemote(e.target.value)}
                  placeholder="远端 Agent UUID，测试连接时可留空"
                />
              </label>
              <MATokenFields
                source={source}
                input={tokenInput}
                envName={checkedEnv}
                tokenError={a.reason}
                onCancelChange={connectionChanged}
                onClear={() => setConfirmClear(true)}
              />
            </>
          ) : (
            <p>进程内演示底座，使用本地示例，不需要外部服务。</p>
          )}
          <div className="pair">
            <label>
              会话最大轮次
              <input
                name="turns"
                type="number"
                required
                min={1}
                max={500}
                defaultValue={config?.max_turns ?? 25}
              />
            </label>
            <label>
              超时秒数
              <input
                name="timeout"
                type="number"
                required
                min={1}
                max={600}
                key={protocol}
                defaultValue={config?.timeout_sec ?? (firstServer ? 120 : 45)}
              />
            </label>
          </div>
          <DualModelFields
            state={catalog}
            value={models}
            onChange={setModels}
            checking={busy}
            onRefresh={() => {
              // Edited parameters only exist in this form. Verify them without saving.
              if (changed) testButton.current?.click();
              else void catalog.fetchModels(true);
            }}
          />
          {failure && (
            <div className="host-note failure" role="alert">
              {failure}
            </div>
          )}
          {test && (
            <div className="host-note success" role="status">
              <b>验证通过 · {test.latency_ms} ms</b>
              {ma ? (
                <>
                  <div>
                    {handshake?.access_checked
                      ? "产品准入已确认"
                      : "空间权限已验证"}
                    {agent &&
                      " · " +
                        agent.name +
                        " · v" +
                        agent.version +
                        " · " +
                        agent.model_mode}
                  </div>
                  {handshake?.available_agents?.map((i) => (
                    <button
                      type="button"
                      className="link remote-option"
                      disabled={!!i.archived_at}
                      key={i.id}
                      onClick={() => {
                        setRemote(i.id);
                        connectionChanged();
                      }}
                    >
                      {i.name} · v{i.version}{" "}
                      {i.archived_at ? "已归档" : "选择"}
                      <small>{i.id}</small>
                    </button>
                  ))}
                  {handshake?.available_agents?.length === 0 && (
                    <div>当前空间没有可选 Agent</div>
                  )}
                </>
              ) : (
                <div>
                  {protocol === "acp"
                    ? "ACP v" +
                      handshake?.protocol_version +
                      " · " +
                      (handshake?.agent_info?.name || a.display_name)
                    : a.display_name + " " + test.version}
                </div>
              )}
            </div>
          )}
          <div className="row wrap host-actions modal-sticky-actions">
            <button ref={testButton} value="test">
              {ma ? "测试连接" : "测试握手"}
            </button>
            <button value="save" className="primary">
              {busy ? "验证中…" : config ? "验证并保存" : "测试握手并链接"}
            </button>
          </div>
        </fieldset>
      </form>
      {confirmClear && (
        <ConfirmModal
          title="清除本地 Token"
          confirm="确认清除"
          busy={busy}
          onClose={() => setConfirmClear(false)}
          onConfirm={clearToken}
        >
          立即删除已加密保存的 Token 并保留链接。若服务端未配置后备环境变量，
          需要重新填写 Token 才能连接。
        </ConfirmModal>
      )}
    </Modal>
  );
}

function ManageConnectors({
  agent,
  rev,
  refresh,
  onClose,
}: {
  agent: AgentItem;
  rev: number;
  refresh: () => void;
  onClose: () => void;
}) {
  const [connectors, load] = useData<Connector[]>("connectors", rev);
  const editor = useBindingEditor(() => {
    load();
    refresh();
  });
  if (editor.modal) return editor.modal;
  return (
    <Modal
      title={"管理连接器 · " + agent.display_name}
      icon={<AgentIcon agentId={agent.id} />}
      onClose={onClose}
    >
      <div className="form">
        <p>勾选即可绑定，取消勾选即可解绑。每个连接器只能归属一个 Agent。</p>
        {!connectors ? (
          <Loading />
        ) : (
          connectors.map((c) => {
            const mine = c.binding.agent_id === agent.id;
            return (
              <label className="quick-owner" key={c.id}>
                <input
                  type="checkbox"
                  checked={mine}
                  disabled={editor.busy}
                  onChange={() =>
                    editor.save(c.id, mine ? "" : agent.id, false, agent.id)
                  }
                />
                <b>{names[c.id]}</b>
                <Tag color={c.binding.routable ? "green" : ""}>
                  {c.binding.agent_name || "未绑定"}
                </Tag>
              </label>
            );
          })
        )}
        <button onClick={onClose}>完成</button>
      </div>
    </Modal>
  );
}

type Confirmation = {
  title: string;
  message: string;
  confirm: string;
  run: () => void;
};
const locations = {
  configured: "手动路径",
  path: "系统 PATH",
  openbot_runtime: "OpenBot 运行时",
  chatgpt_app: "ChatGPT 内置",
  common_dir: "常见目录",
  none: "",
  builtin: "内置",
  cloud: "云端",
};
function Detection({ agent: a }: { agent: AgentItem }) {
  const path = a.path || a.link_config?.binary_path;
  const broken = a.auth_status === "broken";
  const login = a.auth_status === "available";
  const logout = a.auth_status === "unauthenticated";
  return (
    <>
      {path ? (
        <div className="row agent-path">
          <small title={path}>{path}</small>
          {a.version && <small className="tabular">v{a.version}</small>}
        </div>
      ) : (
        <small>已检查 {a.checked_locations.join("、")}</small>
      )}
      <div className="row wrap">
        {locations[a.probe_source] && <Tag>{locations[a.probe_source]}</Tag>}
        {(broken || (path && a.id === "codex")) && (
          <span title={a.auth_detail}>
            <Tag
              color={broken ? "red" : login ? "green" : logout ? "amber" : ""}
            >
              {broken
                ? "安装损坏"
                : login
                  ? "已登录"
                  : logout
                    ? "未登录"
                    : "登录状态未知"}
            </Tag>
          </span>
        )}
        {a.id === "codex" &&
          a.recommended_protocol === "app_server" &&
          !a.linked && <small>推荐 App Server</small>}
      </div>
      {broken && <small>检测到损坏包，建议重新安装或手动指定可用路径。</small>}
      {logout && (
        <small>
          请在终端执行 <code>codex login</code> 后重新探测。
        </small>
      )}
    </>
  );
}
type SmokeResult = {
  ok: boolean;
  model_used: string;
  latency_ms: number;
  reply_preview: string;
  error: string;
};

export default function Agents({ rev, params }: RevProps) {
  const [data, load] = useData<AgentList>("agents", rev);
  const [summary, loadSummary] = useData<ExtensionSummaryMap>(
    "agents/extensions/summary",
    rev,
  );
  return data ? (
    <AgentPanel
      data={data}
      load={load}
      rev={rev}
      params={params}
      summary={summary}
      loadSummary={loadSummary}
    />
  ) : (
    <Loading />
  );
}
export function AgentPanel({
  data,
  load,
  rev,
  params,
  summary,
  loadSummary,
}: {
  params?: URLSearchParams;
  summary?: ExtensionSummaryMap;
  loadSummary?: () => void;
  data: AgentList;
  load: () => void;
  rev: number;
}) {
  const [dismissed, dismiss] = useState<URLSearchParams>();
  const [extension, openExtension] = useState(params?.get("agent") || "");
  useEffect(() => openExtension(params?.get("agent") || ""), [params]);
  const selected = data.items.find((a) => a.id === extension);
  function counts(a: AgentItem) {
    const info = summary?.items[a.id];
    if (!info || (!info.supports_mcp_sync && !info.supports_skills_install))
      return null;
    return (
      <div className="agent-ext-summary">
        <span
          title={
            info.mcp_external_count
              ? "含 " + info.mcp_external_count + " 个本机外部 MCP"
              : undefined
          }
        >
          <Tag color={info.mcp_synced_count ? "blue" : ""}>
            MCP 已同步 {info.mcp_error ? "—" : info.mcp_synced_count}
          </Tag>
        </span>
        <Tag color={info.skills_installed_count ? "teal" : ""}>
          Skills 已装 {info.skills_error ? "—" : info.skills_installed_count}
        </Tag>
      </div>
    );
  }
  function extensionButton(a: AgentItem) {
    return (
      <button
        className="ext-open"
        title={
          ["mock", "qwenwork-ma"].includes(a.id)
            ? "不支持本机文件同步，仅可管理注册表与预览"
            : undefined
        }
        onClick={() => openExtension(a.id)}
      >
        <Blocks xmlns={undefined} />
        MCP 与技能
      </button>
    );
  }
  const [testing, test] = useState<Record<string, boolean>>({});
  const [reports, report] = useState<Record<string, SmokeResult>>({});
  async function smoke(a: AgentItem) {
    test((state) => ({ ...state, [a.id]: true }));
    try {
      const result = await api<SmokeResult>("agents/" + a.id + "/test", "POST");
      report((prev) => ({ ...prev, [a.id]: result }));
    } catch (e) {
      notify(e);
    } finally {
      test((state) => ({ ...state, [a.id]: false }));
    }
  }
  function smokeButton(a: AgentItem) {
    return (
      <button
        disabled={testing[a.id] || isBusy(a)}
        title="仅向底座发出固定测试请求，不向 IM 发送消息"
        onClick={() => smoke(a)}
      >
        {testing[a.id] ? "测试中…" : "冒烟测试"}
      </button>
    );
  }
  function smokeReport(a: AgentItem) {
    const result = reports[a.id];
    return (
      result && (
        <div
          role="status"
          className={"host-note " + (result.ok ? "success" : "failure")}
        >
          {result.ok
            ? result.model_used +
              " · " +
              result.latency_ms +
              " ms · " +
              result.reply_preview
            : result.error}
        </div>
      )
    );
  }
  const [edit, setEdit] = useState<AgentItem>();
  const [modelEditor, setModelEditor] = useState<ModelEditor>();
  const [manage, setManage] = useState<string>();
  const [confirm, setConfirm] = useState<Confirmation>();
  const [pending, setPending] = useState<Record<string, boolean>>({});
  const isBusy = (a: AgentItem) => !!(pending.probe || pending[a.id]);
  const busy = Object.values(pending).some(Boolean);
  const { items } = data;
  const running = runningAgents(data);
  const managed = items.find((a) => a.id === manage && a.linked);
  async function action(
    op: "start" | "stop" | "unlink" | "probe",
    a?: AgentItem,
    force = false,
  ) {
    const key = a?.id ?? "probe";
    setPending((state) => ({ ...state, [key]: true }));
    try {
      if (!a) {
        await api("agents/probe", "POST");
        notify("已完成探测");
      } else {
        const path = "agents/" + a.id + "/";
        if (op === "unlink")
          await api(path + "link" + (force ? "?force=true" : ""), "DELETE");
        else await api(path + op, "POST");
        notify(
          a.display_name +
            {
              start: " 已启动",
              stop: " 已停止",
              unlink: " 已解除链接",
              probe: "",
            }[op],
        );
      }
      setConfirm(undefined);
    } catch (e) {
      if (
        a &&
        e instanceof ApiError &&
        e.code === "AGENT_HAS_BOUND_CONNECTORS"
      ) {
        setConfirm({
          title: "解除链接和连接器绑定",
          confirm: "确认全部解绑",
          message:
            "解除 " +
            a.display_name +
            " 的链接将同时解绑" +
            (e.payload.bound_connector_ids as string[])
              .map((id) => names[id])
              .join("、") +
            "。这些连接器将暂停代回。",
          run: () => action("unlink", a, true),
        });
      } else {
        setConfirm(undefined);
        notify(e);
      }
    } finally {
      load();
      setPending((state) => ({ ...state, [key]: false }));
    }
  }
  const other = items.filter(
    (a) =>
      !running.some((agent) => agent.id === a.id) && a.status !== "running",
  );
  const uninstalled = other.filter(
    (a) => a.status === "uninstalled" && a.auth_status !== "broken",
  );
  const ready = other.filter((a) => !uninstalled.includes(a));
  function grid(agents: AgentItem[]) {
    return (
      <div className="agent-grid">
        {[...agents]
          .sort((a, b) => priority[a.status] - priority[b.status])
          .map((a) => {
            const busy = isBusy(a);
            const ma = a.id === "qwenwork-ma";
            const config = a.link_config;
            const remote = a.ma_info.remote_agent;
            const protocols = Array.from(
              new Set([
                ...a.supported_protocols,
                ...(config ? [config.protocol] : []),
              ]),
            );
            return (
              <section className={"card agent-card " + a.status} key={a.id}>
                <div className="row wrap agent-header">
                  <AgentIcon agentId={a.id} />
                  <h2>{a.display_name}</h2>
                  <Tag color={colors[a.status]}>{statusLabels[a.status]}</Tag>
                </div>
                {ma ? (
                  <>
                    <div className="row wrap">
                      <small>云端 OpenAPI</small>
                      <TokenStatus source={a.token_source} />
                    </div>
                    {config && (
                      <small>
                        {remote?.name} · v{remote?.version}
                        {a.token_source === "env" && " · " + config.token_env_var}
                      </small>
                    )}
                  </>
                ) : a.id === "mock" ? (
                  <small>内置演示底座</small>
                ) : (
                  <Detection agent={a} />
                )}
                {smokeReport(a)}
                {protocols.length > 0 && (
                  <div className="row wrap agent-protocols">
                    {protocols.map((p) => (
                      <ProtocolTag
                        key={p}
                        protocol={p}
                        mode={
                          p === "cli"
                            ? config?.cli_mode || a.recommended_cli_mode
                            : null
                        }
                        selected={p === config?.protocol}
                      />
                    ))}
                    {!config && a.supported_cli_modes.length > 1 && (
                      <small>亦支持单次执行</small>
                    )}
                  </div>
                )}
                {a.linked && (
                  <div className="row wrap agent-models">
                    <ModelTags agent={a} />
                    <button
                      className="link"
                      disabled={busy}
                      onClick={() => setModelEditor({ agent: a })}
                    >
                      配置模型
                    </button>
                  </div>
                )}
                {a.linked && (
                  <div className="row wrap agent-owners">
                    <Chips ids={a.bound_connectors} />
                    <button className="link" onClick={() => setManage(a.id)}>
                      + 绑定连接器
                    </button>
                  </div>
                )}
                {(config?.last_error ||
                  (a.status === "detected" && a.reason)) && (
                  <div className="host-note failure">
                    {config?.last_error || a.reason}
                  </div>
                )}
                {counts(a)}
                <div className="row wrap agent-footer">
                  {a.linked ? (
                    <>
                      <button
                        className="primary"
                        disabled={busy}
                        onClick={() => action("start", a)}
                      >
                        <Play />
                        {a.status === "error" ? "重新启动" : "启动"}
                      </button>
                      {smokeButton(a)}
                      <button disabled={busy} onClick={() => setEdit(a)}>
                        编辑
                      </button>
                      <button
                        className="ghost"
                        disabled={busy}
                        onClick={() => {
                          if (a.token_source === "local_encrypted")
                            setConfirm({
                              title: "解除链接并清除本地 Token",
                              message: "解除链接将删除此底座在当前工作区加密保存的 Token。",
                              confirm: "确认解除链接",
                              run: () => action("unlink", a),
                            });
                          else void action("unlink", a);
                        }}
                      >
                        <Unlink />
                        解绑
                      </button>
                    </>
                  ) : (
                    <button
                      disabled={busy}
                      className={a.status === "detected" ? "primary" : ""}
                      onClick={() => setEdit(a)}
                    >
                      {a.status === "detected" ? "配置链接" : "手动指定路径"}
                    </button>
                  )}
                  {extensionButton(a)}
                </div>
              </section>
            );
          })}
      </div>
    );
  }
  return (
    <>
      <Heading
        title="Agent 底座"
        subtitle="统一托管本机 App Server、ACP、CLI 与千问办公 MA。可同时运行多个 Agent，每个 IM 连接器仅交给一个实例代回。"
      >
        <button onClick={() => action("probe")} disabled={busy}>
          <RefreshCw className={pending.probe ? "spin" : ""} />
          重新探测
        </button>
      </Heading>
      {params?.get("from") === "registry" && dismissed !== params && (
        <div className="host-note ext-migration" role="status">
          MCP 与技能已整合到各 Agent 底座配置中，请在下方 Agent 卡片点击「MCP
          与技能」管理。
          <button
            className="icon ghost"
            aria-label="关闭提示"
            onClick={() => dismiss(params)}
          >
            <X />
          </button>
        </div>
      )}
      {selected && (
        <AgentExtensionsModal
          key={selected.id}
          agent={selected}
          rev={rev}
          initialTab={
            params?.get("agent") === selected.id &&
            params.get("tab") === "skills"
              ? "skills"
              : "mcp"
          }
          onClose={() => openExtension("")}
          onChange={loadSummary}
        />
      )}
      {running.length > 0 ? (
        <section className="running-agents">
          <h2>
            运行中 Agent ({running.length}){" "}
            <Tag color="green">
              {running.reduce(
                (count, a) => count + a.bound_connectors.length,
                0,
              )}{" "}
              个连接器可路由
            </Tag>
          </h2>
          <div className="running-agent-grid">
            {running.map((active) => {
              const runningItem = items.find((a) => a.id === active.id);
              const alert = runningItem?.ma_info.last_action_required;
              return (
                <section key={active.id} className="card host-banner">
                  <div className="host-running">
                    <small className="row">
                      <span className="dot" />
                      当前运行
                    </small>
                    <RunningAgent
                      agent={active}
                      icon={<AgentIcon agentId={active.id} />}
                    />
                    {runningItem?.id === "codex" && (
                      <Detection agent={runningItem} />
                    )}
                  </div>
                  <div className="host-managed">
                    <small>已绑定渠道</small>
                    <div className="row wrap">
                      <Chips ids={active.bound_connectors} />
                    </div>
                    {runningItem && counts(runningItem)}
                  </div>
                  <div className="row wrap">
                    {runningItem && (
                      <button
                        onClick={() => setModelEditor({ agent: runningItem })}
                      >
                        <SlidersHorizontal />
                        配置双模型
                      </button>
                    )}
                    <button onClick={() => setManage(active.id)}>
                      <Cable />
                      管理连接器
                    </button>
                    {runningItem && extensionButton(runningItem)}
                    {runningItem && smokeButton(runningItem)}
                  </div>
                  <div className="host-danger">
                    <button
                      className="stop-agent"
                      disabled={!runningItem || isBusy(runningItem)}
                      onClick={() => action("stop", runningItem)}
                    >
                      <Square />
                      停止运行
                    </button>
                  </div>
                  {runningItem && smokeReport(runningItem)}
                  {runningItem?.link_config?.last_error && (
                    <div className="host-note failure">
                      {runningItem.link_config.last_error}
                    </div>
                  )}
                  {alert && (
                    <div role="alert" className="host-note">
                      {clock(alert.at_ms)} 触发人工确认，未外发。{alert.summary}{" "}
                      · 详见审计日志
                    </div>
                  )}
                </section>
              );
            })}
          </div>
        </section>
      ) : (
        <div className="host-note">
          当前分身暂无运行中的
          Agent，所有入站消息将暂停代回。请在下方启动已链接的 Agent。
        </div>
      )}
      <h2>可用与已安装底座 ({ready.length})</h2>
      {grid(ready)}
      {!!uninstalled.length && (
        <details className="agent-uninstalled-group">
          <summary>
            未安装底座 ({uninstalled.length}){" "}
            <small>
              {uninstalled
                .slice(0, 3)
                .map((a) => a.display_name)
                .join("、")}
              {uninstalled.length > 3 ? "…" : ""}
            </small>
          </summary>
          {grid(uninstalled)}
        </details>
      )}
      {edit && (
        <LinkAgentModal
          agent={edit}
          onTokenCleared={(agent) => {
            setEdit(agent);
            load();
          }}
          onClose={() => setEdit(undefined)}
          onSaved={(next) => {
            setEdit(undefined);
            setModelEditor(next);
            load();
          }}
        />
      )}
      {modelEditor && (
        <DualModelModal
          {...modelEditor}
          onClose={() => setModelEditor(undefined)}
          onSaved={() => {
            setModelEditor(undefined);
            load();
          }}
        />
      )}
      {managed && (
        <ManageConnectors
          agent={managed}
          rev={rev}
          onClose={() => setManage(undefined)}
          refresh={load}
        />
      )}
      {confirm && (
        <ConfirmModal
          title={confirm.title}
          confirm={confirm.confirm}
          busy={busy}
          onClose={() => setConfirm(undefined)}
          onConfirm={confirm.run}
        >
          {confirm.message}
        </ConfirmModal>
      )}
    </>
  );
}
