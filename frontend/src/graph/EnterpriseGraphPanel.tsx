import { useEffect, useState } from "react";
import {
  Cable,
  Clipboard,
  Plug,
  RefreshCw,
  ShieldCheck,
  Wrench,
} from "lucide-react";
import { ECHealth } from "../EnterpriseContextCard";
import {
  api,
  commaList,
  Loading,
  notify,
  Tag,
  useData,
  type RevProps,
  type EnterpriseContextConfig,
  type EnterpriseContextStatus,
  type ECProbeResult,
} from "../ui";
import {
  ECConnectorForm,
  ECJsonForm,
  endpoint,
  initDraft,
  lists,
  payload,
  type Draft,
  type EditorProps,
  type ListKey,
} from "./ECConnectorForm";

const states = {
  not_configured: ["未配置", ""],
  configured: ["已配置 · 待检测", ""],
  needs_reauth: ["需重新授权", "amber"],
  connected: ["已连接", "green"],
};
const sources = {
  live_probe: "实时探测",
  cache: "上次缓存",
  unprobed_oauth_proxy: "agy OAuth 托管",
  none: "未获取目录",
};

function Connection({
  status,
  refresh,
  dirty,
}: {
  status: EnterpriseContextStatus;
  refresh: () => void;
  dirty: boolean;
}) {
  const [show, guide] = useState(false);
  const [label, color] = states[status.connection_state];
  const oauth = status.oauth_guide;
  return (
    <section className="card kb-card ec-status">
      <header>
        <h2>
          <ShieldCheck />
          {oauth ? "OAuth 授权" : "API-Key 连接"}
        </h2>
        <Tag color={color}>{label}</Tag>
      </header>
      <div className="form">
        {dirty && <small>此处显示已保存的连接。草稿检测结果见配置区。</small>}
        {status.token_expires_at && (
          <div>
            <small>授权过期时间（北京时间）</small>
            <time dateTime={status.token_expires_at}>
              {status.token_expires_at.slice(0, 19).replace("T", " ")}
            </time>
          </div>
        )}
        <div className="row wrap">
          {oauth && (
            <button
              className="primary"
              aria-expanded={show}
              onClick={() => guide(!show)}
            >
              {status.connection_state === "needs_reauth"
                ? "重新 OAuth 授权"
                : "发起 OAuth 授权"}
            </button>
          )}
          <button onClick={refresh}>
            <RefreshCw />
            刷新状态
          </button>
        </div>
        {oauth && show && (
          <div className="ec-guide stack">
            <b>在本机完成 OAuth 授权</b>
            {!oauth.agy_installed && (
              <small>当前环境未检测到 agy，请先检查终端安装与路径。</small>
            )}
            <div className="row kb-between">
              <code>agy</code>
              <button
                className="link"
                onClick={async () => {
                  try {
                    await navigator.clipboard.writeText("agy");
                    notify("已复制 agy");
                  } catch {
                    notify(new Error("请手动复制 agy"));
                  }
                }}
              >
                <Clipboard />
                复制启动命令
              </button>
            </div>
            <ol>
              {oauth.steps.map((step) => (
                <li key={step}>{step}</li>
              ))}
            </ol>
            <button onClick={refresh}>我已完成授权，刷新状态</button>
          </div>
        )}
        <ECHealth status={status} />
        <div>
          <b>IM 代回</b>{" "}
          <Tag color={status.enabled ? "green" : ""}>
            {status.enabled ? "已启用企业上下文" : "未启用企业上下文"}
          </Tag>
        </div>
        <small>
          代回优先使用本地图谱与实时知识库。此页只检查连接和工具目录，企业图谱正文请在
          EC 控制台查看。
        </small>
      </div>
    </section>
  );
}

