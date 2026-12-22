import { useState, type FormEvent } from "react";
import { ExternalLink, RefreshCw, ShieldCheck } from "lucide-react";
import { useECOAuth } from "./graph/useECOAuth";
import {
  api,
  commaList,
  EnterpriseContextConfig,
  EnterpriseContextStatus,
  notify,
  protocolLabel,
  Tag,
} from "./ui";

const states = {
  disabled: ["已停用", ""],
  not_configured: ["未配置", ""],
  needs_reauth: ["需重新授权", "amber"],
  ready: ["已就绪", "green"],
};
const labels = {
  not_configured: ["未配置", ""],
  unauthorized: ["未授权", "amber"],
  authorizing: ["授权中", "purple"],
  expired: ["已过期", "amber"],
  authorized: ["已授权", "green"],
};

export function ConnectionBadge({
  status,
}: {
  status: EnterpriseContextStatus;
}) {
  const [label, color] = status.oauth
    ? labels[status.oauth.state]
    : status.connection_state === "connected"
      ? ["已连接", "green"]
      : status.connection_state === "configured"
        ? ["已配置 · 待检测", ""]
        : labels.not_configured;
  return <Tag color={color}>{label}</Tag>;
}

function beijingTime(value: string) {
  return new Intl.DateTimeFormat("sv-SE", {
    dateStyle: "short",
    timeStyle: "medium",
    timeZone: "Asia/Shanghai",
  }).format(new Date(value));
}

export function ECPortal() {
  return (
    <a
      className="button ec-portal-link"
      href="https://ec.dingtalk.com"
      target="_blank"
      rel="noopener noreferrer"
    >
      打开千问办公 EC 控制台 <ExternalLink size={15} />
    </a>
  );
}

type HealthProps = {
  status: EnterpriseContextStatus;
  refresh: () => void;
  dirty?: boolean;
  busy?: boolean;
  onAuthorized?: () => void;
  onDisconnected?: () => void;
};

export function ECHealth({
  status: s,
  refresh,
  dirty,
  busy,
  onAuthorized,
  onDisconnected,
}: HealthProps) {
  const auth = s.oauth;
  const flow = useECOAuth(s, refresh, onAuthorized, onDisconnected);
  const pending = auth?.state === "authorizing";
  const expiry = pending ? auth.pending_expires_at : auth?.expires_at;
  const discovery = s.last_probe?.oauth_discovery;
  const host =
    auth?.authorization_server_host ||
    discovery?.authorization_servers.join("、");
  const scopes =
    auth?.scopes.join("、") || discovery?.scopes_supported.join("、");
  return (
    <div className="stack ec-health">
      <div>
        <div className="row wrap">
          <b>{s.server_name}</b>
          <Tag>{s.transport === "sse" ? "SSE" : "Streamable HTTP"}</Tag>
        </div>
        <small>
          {s.server_url_configured ? "已设置请求地址" : "未设置直连地址"}
        </small>
      </div>
      {auth && (
        <>
          <dl className="ec-oauth-meta">
            <dt>{pending ? "链接过期时间" : "授权过期时间"}（北京时间）</dt>
            <dd>
              {expiry ? (
                <time dateTime={expiry}>{beijingTime(expiry)}</time>
              ) : (
                "—"
              )}
            </dd>
            <dt>授权域名</dt>
            <dd>{host || "—"}</dd>
            <dt>权限范围</dt>
            <dd>{scopes || "—"}</dd>
          </dl>
          {auth.has_refresh_token && (
            <small>
              支持自动刷新{auth.needs_refresh && " · 下次调用自动续期"}
            </small>
          )}
          {(pending || flow.fallbackUrl) && (
            <div role="status" className="ec-oauth-pending">
              {flow.fallbackUrl ? (
                <a href={flow.fallbackUrl} target="_blank" rel="noreferrer">
                  浏览器已拦截弹窗，点此手动打开授权页
                </a>
              ) : (
                "请在授权窗口完成登录，此处将自动刷新。"
              )}
            </div>
          )}
          {auth.last_error && (
            <div className="host-note" role="alert">
              {auth.last_error}
            </div>
          )}
          {dirty && <small>请先保存配置更改后再发起授权。</small>}
        </>
      )}
      <div className="row wrap">
        {auth && (
          <>
            <button
              className="primary"
              disabled={!s.server_url_configured || dirty || busy || flow.busy}
              onClick={flow.startOAuth}
            >
              {["authorized", "expired", "authorizing"].includes(auth.state)
                ? "重新授权"
                : "发起 OAuth 授权"}
            </button>
            {(auth.has_token || pending || auth.client_registered) && (
              <button
                disabled={busy || flow.busy}
                onClick={flow.disconnectOAuth}
              >
                清除授权
              </button>
            )}
          </>
        )}
        <button disabled={busy || flow.busy} onClick={refresh}>
          <RefreshCw />
          刷新状态
        </button>
      </div>
      <div className="row wrap">
        <b>当前底座</b>
        {s.active_agent_id && s.active_agent_protocol ? (
          <>
            {s.running_agents_count > 1
              ? s.running_agents_count +
                " 个实例 · " +
                s.running_agent_ids.join("、")
              : protocolLabel(s.active_agent_protocol)}
            <Tag color={s.ec_supported_by_active_agent ? "green" : "amber"}>
              {s.ec_supported_by_active_agent ? "运行中" : "未就绪"}
            </Tag>
          </>
        ) : (
          <Tag>未启动</Tag>
        )}
      </div>
      {(!!s.warnings.length || s.reauth_hint) && (
        <div className="host-note" role="status">
          {s.warnings.map((text) => (
            <div key={text}>{text}</div>
          ))}
          {s.reauth_hint && <div>{s.reauth_hint}</div>}
        </div>
      )}
    </div>
  );
}

