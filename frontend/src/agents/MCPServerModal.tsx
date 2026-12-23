import { useState, useRef, useEffect, type FormEvent } from "react";
import {
  KeyRound,
  Plus,
  Trash2,
  ShieldCheck,
  Network,
  ShieldOff,
} from "lucide-react";
import {
  McpHeadersEditor,
  McpJsonPasteBox,
  McpOAuthPanel,
  type Header,
} from "../mcp/McpFormParts";
import { useMcpOAuth } from "../mcp/useOAuthFlow";
import { api, notify, Modal, Tag, Tabs, type AgentItem } from "../ui";
import {
  authTypes,
  transports,
  scopes,
  type Mcp,
  type Probe,
  type Scope,
} from "./extensions";

const endpoint = "registry/mcp";
const empty: Mcp = {
  id: "",
  scope: "workspace",
  display_name: "",
  description: "",
  enabled: true,
  transport: "streamable-http",
  url: "",
  command: "",
  args: [],
  env_refs: {},
  auth_type: "none",
  api_key_header: "X-API-Key",
  headers: [],
  secret_configured: false,
};
const authInfo = {
  none: [ShieldOff, "公开或本机免鉴权服务"],
  bearer: [KeyRound, "通过 Authorization 发送令牌"],
  api_key: [Network, "通过指定请求头发送密钥"],
  oauth: [ShieldCheck, "浏览器授权与自动刷新"],
} as const;
type Imported = { raw_json: string; selected_server?: string };
type Parsed = {
  candidates: {
    name: string;
    transport: Mcp["transport"];
    header_count: number;
  }[];
  recommended_server: string;
  selected_server?: string;
  config?: Mcp;
};
function draftFrom(item: Mcp) {
  const headers: Header[] = item.headers.map(({ name, configured }) => ({
    name,
    value: "",
    configured,
  }));
  return {
    id: item.id,
    display_name: item.display_name,
    description: item.description,
    enabled: item.enabled,
    scope: item.scope,
    transport: item.transport,
    url: item.url,
    command: item.command,
    args: item.args.join("\n"),
    env: Object.entries(item.env_refs),
    headers,
    auth_type: item.auth_type,
    api_key_header: item.api_key_header,
    key: "",
    clear_secret: false,
    secret_configured: item.secret_configured,
    imported: undefined as Imported | undefined,
  };
}

export function ProbeResult({ result }: { result: Probe }) {
  const meta = result.oauth_discovery;
  return (
    <div
      className={"host-note ext-result " + (result.ok ? "success" : "failure")}
      role="status"
    >
      <b>
        {result.message} · {result.latency_ms} ms
      </b>
      {meta && (
        <small>
          授权域名 {meta.authorization_servers.join("、") || "—"} · 权限范围{" "}
          {meta.scopes_supported.join("、") || "—"}
        </small>
      )}
      {!!result.tools.length && (
        <details>
          <summary>工具清单 ({result.tools.length})</summary>
          {result.tools.map((tool) => (
            <div key={tool.name}>
              <code>{tool.name}</code> {tool.description}
            </div>
          ))}
        </details>
      )}
    </div>
  );
}

