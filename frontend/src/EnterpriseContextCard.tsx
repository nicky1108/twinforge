import { useState, type FormEvent } from "react";
import { ExternalLink, RefreshCw, ShieldCheck } from "lucide-react";
import {
  api,
  commaList,
  EnterpriseContextConfig,
  EnterpriseContextStatus,
  names,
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
const oauth = {
  expired: ["已过期", "amber"],
  valid: ["有效", "green"],
  unknown: ["过期时间未知", ""],
  missing: ["无授权记录", ""],
};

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

export function ECHealth({ status: s }: { status: EnterpriseContextStatus }) {
  return (
    <div className="stack ec-health">
      <div>
        <div className="row wrap">
          <b>{s.server_name}</b>
          <Tag>{s.transport === "sse" ? "SSE" : "Streamable HTTP"}</Tag>
          {s.server_registered_in_agy != null && (
            <Tag color={s.server_registered_in_agy ? "green" : ""}>
              {s.server_registered_in_agy ? "已注册" : "未注册"}
            </Tag>
          )}
        </div>
        <small>
          {s.server_url_configured ? "已设置请求地址" : "未设置直连地址"}
          {s.auth_type === "oauth" &&
            !s.server_url_configured &&
            s.resolved_server_configured &&
            " · 已按本机 agy 注册地址检查授权"}
        </small>
      </div>
      <div className="row wrap">
        <b>当前底座</b>
        {s.active_agent_id && s.active_agent_protocol ? (
          <>
            {names[s.active_agent_id] || s.active_agent_id} ·{" "}
            {protocolLabel(s.active_agent_protocol)}
            <Tag color={s.ec_supported_by_active_agent ? "green" : "amber"}>
              {s.ec_supported_by_active_agent ? "协议兼容" : "暂不支持 EC"}
            </Tag>
          </>
        ) : (
          <Tag>未启动</Tag>
        )}
      </div>
      {s.auth_type !== "api_key" && (
        <div>
          <b>OAuth 授权状态</b>
          <div className="scroll ec-stores">
            <table>
              <thead>
                <tr>
                  <th>本机目录</th>
                  <th>状态</th>
                  <th>过期时间（北京时间）</th>
                </tr>
              </thead>
              <tbody>
                {s.token_stores.map((store) => {
                  const [label, color] = oauth[store.token_status];
                  return (
                    <tr key={store.store}>
                      <td>
                        <code>{store.store}</code>
                      </td>
                      <td>
                        <Tag color={color}>
                          {store.file_exists ? label : "无文件"}
                        </Tag>
                        {store.has_refresh_token && <small>有刷新记录</small>}
                      </td>
                      <td>
                        {store.expires_at ? (
                          <time dateTime={store.expires_at}>
                            {store.expires_at.slice(0, 19).replace("T", " ")}
                          </time>
                        ) : (
                          "—"
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <small>只读检查本机授权元数据，凭据由 agy 管理。</small>
        </div>
      )}
      {!!s.denied_servers_present_locally.length && (
        <p className="host-note success">
          已隔离本机黑名单服务 · {s.denied_servers_present_locally.join("、")}
        </p>
      )}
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

export default function EnterpriseContextCard({
  config,
  status,
  refresh,
  onSave,
}: {
  config: EnterpriseContextConfig;
  status: EnterpriseContextStatus;
  refresh: () => void;
  onSave: () => void;
}) {
  const [busy, setBusy] = useState(false);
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
      pass_server_in_acp_session: form.has("pass_server_in_acp_session"),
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
      <header>
        <div className="row wrap">
          <h2>
            <ShieldCheck />
            Enterprise Context · EC MCP
          </h2>
          <Tag color={color}>{label}</Tag>
        </div>
        <div className="row wrap">
          <ECPortal />
          <button disabled={busy} onClick={refresh}>
            <RefreshCw />
            刷新状态
          </button>
        </div>
      </header>
      <div className="form ec-grid">
        <ECHealth status={status} />
        <form
          key={JSON.stringify(config)}
          className="stack ec-form"
          onSubmit={submit}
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
            MCP 服务地址（可选）
            <input
              type="url"
              name="server_url"
              maxLength={512}
              autoComplete="off"
              defaultValue={config.server_url}
              placeholder={
                config.server_url_configured
                  ? "已设置，留空不修改"
                  : "留空由底座自行管理"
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
            <small>ACP 逐次校验，CLI 按服务隔离并在提示词中约束次数。</small>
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
            <label className="kb-check">
              <input
                type="checkbox"
                name="pass_server_in_acp_session"
                defaultChecked={config.pass_server_in_acp_session}
              />
              向 ACP 会话传入服务地址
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
          <button className="primary" disabled={busy}>
            {busy ? "保存中…" : "保存配置"}
          </button>
        </form>
      </div>
    </section>
  );
}