export function EnterpriseContextSummary({
  status,
  refresh,
  dirty,
}: HealthProps) {
  return (
    <section className="card kb-card ec-summary">
      <header>
        <div className="row wrap">
          <h2>
            <ShieldCheck />
            企业上下文
          </h2>
          <Tag color={status.enabled ? "green" : ""}>
            {status.enabled ? "已启用" : "已停用"}
          </Tag>
          <ConnectionBadge status={status} />
        </div>
        <ECPortal />
      </header>
      <div className="form">
        <div>
          <a className="link" href="#context">
            前往个人图谱配置完整 EC 连接器 →
          </a>
          <small>
            如处于本地模式，请在个人图谱顶部选择「千问办公 EC 模式」。
          </small>
        </div>
        <ECHealth
          status={status}
          refresh={refresh}
          dirty={dirty}
          onAuthorized={() =>
            api("knowledge/enterprise-context/test", "POST", {})
              .then(refresh)
              .catch(notify)
          }
        />
      </div>
    </section>
  );
}

export default function EnterpriseContextCard({
  policyOnly = false,
  onDirty,
  config,
  status,
  refresh,
  onSave,
}: {
  config: EnterpriseContextConfig;
  status: EnterpriseContextStatus;
  refresh: () => void;
  policyOnly?: boolean;
  onDirty?: (dirty: boolean) => void;
  onSave: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [label, color] = states[status.status];
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const values = {
      enabled: form.has("enabled"),
      server_name: String(form.get("server_name")).trim(),
      server_url: String(form.get("server_url")).trim(),
      server_url_configured: config.server_url_configured,
      allowed_mcp_servers: commaList(form.get("allowed_mcp_servers")),
      denied_mcp_servers: commaList(form.get("denied_mcp_servers")),
      preferred_tool: String(form.get("preferred_tool")).trim(),
      max_calls_per_reply: Number(form.get("max_calls_per_reply")),
      require_nested_payload_query: form.has("require_nested_payload_query"),
      custom_guidance: String(form.get("custom_guidance")).trim(),
    };
    if (
      values.denied_mcp_servers.some(
        (s) =>
          s === values.server_name || values.allowed_mcp_servers.includes(s),
      )
    ) {
      notify(new Error("黑名单不能包含主服务或白名单中的服务"));
      return;
    }
    if (
      values.enabled &&
      !values.allowed_mcp_servers.includes(values.server_name)
    ) {
      notify(new Error("启用前请将主服务加入白名单"));
      return;
    }
    setBusy(true);
    try {
      await api("knowledge/enterprise-context", "PUT", values);
      setDirty(false);
      onDirty?.(false);
      notify("企业上下文配置已保存");
      onSave();
      refresh();
    } catch (error) {
      notify(error);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="card kb-card">
      {!policyOnly && (
        <header>
          <div className="row wrap">
            <h2>
              <ShieldCheck />
              Enterprise Context · EC MCP
            </h2>
            <Tag color={color}>{label}</Tag>
          </div>
          <ECPortal />
        </header>
      )}
      <div className={policyOnly ? "form" : "form ec-grid"}>
        {!policyOnly && (
          <div className="stack">
            <div className="row wrap">
              <b>{status.oauth ? "OAuth 2.0 授权" : "API-Key 连接"}</b>
              <ConnectionBadge status={status} />
            </div>
            <ECHealth
              status={status}
              refresh={refresh}
              dirty={dirty}
              busy={busy}
              onAuthorized={() =>
                api("knowledge/enterprise-context/test", "POST", {})
                  .then(refresh)
                  .catch(notify)
              }
            />
          </div>
        )}
        <form
          key={JSON.stringify(config)}
          className="stack ec-form"
          onSubmit={submit}
          onChange={() => {
            setDirty(true);
            onDirty?.(true);
          }}
        >
          <div>
            <label className="kb-check">
              <input
                type="checkbox"
                name="enabled"
                defaultChecked={config.enabled}
              />
              <b>启用企业上下文</b>
            </label>
            <small>
              仅在代回需要企业知识、且本地图谱与实时知识库未覆盖时使用。
            </small>
          </div>
          <div className="pair">
            <label>
              主服务名
              <input
                required
                name="server_name"
                maxLength={64}
                defaultValue={config.server_name}
              />
            </label>
            <label>
              首选只读工具
              <input
                required
                name="preferred_tool"
                maxLength={128}
                defaultValue={config.preferred_tool}
              />
            </label>
          </div>
          <label>
            MCP 服务地址
            <input
              type="url"
              name="server_url"
              maxLength={512}
              autoComplete="off"
              defaultValue={config.server_url}
              placeholder={
                config.server_url_configured
                  ? "已设置，留空不修改"
                  : "https://mcp.example.com/oauth/server/demo"
              }
            />
          </label>
          <div className="pair">
            <label>
              服务白名单
              <input
                name="allowed_mcp_servers"
                placeholder="多个服务用逗号分隔"
                defaultValue={config.allowed_mcp_servers.join(", ")}
              />
            </label>
            <label>
              服务黑名单
              <input
                name="denied_mcp_servers"
                placeholder="多个服务用逗号分隔"
                defaultValue={config.denied_mcp_servers.join(", ")}
              />
            </label>
          </div>
          <div className="row wrap">
            <label className="kb-check">
              每次代回调用上限
              <input
                type="number"
                required
                name="max_calls_per_reply"
                min={1}
                max={5}
                defaultValue={config.max_calls_per_reply}
              />
            </label>
            <small>TwinForge 逐次检查只读权限和调用次数。</small>
          </div>
          <div className="row wrap">
            <label className="kb-check">
              <input
                type="checkbox"
                name="require_nested_payload_query"
                defaultChecked={config.require_nested_payload_query}
              />
              要求嵌套 payload.query
            </label>
          </div>
          <label>
            自定义引导（可选）
            <textarea
              rows={2}
              name="custom_guidance"
              maxLength={2000}
              defaultValue={config.custom_guidance}
              placeholder="补充查询要求，请勿填写凭据"
            />
          </label>
          <button
            className={policyOnly ? undefined : "primary"}
            disabled={busy}
          >
            {busy ? "保存中…" : "保存配置"}
          </button>
        </form>
      </div>
    </section>
  );
}
