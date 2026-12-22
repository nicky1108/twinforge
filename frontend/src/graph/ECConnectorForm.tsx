import { useState } from "react";
import { KeyRound, Plus, ShieldCheck, Trash2 } from "lucide-react";
import {
  api,
  commaList,
  notify,
  Select,
  Tag,
  type EnterpriseContextConfig,
  type ECImportCandidate,
  type ECParseJsonResult,
} from "../ui";

export const endpoint = "knowledge/enterprise-context";
const example = "https://mcp.example.com/oauth/server/demo";
const blank = "已设置，留空不修改";
const transport = { streamable_http: "Streamable HTTP", sse: "SSE（兼容）" };

export const lists = {
  allowed_mcp_servers: "服务白名单",
  denied_mcp_servers: "服务黑名单",
  allowed_tools: "工具白名单",
  denied_tools: "工具黑名单",
};
export type ListKey = keyof typeof lists;
type Header = {
  name: string;
  value: string;
  configured?: boolean;
  imported?: string;
};
export type Draft = Omit<EnterpriseContextConfig, ListKey | "headers"> &
  Record<ListKey, string> & {
    headers: Header[];
    api_key: string;
    clear_api_key: boolean;
    importedUrl?: string;
  };
export type EditorProps = {
  draft: Draft;
  change: (fields: Partial<Draft>) => void;
};

export function initDraft(config: EnterpriseContextConfig): Draft {
  return {
    ...config,
    api_key: "",
    clear_api_key: false,
    headers: config.headers.map(({ name, configured }) => ({
      name,
      configured,
      value: "",
    })),
    allowed_mcp_servers: config.allowed_mcp_servers.join(", "),
    denied_mcp_servers: config.denied_mcp_servers.join(", "),
    allowed_tools: config.allowed_tools.join(", "),
    denied_tools: config.denied_tools.join(", "),
  };
}

export function payload(draft: Draft) {
  const { importedUrl, headers, ...fields } = draft;
  return {
    ...fields,
    server_url: fields.server_url.trim() || importedUrl || "",
    headers: headers.map((h) => ({
      name: h.name.trim(),
      value: h.value || h.imported || "",
    })),
    allowed_mcp_servers: commaList(fields.allowed_mcp_servers),
    denied_mcp_servers: commaList(fields.denied_mcp_servers),
    allowed_tools: commaList(fields.allowed_tools),
    denied_tools: commaList(fields.denied_tools),
  };
}

// Private fields originate only from this tab's paste buffer. The preview API never echoes them.
export function importedFields(
  raw: string,
  item: ECImportCandidate,
): Partial<Draft> {
  const data = JSON.parse(raw);
  const entry =
    data.mcpServers?.[item.name] ??
    (["url", "serverUrl", "httpUrl", "endpoint"].some(
      (k) => typeof data[k] === "string",
    )
      ? data
      : data[item.name]);
  return {
    display_name: item.display_name,
    description: item.description,
    auth_type: item.auth_type,
    server_name: item.server_name,
    transport: item.transport,
    importedUrl:
      entry.url ?? entry.serverUrl ?? entry.httpUrl ?? entry.endpoint,
    server_url: "",
    server_url_configured: false,
    headers: item.header_names.map((name) => ({
      name,
      value: "",
      imported: entry.headers[name],
    })),
    api_key: "",
    clear_api_key: true,
    ...(item.allowed_mcp_servers && {
      allowed_mcp_servers: item.allowed_mcp_servers.join(", "),
    }),
    ...(item.denied_mcp_servers && {
      denied_mcp_servers: item.denied_mcp_servers.join(", "),
    }),
  };
}