export function MCPServerModal({
  agent,
  item,
  twinId,
  supportsSync,
  focusAuthorization,
  onClose,
  refresh,
  onSaved,
}: {
  agent: AgentItem;
  item?: Mcp;
  onSaved?: (item: Mcp) => void;
  twinId: string;
  supportsSync: boolean;
  focusAuthorization?: boolean;
  onClose: () => void;
  refresh: () => void;
}) {
  const [saved, setSaved] = useState(item);
  const [d, setDraft] = useState(() => draftFrom(item || empty));
  const [dirty, setDirty] = useState(false);
  const [tab, setTab] = useState("填写配置");
  const [raw, paste] = useState("");
  const [parsed, setParsed] = useState<Parsed>();
  const [selected, choose] = useState("");
  const [sync, setSync] = useState(supportsSync);
  const [include, setInclude] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, showResult] = useState(item?.last_probe);
  const [error, setError] = useState("");
  const local = d.transport === "stdio";
  const auth = d.auth_type;
  const needsKey = auth === "api_key" || auth === "bearer";
  const oauth = item?.oauth ?? saved?.oauth;
  const authPanel = useRef<HTMLDivElement>(null);
  const feedback = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (focusAuthorization || (saved !== item && saved?.auth_type === "oauth"))
      authPanel.current?.scrollIntoView({ block: "center" });
  }, [focusAuthorization, saved]);
  useEffect(() => {
    if (error || result) feedback.current?.scrollIntoView({ block: "center" });
  }, [error, result]);
  const flow = useMcpOAuth(
    d.scope,
    d.id,
    { twin_id: twinId, oauth },
    refresh,
    () => void test(true),
    () => showResult(undefined),
  );
  function edit(patch: Partial<typeof d>) {
    if (
      d.imported &&
      (patch.url !== undefined || patch.api_key_header !== undefined)
    ) {
      patch = {
        ...patch,
        imported: undefined,
        secret_configured: false,
        clear_secret: true,
        key: "",
      };
    }
    setDraft({ ...d, ...patch });
    setDirty(true);
    showResult(undefined);
    setError("");
  }
  function payload() {
    const { key, secret_configured, env, args, ...fields } = d;
    const refs = Object.fromEntries(env);
    if (local && Object.keys(refs).length !== env.length)
      throw new Error("环境变量名称不能重复");
    return {
      ...fields,
      auth_type: local ? "none" : auth,
      url: local ? "" : d.url,
      command: local ? d.command : "",
      args: local
        ? args
            .split(args.includes("\n") ? /\n/ : /\s+/)
            .map((v) => v.trim())
            .filter(Boolean)
        : [],
      env_refs: local ? refs : {},
      headers: local ? [] : d.headers,
      ...(needsKey && !local
        ? { [auth === "bearer" ? "bearer_token" : "api_key"]: key }
        : {}),
      ...(local ? { clear_secret: true } : {}),
    };
  }
  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (e) {
      setError(e instanceof Error ? e.message : "请求失败");
    } finally {
      setBusy(false);
    }
  }
  async function test(useSaved = false) {
    await run(async () => {
      const result = await api<Probe>(
        endpoint + "/test",
        "POST",
        useSaved
          ? { id: d.id, scope: d.scope }
          : { ...payload(), use_saved: !!saved },
      );
      showResult(result);
      refresh();
    });
  }
  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (
      (e.nativeEvent as SubmitEvent).submitter?.getAttribute("value") === "test"
    )
      return test();
    await run(async () => {
      const body = payload();
      const response = await api<{ item: Mcp }>(
        endpoint + (saved ? "/" + d.scope + "/" + d.id : ""),
        saved ? "PUT" : "POST",
        body,
      );
      setSaved(response.item);
      onSaved?.(response.item);
      setDraft(draftFrom(response.item));
      setDirty(false);
      paste("");
      setParsed(undefined);
      refresh();
      if (sync) {
        try {
          await api(
            "agents/" + agent.id + "/mcps/" + d.scope + "/" + d.id + "/sync",
            "POST",
            { include_secrets: include && auth !== "oauth" && !local },
          );
        } catch (e) {
          throw new Error(
            "配置已保存，同步失败。" +
              (e instanceof Error ? e.message : "请重试"),
          );
        }
        refresh();
      }
      notify(sync ? "已保存并同步到 " + agent.display_name : "已保存 MCP 服务");
      if (auth !== "oauth" || response.item.oauth?.state === "authorized")
        onClose();
    });
  }
  async function apply() {
    await run(async () => {
      const imported = {
        raw_json: raw,
        selected_server: selected || undefined,
      };
      const next = await api<Parsed>(
        endpoint + "/parse-json",
        "POST",
        imported,
      );
      if (!next.config) {
        setParsed(next);
        choose(next.recommended_server);
        return;
      }
      const incoming = draftFrom(next.config);
      edit({
        ...incoming,
        scope: d.scope,
        id: saved?.id || incoming.id,
        imported: { ...imported, selected_server: next.selected_server },
        clear_secret: !incoming.secret_configured,
      });
      setInclude(false);
      setTab("填写配置");
    });
  }
  const locked = busy || flow.busy;
  return (
    <Modal
      title={(saved ? "编辑" : "添加") + " MCP 服务"}
      onClose={() => {
        if (!locked) onClose();
      }}
    >
      <div className="form mcp-form ec-layout">
        <Tabs
          tabs={["填写配置", "JSON 配置"]}
          current={tab}
          onChange={(v) => {
            if (!locked) {
              setTab(v);
              setError("");
            }
          }}
        />
        {tab === "JSON 配置" ? (
          <div className="stack">
            <McpJsonPasteBox
              received={!!raw}
              reading={locked}
              replace={(value) => {
                paste(value);
                setParsed(undefined);
                choose("");
                setError("");
              }}
            />
            <small>
              粘贴 mcpServers
              或单个服务对象。请核对导入的命令和参数，环境变量仅支持引用。
            </small>
            {parsed && (
              <div
                className="stack ec-choices"
                role="radiogroup"
                aria-label="选择 MCP 服务"
              >
                <b>选择要导入的服务</b>
                {parsed.candidates.map((c) => (
                  <label className="ec-radio" key={c.name}>
                    <input
                      type="radio"
                      name="server"
                      checked={selected === c.name}
                      onChange={() => choose(c.name)}
                    />
                    <span>
                      {c.name}{" "}
                      {c.name === parsed.recommended_server && <Tag>推荐</Tag>}
                      <small>
                        {transports[c.transport]} · {c.header_count} 个请求头
                      </small>
                    </span>
                  </label>
                ))}
              </div>
            )}
            {error && (
              <div role="alert" className="host-note failure">
                {error}
              </div>
            )}
            <div className="modal-sticky-actions">
              <button
                className="primary"
                disabled={locked || !raw}
                onClick={apply}
              >
                导入到表单
              </button>
            </div>
          </div>
        ) : (
          <form autoComplete="off" className="stack" onSubmit={save}>
            <fieldset disabled={locked} className="stack">
              <div className="pair">
                <label>
                  名称
                  <input
                    maxLength={120}
                    value={d.display_name}
                    onChange={(e) => edit({ display_name: e.target.value })}
                    placeholder="可选，留空显示服务标识"
                  />
                </label>
                <label>
                  服务标识
                  <input
                    required
                    readOnly={!!saved}
                    maxLength={64}
                    pattern="[a-zA-Z0-9][a-zA-Z0-9_\-]{0,63}"
                    value={d.id}
                    onChange={(e) => edit({ id: e.target.value })}
                    placeholder="docs-search"
                  />
                </label>
              </div>
              <div className="ec-endpoint">
                <label>
                  作用域
                  <select
                    disabled={!!saved}
                    value={d.scope}
                    onChange={(e) => edit({ scope: e.target.value as Scope })}
                  >
                    {Object.entries(scopes).map(([k, v]) => (
                      <option key={k} value={k}>
                        {v}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  说明
                  <input
                    maxLength={400}
                    value={d.description}
                    onChange={(e) => edit({ description: e.target.value })}
                    placeholder="可选，简述服务用途"
                  />
                </label>
              </div>
              <div className="ec-endpoint">
                <label>
                  传输方式
                  <select
                    value={d.transport}
                    onChange={(e) => {
                      edit({
                        transport: e.target.value as Mcp["transport"],
                        imported: undefined,
                      });
                      setInclude(false);
                    }}
                  >
                    {Object.entries(transports).map(([k, v]) => (
                      <option key={k} value={k}>
                        {v}
                      </option>
                    ))}
                  </select>
                </label>
                {local ? (
                  <label>
                    启动命令
                    <input
                      required
                      pattern="[a-zA-Z0-9_.\/+\-]+"
                      placeholder="uvx"
                      value={d.command}
                      onChange={(e) => edit({ command: e.target.value })}
                    />
                  </label>
                ) : (
                  <label>
                    请求地址
                    <input
                      type="url"
                      required
                      maxLength={2048}
                      spellCheck={false}
                      placeholder="https://mcp.example.com/mcp"
                      value={d.url}
                      onChange={(e) => edit({ url: e.target.value })}
                    />
                  </label>
                )}
              </div>
              {local ? (
                <>
                  <label>
                    启动参数
                    <textarea
                      rows={3}
                      value={d.args}
                      onChange={(e) => edit({ args: e.target.value })}
                      placeholder="空格分隔，含空格的参数请每行填一条"
                    />
                  </label>
                  <div className="row kb-between">
                    <b>环境变量引用</b>
                    <button
                      type="button"
                      className="link"
                      onClick={() => edit({ env: [...d.env, ["", ""]] })}
                    >
                      <Plus />
                      添加一行
                    </button>
                  </div>
                  {d.env.map(([key, value], i) => (
                    <div key={i} className="ec-header-row">
                      <input
                        aria-label="环境变量名"
                        required
                        value={key}
                        onChange={(e) =>
                          edit({
                            env: d.env.map((r, j) =>
                              j === i ? [e.target.value, value] : r,
                            ),
                          })
                        }
                      />
                      <input
                        required
                        aria-label="环境变量引用"
                        value={value}
                        placeholder={"${ENV_VAR}"}
                        onChange={(e) =>
                          edit({
                            env: d.env.map((r, j) =>
                              j === i ? [key, e.target.value] : r,
                            ),
                          })
                        }
                      />
                      <button
                        className="icon ghost"
                        aria-label="移除变量"
                        type="button"
                        onClick={() =>
                          edit({ env: d.env.filter((_, n) => n !== i) })
                        }
                      >
                        <Trash2 />
                      </button>
                    </div>
                  ))}
                  <small>
                    测试会在本机启动该命令。仅运行可信服务，请勿把密钥写入参数。
                  </small>
                </>
              ) : (
                <>
                  <small className="ec-url-help">
                    仅支持 HTTPS 或本机回环地址，不含账号、查询参数和片段。
                  </small>
                  <div>
                    <b>鉴权方式</b>
                    <div
                      className="pair ec-auth"
                      role="radiogroup"
                      aria-label="鉴权方式"
                    >
                      {(Object.keys(authTypes) as Mcp["auth_type"][]).map(
                        (type) => {
                          const [Icon, desc] = authInfo[type];
                          return (
                            <label key={type} className="ec-radio">
                              <input
                                name="auth_type"
                                type="radio"
                                checked={auth === type}
                                value={type}
                                onChange={() => {
                                  edit({
                                    auth_type: type,
                                    key: "",
                                    clear_secret: true,
                                    imported: undefined,
                                  });
                                  setInclude(false);
                                }}
                              />
                              <span>
                                <b className="row">
                                  <Icon size={16} />
                                  {authTypes[type]}
                                </b>
                                <small>{desc}</small>
                              </span>
                            </label>
                          );
                        },
                      )}
                    </div>
                  </div>
                  {needsKey && (
                    <>
                      <div className={auth === "api_key" ? "pair" : ""}>
                        {auth === "api_key" && (
                          <label>
                            密钥请求头名
                            <input
                              required
                              value={d.api_key_header}
                              onChange={(e) =>
                                edit({ api_key_header: e.target.value })
                              }
                            />
                          </label>
                        )}
                        <label>
                          {auth === "bearer" ? "Bearer Token" : "API Key"}
                          <input
                            type="password"
                            maxLength={4096}
                            autoComplete="new-password"
                            value={d.key}
                            placeholder={
                              d.secret_configured && !d.clear_secret
                                ? "已设置，留空不修改"
                                : "输入密钥"
                            }
                            onChange={(e) =>
                              edit({ key: e.target.value, clear_secret: false })
                            }
                          />
                        </label>
                      </div>
                      <div className="row wrap kb-between ec-url-help">
                        <small>
                          {auth === "api_key"
                            ? "Authorization 自动添加 Bearer 前缀。"
                            : "使用 Authorization 请求头发送。"}
                        </small>
                        {d.secret_configured && !d.clear_secret && (
                          <button
                            className="link"
                            type="button"
                            onClick={() =>
                              edit({ clear_secret: true, key: "" })
                            }
                          >
                            清除密钥
                          </button>
                        )}
                      </div>
                    </>
                  )}
                  <McpHeadersEditor headers={d.headers} change={edit} generic />
                </>
              )}
              <label className="kb-check">
                <input
                  type="checkbox"
                  checked={d.enabled}
                  onChange={(e) => edit({ enabled: e.target.checked })}
                />
                在配置投影中启用
              </label>
            </fieldset>
            {!local && auth === "oauth" && (
              <div ref={authPanel} className="stack ec-health">
                <div className="row">
                  <b>OAuth 2.0 授权</b>
                  <Tag
                    color={oauth?.state === "authorized" ? "green" : "amber"}
                  >
                    {oauth?.state === "authorized"
                      ? "已授权"
                      : oauth?.state === "authorizing"
                        ? "授权中"
                        : oauth?.state === "expired"
                          ? "已过期"
                          : "未授权"}
                  </Tag>
                </div>
                {oauth ? (
                  <McpOAuthPanel
                    inForm
                    auth={oauth}
                    configured={!!saved}
                    dirty={dirty}
                    busy={busy}
                    refresh={refresh}
                    flow={flow}
                    discovery={result?.oauth_discovery}
                  />
                ) : (
                  <small>
                    请先保存服务，再在此发起 OAuth
                    授权。授权成功后自动探测工具。
                  </small>
                )}
              </div>
            )}
            {(error || result) && (
              <div ref={feedback}>
                {result && <ProbeResult result={result} />}
                {error && (
                  <div role="alert" className="host-note failure">
                    {error}
                  </div>
                )}
              </div>
            )}
            <div className="modal-sticky-actions ext-save">
              {supportsSync && (
                <div>
                  <label className="kb-check">
                    <input
                      type="checkbox"
                      checked={sync}
                      onChange={(e) => setSync(e.target.checked)}
                    />
                    保存后同步到 {agent.display_name}
                  </label>
                  {sync &&
                    !local &&
                    auth !== "oauth" &&
                    (needsKey || !!d.headers.length) && (
                      <label className="kb-check">
                        <input
                          type="checkbox"
                          checked={include}
                          onChange={(e) => setInclude(e.target.checked)}
                        />
                        同步鉴权头到本机 Agent 配置（明文）
                      </label>
                    )}
                </div>
              )}
              <button disabled={locked} value="test">
                测试连接
              </button>
              <button className="primary" disabled={locked}>
                {busy ? "处理中…" : sync ? "保存并同步" : "保存"}
              </button>
            </div>
          </form>
        )}
      </div>
    </Modal>
  );
}
