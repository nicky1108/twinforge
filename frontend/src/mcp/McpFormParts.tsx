import { Plus, Trash2, RefreshCw } from "lucide-react";
import type { ECOAuthStatus } from "../ui";
import type { useOAuthFlow } from "./useOAuthFlow";
const example = "https://mcp.example.com/oauth/server/demo";
const blank = "已设置，留空不修改";
export type Header = {
  name: string;
  value: string;
  configured?: boolean;
  imported?: string;
};
// Only the presence of a paste reaches the rendered field, never the private JSON.
export function McpJsonPasteBox({
  received,
  reading,
  replace,
}: {
  received: boolean;
  reading: boolean;
  replace: (value: string) => void;
}) {
  return (
    <textarea
      className="ec-json"
      aria-label="连接器 JSON"
      spellCheck={false}
      autoComplete="off"
      rows={10}
      placeholder={JSON.stringify(
        { mcpServers: { "ec-oauth": { url: example, headers: {} } } },
        null,
        2,
      )}
      readOnly
      value={received ? "已接收 JSON，内容已隐藏。可重新粘贴替换。" : ""}
      onPaste={(e) => {
        e.preventDefault();
        const text = e.clipboardData.getData("text");
        if (text) replace(text);
      }}
      disabled={reading}
    />
  );
}

export function McpHeadersEditor({
  headers,
  change,
  generic = false,
}: {
  headers: Header[];
  change: (v: { headers: Header[] }) => void;
  generic?: boolean;
}) {
  const d = { headers };
  function header(index: number, patch: Partial<Header>) {
    change({
      headers: d.headers.map((row, i) =>
        i === index ? { ...row, ...patch } : row,
      ),
    });
  }
  return (
    <div className="stack ec-headers">
      <div className="row kb-between">
        <b>请求头（Headers）</b>
        <button
          type="button"
          className="link"
          disabled={d.headers.length >= 20}
          onClick={() =>
            change({ headers: [...d.headers, { name: "", value: "" }] })
          }
        >
          <Plus />
          添加一行
        </button>
      </div>
      {d.headers.map((row, i) => (
        <div className="ec-header-row" key={i}>
          <input
            aria-label={"请求头名称 " + (i + 1)}
            maxLength={64}
            placeholder="Key"
            value={row.name}
            onChange={(e) =>
              header(i, {
                name: e.target.value,
                configured: false,
                imported: undefined,
              })
            }
          />
          <input
            aria-label={"请求头值 " + (i + 1)}
            type="password"
            maxLength={1024}
            autoComplete="new-password"
            value={row.value}
            placeholder={
              row.configured ? blank : row.imported ? "已从 JSON 导入" : "Value"
            }
            onChange={(e) => header(i, { value: e.target.value })}
          />
          <button
            type="button"
            aria-label={"删除请求头 " + (i + 1)}
            className="icon ghost"
            onClick={() =>
              change({ headers: d.headers.filter((_, n) => n !== i) })
            }
          >
            <Trash2 />
          </button>
        </div>
      ))}
      <small>
        {generic
          ? "请求头值加密保存，不会回显。"
          : "凭据仅保存在本机，供 TwinForge 检测连接和按需检索。"}
        更换地址后请重新填写请求头或密钥。
      </small>
    </div>
  );
}
function beijingTime(value: string) {
  return new Intl.DateTimeFormat("sv-SE", {
    dateStyle: "short",
    timeStyle: "medium",
    timeZone: "Asia/Shanghai",
  }).format(new Date(value));
}

export function McpOAuthPanel({
  auth,
  flow,
  refresh,
  configured,
  dirty,
  busy,
  discovery,
  inForm,
}: {
  inForm?: boolean;
  auth?: ECOAuthStatus | null;
  flow: ReturnType<typeof useOAuthFlow>;
  refresh: () => void;
  configured: boolean;
  dirty?: boolean;
  busy?: boolean;
  discovery?: {
    authorization_servers: string[];
    scopes_supported: string[];
  } | null;
}) {
  const pending = auth?.state === "authorizing";
  const expiry = pending ? auth.pending_expires_at : auth?.expires_at;

  const host =
    auth?.authorization_server_host ||
    discovery?.authorization_servers.join("、");
  const scopes =
    auth?.scopes.join("、") || discovery?.scopes_supported.join("、");
  return (
    <>
      {" "}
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
              type={inForm ? "button" : undefined}
              className="primary"
              disabled={!configured || dirty || busy || flow.busy}
              onClick={flow.startOAuth}
            >
              {["authorized", "expired", "authorizing"].includes(auth.state)
                ? "重新授权"
                : "发起 OAuth 授权"}
            </button>
            {(auth.has_token || pending || auth.client_registered) && (
              <button
                type="button"
                disabled={busy || flow.busy}
                onClick={flow.disconnectOAuth}
              >
                清除授权
              </button>
            )}
          </>
        )}
        <button type="button" disabled={busy || flow.busy} onClick={refresh}>
          <RefreshCw />
          刷新状态
        </button>
      </div>
    </>
  );
}