function Policy({
  draft: d,
  change,
  probe,
  reload,
  save,
  dirty,
}: EditorProps & {
  probe?: ECProbeResult | null;
  reload: () => void;
  save: () => void;
  dirty: boolean;
}) {
  const allow = commaList(d.allowed_tools);
  const deny = commaList(d.denied_tools);
  function toggle(name: string, white: boolean) {
    const flip = (names: string[]) =>
      names.includes(name) ? names.filter((s) => s !== name) : [...names, name];
    const remove = (names: string[]) => names.filter((s) => s !== name);
    change({
      allowed_tools: (white ? flip(allow) : remove(allow)).join(", "),
      denied_tools: (white ? remove(deny) : flip(deny)).join(", "),
    });
  }
  return (
    <section className="card kb-card ec-tools">
      <header>
        <div className="row wrap">
          <h2>
            <Wrench />
            企业知识工具与权限
          </h2>
          {probe && <Tag>{sources[probe.tools_source]}</Tag>}
        </div>
        <button onClick={reload}>
          <RefreshCw />
          重新加载工具
        </button>
      </header>
      <div className="form">
        {!probe?.tools.length ? (
          <p>
            {probe?.message ??
              "尚未加载工具。完成配置后点击「连接器检测」或「重新加载工具」。"}
          </p>
        ) : (
          <>
            <small>
              工具及判定来自上次检测。编辑权限后请保存并重新检测。
              {!d.enabled && "当前代回未启用 EC。"}
            </small>
            {probe.tools.map((tool) => (
              <div key={tool.name} className="ec-tool">
                <div>
                  <div className="row wrap">
                    <b>{tool.name}</b>
                    <Tag
                      color={
                        tool.policy_status === "allowed" ? "green" : "amber"
                      }
                    >
                      {tool.policy_reason}
                    </Tag>
                  </div>
                  <p>{tool.description || "服务未提供简介"}</p>
                </div>
                {tool.read_only && (
                  <div className="row wrap">
                    <button onClick={() => toggle(tool.name, true)}>
                      {allow.includes(tool.name) ? "移出" : "加入"}白名单
                    </button>
                    <button
                      disabled={tool.name === d.preferred_tool}
                      onClick={() => toggle(tool.name, false)}
                    >
                      {deny.includes(tool.name) ? "移出" : "加入"}黑名单
                    </button>
                    <button
                      disabled={tool.name === d.preferred_tool}
                      onClick={() =>
                        change({
                          preferred_tool: tool.name,
                          denied_tools: deny
                            .filter((s) => s !== tool.name)
                            .join(", "),
                          allowed_tools: allow.length
                            ? [...new Set([...allow, tool.name])].join(", ")
                            : "",
                        })
                      }
                    >
                      {tool.name === d.preferred_tool ? "首选工具" : "设为首选"}
                    </button>
                  </div>
                )}
              </div>
            ))}
          </>
        )}
        <div className="pair">
          {(Object.keys(lists) as ListKey[]).map((key) => (
            <label key={key}>
              {lists[key]}
              <input
                value={d[key]}
                onChange={(e) => change({ [key]: e.target.value })}
                placeholder="多个名称用逗号分隔"
              />
            </label>
          ))}
        </div>
        <small>
          contextui 默认隔离。工具白名单留空时沿用只读规则，黑名单优先。ACP
          逐次拦截写操作与 personal_context_search。agy CLI
          请只放行可信只读服务。
        </small>
        <details className="ec-advanced">
          <summary>
            高级代回参数 · 首选 {d.preferred_tool} · 每次最多{" "}
            {d.max_calls_per_reply} 次
          </summary>
          <div className="stack">
            <div className="pair">
              <label>
                首选只读工具
                <input
                  maxLength={128}
                  value={d.preferred_tool}
                  onChange={(e) => change({ preferred_tool: e.target.value })}
                />
              </label>
              <label>
                每次代回调用上限
                <input
                  type="number"
                  min={1}
                  max={5}
                  value={d.max_calls_per_reply || ""}
                  onChange={(e) =>
                    change({ max_calls_per_reply: Number(e.target.value) })
                  }
                />
              </label>
            </div>
            <div className="row wrap">
              <label className="kb-check">
                <input
                  type="checkbox"
                  checked={d.require_nested_payload_query}
                  onChange={(e) =>
                    change({ require_nested_payload_query: e.target.checked })
                  }
                />
                要求嵌套 payload.query
              </label>
              <label className="kb-check">
                <input
                  type="checkbox"
                  checked={d.pass_server_in_acp_session}
                  onChange={(e) =>
                    change({ pass_server_in_acp_session: e.target.checked })
                  }
                />
                向 ACP 会话传入服务地址
              </label>
            </div>
            <label>
              自定义引导
              <textarea
                rows={2}
                maxLength={2000}
                value={d.custom_guidance}
                onChange={(e) => change({ custom_guidance: e.target.value })}
              />
            </label>
          </div>
        </details>
        <div className="row ec-actions">
          <button disabled={!dirty} onClick={save}>
            保存全部更改
          </button>
        </div>
      </div>
    </section>
  );
}

