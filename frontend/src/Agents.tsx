import { useRef, useState, type FormEvent } from "react";
import {
  Bot,
  Cable,
  Cloud,
  Play,
  RefreshCw,
  SlidersHorizontal,
  Square,
  SquareTerminal,
  Unlink,
} from "lucide-react";
import {
  AgentItem,
  AgentList,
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

function LinkAgentModal({
  agent: a,
  onClose,
  onSaved,
}: {
  agent: AgentItem;
  onClose: () => void;
  onSaved: (next?: ModelEditor) => void;
}) {
  const config = a.link_config;
  const ma = a.id === "qwenwork-ma";
  const local = !ma && a.id !== "mock";
  const [protocol, choose] = useState<Protocol>(
    config?.protocol || a.recommended_protocol || "cli",
  );
  const [test, setTest] = useState<HandshakeResult>();
  const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState(false);
  const testButton = useRef<HTMLButtonElement>(null);
  const [changed, setChanged] = useState(
    !config && (ma || a.status === "uninstalled"),
  );
  const catalog = useModelCatalog(a);
  const [models, setModels] = useState<ModelSlots>({
    reply_model: a.reply_model,
    graph_model: a.graph_model,
  });
  const [configured, setConfigured] = useState<boolean | null>(
    a.token_configured,
  );
  const [otherPath, setOtherPath] = useState(false);
  const [remote, setRemote] = useState(config?.remote_agent_id || "");
  const envName = config?.token_env_var || a.ma_info.default_token_env_var;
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
            token_env_var: field("env"),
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
        if (ma) setConfigured(result.token_configured ?? null);
      }
    } catch (error) {
      const info = error instanceof ApiError ? error.payload : {};
      catalog.replace(
        undefined,
        "连接验证失败，未能获取模型列表。请检查参数后重试。",
      );
      if (typeof info.token_configured === "boolean")
        setConfigured(info.token_configured);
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
      onClose={() => {
        if (!busy) onClose();
      }}
    >
      <form
        className="form link-agent"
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
            {(local ? localProtocols : a.supported_protocols).map((p) => {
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
                  defaultValue={config?.binary_path || a.path || ""}
                  required={!a.path}
                  onChange={(e) =>
                    setOtherPath(!!e.target.value && e.target.value !== a.path)
                  }
                  placeholder="输入本机可执行文件路径"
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
                  defaultValue={config?.reasoning_effort}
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
                  defaultValue={(
                    config?.env_passthrough ?? a.env_passthrough_defaults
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
              <label>
                <span className="row wrap">
                  Token 环境变量名（token_env_var）
                  <TokenStatus configured={configured} />
                </span>
                <input
                  name="env"
                  required
                  defaultValue={envName}
                  pattern="[A-Z_][A-Z0-9_]*"
                  maxLength={64}
                  spellCheck={false}
                  onChange={(e) =>
                    setConfigured(
                      e.target.value === envName ? a.token_configured : null,
                    )
                  }
                />
                <small className="credential-note">
                  仅填写服务端变量名，如 MA_WORKSPACE_TOKEN。严禁粘贴明文
                  Token。请在启动服务前注入凭据。
                </small>
              </label>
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
                defaultValue={config?.timeout_sec ?? 45}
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
          <div className="row wrap host-actions">
            <button ref={testButton} value="test">
              {ma ? "测试连接" : "测试握手"}
            </button>
            <button value="save" className="primary">
              {busy ? "验证中…" : config ? "验证并保存" : "测试握手并链接"}
            </button>
          </div>
        </fieldset>
      </form>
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
    <Modal title={"管理连接器 · " + agent.display_name} onClose={onClose}>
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
export default function Agents({ rev }: RevProps) {
  const [data, load] = useData<AgentList>("agents", rev);
  const [edit, setEdit] = useState<AgentItem>();
  const [modelEditor, setModelEditor] = useState<ModelEditor>();
  const [manage, setManage] = useState<string>();
  const [confirm, setConfirm] = useState<Confirmation>();
  const [pending, setPending] = useState("");
  const busy = !!pending;
  if (!data) return <Loading />;
  const { items, active_agent: active } = data;
  const managed = items.find((a) => a.id === manage && a.linked);
  const runningItem = items.find((a) => a.id === active?.id);
  const alert = runningItem?.ma_info.last_action_required;
  async function action(
    op: "start" | "stop" | "unlink" | "probe",
    a?: AgentItem,
    force = false,
  ) {
    setPending(op);
    try {
      if (!a) {
        await api("agents/probe", "POST");
        notify("已完成探测");
      } else {
        const path = "agents/" + a.id + "/";
        if (op === "unlink")
          await api(path + "link" + (force ? "?force=true" : ""), "DELETE");
        else
          await api(
            path + op,
            "POST",
            op === "start" ? { switch: force } : undefined,
          );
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
        e.code === "TWIN_AGENT_ALREADY_RUNNING"
      ) {
        setConfirm({
          title: "切换运行中的 Agent",
          confirm: "停止旧 Agent 并切换",
          message:
            "每个分身同时只能运行一个 Agent。将先停止 " +
            e.payload.running_agent_name +
            "，再启动 " +
            a.display_name +
            "。切出千问办公 MA 时会取消在途轮次。如果启动失败，新 Agent 将标记为异常，代回暂停。",
          run: () => action("start", a, true),
        });
      } else if (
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
      setPending("");
    }
  }
  return (
    <>
      <Heading
        title="Agent 底座"
        subtitle="统一托管本机 ACP、CLI 与千问办公 MA。每个分身同时只能运行一个 Agent。"
      >
        <button onClick={() => action("probe")} disabled={busy}>
          <RefreshCw className={pending === "probe" ? "spin" : ""} />
          重新探测
        </button>
      </Heading>
      {active ? (
        <section className="card host-banner">
          <div className="host-running">
            <small>当前运行</small>
            <RunningAgent agent={active} />
          </div>
          <div className="host-managed">
            <small>已管理连接器</small>
            <div className="row wrap">
              <Chips ids={active.bound_connectors} />
            </div>
          </div>
          <div className="row wrap">
            {runningItem && (
              <button onClick={() => setModelEditor({ agent: runningItem })}>
                <SlidersHorizontal />
                配置双模型
              </button>
            )}
            <button onClick={() => setManage(active.id)}>
              <Cable />
              管理连接器
            </button>
            <button
              className="stop-agent"
              disabled={busy}
              onClick={() => action("stop", runningItem)}
            >
              <Square />
              停止运行
            </button>
          </div>
          {alert && (
            <div role="alert" className="host-note">
              {clock(alert.at_ms)} 触发人工确认，未外发。{alert.summary} ·
              详见审计日志
            </div>
          )}
        </section>
      ) : (
        <div className="host-note">
          当前分身暂无运行中的
          Agent，所有入站消息将暂停代回。请在下方启动已链接的 Agent。
        </div>
      )}
      <div className="agent-grid">
        {[...items]
          .sort((a, b) => priority[a.status] - priority[b.status])
          .map((a) => {
            const ma = a.id === "qwenwork-ma";
            const config = a.link_config;
            const running = a.status === "running";
            const path = config?.binary_path || a.path || "";
            const remote = a.ma_info.remote_agent;
            const Icon = ma ? Cloud : a.id === "mock" ? Bot : SquareTerminal;
            const protocols = Array.from(
              new Set([
                ...a.supported_protocols,
                ...(config ? [config.protocol] : []),
              ]),
            );
            return (
              <section className={"card agent-card " + a.status} key={a.id}>
                <div className="row wrap agent-header">
                  <span className={"agent-icon " + (ma ? "cloud" : "")}>
                    <Icon size={19} />
                  </span>
                  <h2>{a.display_name}</h2>
                  <Tag color={colors[a.status]}>
                    {running && <span className="dot" />}
                    {statusLabels[a.status]}
                  </Tag>
                </div>
                {ma ? (
                  <>
                    <div className="row wrap">
                      <small>云端 OpenAPI</small>
                      <TokenStatus configured={a.token_configured} />
                    </div>
                    {config && (
                      <small>
                        {remote?.name} · v{remote?.version} ·{" "}
                        {config.token_env_var}
                      </small>
                    )}
                  </>
                ) : a.id === "mock" ? (
                  <small>内置演示底座</small>
                ) : path ? (
                  <div className="row agent-path">
                    <small title={path}>{path}</small>
                    {a.version && <small>v{a.version}</small>}
                  </div>
                ) : (
                  <small>未在本机 PATH 中识别</small>
                )}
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
                <div className="row wrap agent-footer">
                  {a.linked ? (
                    <>
                      {running ? (
                        <>
                          <button
                            className="stop-agent"
                            disabled={busy}
                            onClick={() => action("stop", a)}
                          >
                            <Square />
                            停止
                          </button>
                          <button onClick={() => setManage(a.id)}>
                            管理连接器
                          </button>
                        </>
                      ) : (
                        <button
                          className="primary"
                          disabled={busy}
                          onClick={() => action("start", a)}
                        >
                          <Play />
                          {a.status === "error" ? "重新启动" : "启动"}
                        </button>
                      )}
                      <button
                        disabled={running || busy}
                        title={running ? "需先停止" : undefined}
                        onClick={() => setEdit(a)}
                      >
                        编辑
                      </button>
                      <button
                        className="ghost"
                        disabled={running || busy}
                        title={running ? "需先停止" : undefined}
                        onClick={() => action("unlink", a)}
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
                </div>
              </section>
            );
          })}
      </div>
      {edit && (
        <LinkAgentModal
          agent={edit}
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