// Only the presence of a paste reaches the rendered field, never the private JSON.
export function ECJsonInput({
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

export function ECJsonForm({
  secondary,
  fill,
  save,
  onDraftChange,
}: {
  secondary?: boolean;
  onDraftChange?: (received: boolean) => void;
  fill: (fields: Partial<Draft>, warning: string) => void;
  save: (
    data: { raw_json: string; selected_server: string },
    warning: string,
  ) => Promise<void>;
}) {
  const [raw, setRaw] = useState("");
  const [parsed, preview] = useState<ECParseJsonResult>();
  const [selected, choose] = useState("");
  const [reading, setReading] = useState(false);
  function replace(value: string) {
    setRaw(value);
    onDraftChange?.(!!value);
    preview(undefined);
    choose("");
  }
  async function apply(persist: boolean) {
    setReading(true);
    try {
      const data =
        parsed ??
        (await api<ECParseJsonResult>(endpoint + "/parse-json", "POST", {
          raw_json: raw,
        }));
      const item =
        data.config ?? data.candidates.find((c) => c.name === selected);
      if (!item) {
        preview(data);
        choose(data.recommended_server);
        return;
      }
      if (persist)
        await save({ raw_json: raw, selected_server: item.name }, item.warning);
      else fill(importedFields(raw, item), item.warning);
    } catch (e) {
      notify(e instanceof SyntaxError ? new Error("JSON 格式不正确") : e);
    } finally {
      setReading(false);
    }
  }
  return (
    <div className="stack">
      <label>
        连接器 JSON
        <ECJsonInput received={!!raw} reading={reading} replace={replace} />
      </label>
      <small>
        仅支持粘贴 mcpServers 或单个远程服务对象，最多 64
        KiB。导入后将替换连接信息、API Key 和请求头。仅粘贴可信的配置。
      </small>
      {parsed && (
        <div
          className="stack ec-choices"
          role="radiogroup"
          aria-label="选择 MCP 服务"
        >
          <b>选择要导入的服务</b>
          {parsed.candidates.map((c) => (
            <label key={c.name} className="ec-radio">
              <input
                type="radio"
                name="import-server"
                checked={selected === c.name}
                onChange={() => choose(c.name)}
              />
              <span>
                <b>{c.name}</b>{" "}
                {c.name === parsed.recommended_server && <Tag>推荐</Tag>}
                <small>
                  {c.server_name} · {transport[c.transport]} · {c.header_count}{" "}
                  个请求头
                </small>
                {c.warning && <small className="ec-warning">{c.warning}</small>}
              </span>
            </label>
          ))}
        </div>
      )}
      <div className="row wrap ec-actions">
        {raw && (
          <button
            className="link"
            disabled={reading}
            onClick={() => replace("")}
          >
            清空
          </button>
        )}
        <button disabled={!raw || reading} onClick={() => apply(false)}>
          {parsed ? "导入到表单" : "导入"}
        </button>
        <button
          disabled={!raw || reading}
          className={secondary ? undefined : "primary"}
          onClick={() => apply(true)}
        >
          导入并保存
        </button>
      </div>
    </div>
  );
}

export function ECConnectorForm({ draft: d, change }: EditorProps) {
  function header(index: number, patch: Partial<Header>) {
    change({
      headers: d.headers.map((row, i) =>
        i === index ? { ...row, ...patch } : row,
      ),
    });
  }
  function changeUrl(server_url: string, clear = false) {
    change({
      server_url,
      importedUrl: undefined,
      ...(clear && { server_url_configured: false }),
      headers: d.headers.map((h) => ({ ...h, imported: undefined })),
    });
  }
  return (
    <>
      <div className="pair">
        <label>
          名称
          <input
            maxLength={120}
            value={d.display_name}
            placeholder="千问办公 EC"
            onChange={(e) => change({ display_name: e.target.value })}
          />
        </label>
        <label>
          MCP 服务标识
          <input
            required
            maxLength={64}
            value={d.server_name}
            onChange={(e) => change({ server_name: e.target.value })}
          />
        </label>
      </div>
      <label>
        描述
        <textarea
          rows={2}
          maxLength={500}
          value={d.description}
          placeholder="说明连接器的用途与范围，请勿填写凭据"
          onChange={(e) => change({ description: e.target.value })}
        />
      </label>
      <div className="ec-endpoint">
        <label>
          传输方式
          <Select
            label="传输方式"
            choices={transport}
            value={d.transport}
            onChange={(v) => change({ transport: v as Draft["transport"] })}
          />
        </label>
        <label>
          请求地址
          <input
            type="url"
            autoComplete="off"
            spellCheck={false}
            maxLength={512}
            value={d.server_url}
            placeholder={
              d.importedUrl
                ? "已从 JSON 导入"
                : d.server_url_configured
                  ? blank
                  : example
            }
            onChange={(e) => changeUrl(e.target.value)}
          />
        </label>
      </div>
      <div className="row wrap kb-between ec-url-help">
        <small>仅支持 HTTPS 或本机回环地址，不含账号、查询参数和片段。</small>
        {(d.importedUrl || d.server_url_configured) && (
          <button className="link" onClick={() => changeUrl("", true)}>
            清除地址
          </button>
        )}
      </div>
      <div>
        <b>鉴权方式</b>
        <div className="pair ec-auth" role="radiogroup" aria-label="鉴权方式">
          {(["api_key", "oauth"] as const).map((type) => (
            <label key={type} className="ec-radio">
              <input
                type="radio"
                name="auth_type"
                value={type}
                checked={d.auth_type === type}
                onChange={() =>
                  change({
                    auth_type: type,
                    api_key: "",
                    clear_api_key:
                      (type === "oauth" && d.api_key_configured) ||
                      d.clear_api_key,
                  })
                }
              />
              <span>
                <b className="row">
                  {type === "oauth" ? (
                    <ShieldCheck size={16} />
                  ) : (
                    <KeyRound size={16} />
                  )}
                  {type === "oauth" ? "OAuth 认证" : "API-Key 认证"}
                </b>
                <small>
                  {type === "oauth"
                    ? "使用标准 OAuth 2.0 授权登录"
                    : "通过请求头发送密钥"}
                </small>
              </span>
            </label>
          ))}
        </div>
      </div>
      {d.auth_type === "api_key" && (
        <>
          <div className="pair">
            <label>
              密钥请求头名
              <input
                maxLength={64}
                value={d.api_key_header}
                onChange={(e) => change({ api_key_header: e.target.value })}
              />
            </label>
            <label>
              API Key
              <input
                type="password"
                maxLength={1024}
                autoComplete="new-password"
                value={d.api_key}
                placeholder={
                  d.api_key_configured && !d.clear_api_key
                    ? blank
                    : "输入密钥，或使用下方请求头"
                }
                onChange={(e) =>
                  change({ api_key: e.target.value, clear_api_key: false })
                }
              />
            </label>
          </div>
          <div className="row wrap kb-between ec-url-help">
            <small>
              Authorization 自动添加 Bearer 前缀。其他请求头原样发送。
            </small>
            {d.api_key_configured && !d.clear_api_key && (
              <button
                className="link"
                onClick={() => change({ clear_api_key: true, api_key: "" })}
              >
                清除密钥
              </button>
            )}
          </div>
        </>
      )}
      {d.clear_api_key && d.api_key_configured && (
        <small className="ec-warning">保存后清除原 API Key。</small>
      )}
      <div className="stack ec-headers">
        <div className="row kb-between">
          <b>请求头（Headers）</b>
          <button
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
                row.configured
                  ? blank
                  : row.imported
                    ? "已从 JSON 导入"
                    : "Value"
              }
              onChange={(e) => header(i, { value: e.target.value })}
            />
            <button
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
          凭据仅保存在本机，供 TwinForge
          检测连接和按需检索。更换地址后请重新填写请求头或密钥。
        </small>
      </div>
      <label className="kb-check">
        <input
          type="checkbox"
          checked={d.enabled}
          onChange={(e) => change({ enabled: e.target.checked })}
        />
        启用企业上下文，允许代回按需只读调用
      </label>
    </>
  );
}