type Props = {
  config: EnterpriseContextConfig;
  status: EnterpriseContextStatus;
  refresh: () => void;
  reloadConfig: () => void;
};
export function ECEditor({ config, status, refresh, reloadConfig }: Props) {
  const [draft, setDraft] = useState(() => initDraft(config));
  const [dirty, changed] = useState(false);
  const [tab, choose] = useState<"form" | "json">("form");
  const [busy, working] = useState(false);
  const [probe, show] = useState<ECProbeResult | null>();
  const [warning, warn] = useState("");
  const signature = JSON.stringify(config);
  useEffect(() => {
    setDraft(initDraft(config));
    changed(false);
    show(undefined);
  }, [signature]);
  function change(fields: Partial<Draft>) {
    setDraft((old) => ({ ...old, ...fields }));
    changed(true);
    if (
      [
        "server_name",
        "server_url",
        "auth_type",
        "transport",
        "api_key",
        "api_key_header",
        "headers",
      ].some((key) => key in fields)
    ) {
      show(null);
    }
  }
  async function check(body: object) {
    const result = await api<ECProbeResult>(endpoint + "/test", "POST", body);
    show(result);
    refresh();
  }
  async function run(action: () => Promise<void>) {
    working(true);
    try {
      await action();
    } catch (e) {
      notify(e);
    } finally {
      working(false);
    }
  }
  function connect(data?: object, warning = "") {
    return run(async () => {
      const saved = await api<EnterpriseContextConfig>(
        data ? endpoint + "/import-json" : endpoint,
        data ? "POST" : "PUT",
        data ?? payload(draft),
      );
      setDraft(initDraft(saved));
      warn(warning);
      choose("form");
      changed(false);
      show(null);
      reloadConfig();
      refresh();
      notify("连接器配置已保存");
      await check({});
    });
  }
  const reload = () => run(() => check(dirty ? payload(draft) : {}));
  const result = probe === undefined ? status.last_probe : probe;
  return (
    <fieldset className="ec-layout" disabled={busy}>
      <Connection status={status} refresh={refresh} dirty={dirty} />

      <section className="card kb-card ec-connector">
        <header>
          <h2>
            <Cable />
            EC 连接器
          </h2>
          <div role="tablist" className="graph-tabs" aria-label="添加连接器">
            <button
              role="tab"
              aria-selected={tab === "form"}
              onClick={() => choose("form")}
            >
              填写配置
            </button>
            <button
              role="tab"
              aria-selected={tab === "json"}
              onClick={() => choose("json")}
            >
              JSON 配置
            </button>
          </div>
        </header>
        <div role="tabpanel" className="form">
          {tab === "json" ? (
            <ECJsonForm
              fill={(fields, note) => {
                change(fields);
                warn(note || "已导入到表单，请确认后保存。");
                choose("form");
              }}
              save={connect}
            />
          ) : (
            <>
              {warning && (
                <p className="host-note" role="status">
                  {warning}
                </p>
              )}
              <ECConnectorForm draft={draft} change={change} />
              <div className="row wrap ec-actions">
                {dirty && <small>有未保存的更改</small>}
                <button onClick={reload}>
                  <Plug />
                  连接器检测
                </button>
                <button className="primary" onClick={() => connect()}>
                  保存/连接
                </button>
              </div>
            </>
          )}
          {busy ? (
            <p role="status">
              <RefreshCw className="spin" size={15} /> 正在处理连接…
            </p>
          ) : (
            result && (
              <div
                role="status"
                className={"host-note" + (result.ok ? " success" : "")}
              >
                {!probe && "上次检测 · "}
                {result.message} · {result.latency_ms} ms
                {result.checked_at_ms && (
                  <small>
                    {new Date(result.checked_at_ms).toLocaleString("zh-CN", {
                      timeZone: "Asia/Shanghai",
                      hour12: false,
                    })}
                    （北京时间）
                  </small>
                )}
                {!!result.oauth_discovery?.authorization_servers.length && (
                  <small>
                    授权域名{" "}
                    {result.oauth_discovery.authorization_servers.join("、")}
                  </small>
                )}
                {!!result.oauth_discovery?.scopes_supported.length && (
                  <small>
                    服务声明的权限{" "}
                    {result.oauth_discovery.scopes_supported.join("、")}
                  </small>
                )}
              </div>
            )
          )}
        </div>
      </section>
      <Policy
        draft={draft}
        change={change}
        reload={reload}
        probe={result}
        save={() => connect()}
        dirty={dirty}
      />
    </fieldset>
  );
}

export default function EnterpriseGraphPanel({ rev }: RevProps) {
  const [config, reloadConfig] = useData<EnterpriseContextConfig>(
    endpoint,
    rev,
  );
  const [status, refresh] = useData<EnterpriseContextStatus>(
    endpoint + "/status",
    rev,
  );
  if (!config || !status) return <Loading />;
  return (
    <ECEditor
      config={config}
      status={status}
      refresh={refresh}
      reloadConfig={reloadConfig}
    />
  );
}
