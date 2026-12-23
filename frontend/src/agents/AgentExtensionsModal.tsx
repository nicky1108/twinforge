import { useEffect, useState } from "react";
import { Copy, Pencil, Plus, RefreshCw, Trash2 } from "lucide-react";
import { AgentIcon } from "../AgentIcon";
import {
  api,
  notify,
  ConfirmModal,
  Modal,
  Tag,
  Loading,
  useData,
  type AgentItem,
} from "../ui";
import { MCPServerModal, ProbeResult } from "./MCPServerModal";
import { SkillsPanel } from "./SkillsPanel";
import { ExtensionList, type Actions, type Operation } from "./ExtensionList";
import {
  authTypes,
  transports,
  registryPath,
  scopes,
  type Mcps,
  type McpRow,
  type Skills,
  type Probe,
} from "./extensions";

type Tab = "mcp" | "skills";
const syncStates = {
  synced: ["已同步", "green"],
  outdated: ["配置有更新", "amber"],
  external: ["本机外部", "blue"],
  not_synced: ["未同步", ""],
};

function Connection({ row }: { row: McpRow }) {
  const state = row.oauth?.state;
  const result = row.last_probe;
  if (state === "authorizing") return <Tag color="purple">授权中</Tag>;
  if (state === "expired" || state === "unauthorized")
    return <Tag color="amber">{state === "expired" ? "已过期" : "未授权"}</Tag>;
  if (result)
    return result.ok ? (
      <Tag color="green">已连接 · {result.tools.length} 工具</Tag>
    ) : (
      <Tag color="red">异常</Tag>
    );
  if (state === "authorized") return <Tag color="green">已授权</Tag>;
  return <Tag>未检测</Tag>;
}

function Projection({ agentId, rev }: { agentId: string; rev: number }) {
  const [data, , error] = useData<{ files: Record<string, string> }>(
    "registry/projection?target=" + agentId,
    rev,
  );
  if (error) return <p>{error}</p>;
  if (!data) return <Loading />;
  return (
    <div className="stack ext-preview">
      {Object.entries(data.files).map(([name, content]) => (
        <div className="editor" key={name}>
          <div>
            {name}
            <button
              className="icon ghost"
              aria-label="复制配置"
              onClick={() =>
                navigator.clipboard
                  .writeText(content)
                  .then(() => notify("已复制"))
                  .catch(notify)
              }
            >
              <Copy />
            </button>
          </div>
          <pre>{content || "暂无启用的技能"}</pre>
        </div>
      ))}
    </div>
  );
}

function McpPanel({
  agent,
  mcps,
  busy,
  run,
  confirm,
  refresh,
  rev,
}: Actions & {
  agent: AgentItem;
  mcps: Mcps;
  refresh: () => void;
  rev: number;
}) {
  const [query, search] = useState("");
  const [status, filter] = useState("");
  const [edit, open] = useState<string>();
  const [preview, toggle] = useState(false);
  const [authorization, focusAuth] = useState(false);
  const [result, show] = useState<Probe>();
  const current = mcps.items.find((i) => registryPath(i) === edit);
  const rows = mcps.items.filter(
    (i) =>
      (!status || (status === "synced") === (i.sync_status === "synced")) &&
      [i.id, i.description, i.display_name]
        .join(" ")
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
  );
  const path = "agents/" + agent.id + "/mcps/";
  return (
    <>
      <div className="ext-toolbar">
        <input
          type="search"
          aria-label="筛选 MCP"
          placeholder="搜索标识、名称或说明"
          value={query}
          onChange={(e) => search(e.target.value)}
        />
        <select
          aria-label="同步状态"
          value={status}
          onChange={(e) => filter(e.target.value)}
        >
          <option value="">全部状态</option>
          <option value="synced">已同步</option>
          <option value="other">未同步</option>
        </select>
        <button className="primary" onClick={() => open("")}>
          <Plus />
          添加 MCP 服务
        </button>
      </div>
      <ExtensionList
        kind="mcp"
        headings={[
          "服务名称",
          "传输 / 鉴权",
          "连通 / 授权",
          "本 Agent 状态",
          "操作",
        ]}
      >
        {rows.map((row) => {
          const [label, color] = syncStates[row.sync_status];
          const external = row.sync_status === "external";
          const owned =
            row.sync_status === "synced" || row.sync_status === "outdated";
          const sync = async () => {
            await api(path + row.scope + "/" + row.id + "/sync", "POST", {});
            return "已同步到 " + agent.display_name;
          };
          const editor = () => open(registryPath(row));
          return (
            <div className="ext-list-row" key={registryPath(row)}>
              <div className="ext-identity">
                <div className="ext-name">
                  <b>{row.display_name || row.id}</b>
                  {row.scope && <Tag>{scopes[row.scope]}</Tag>}
                  {row.scope && !row.enabled && (
                    <Tag color="amber">投影已停用</Tag>
                  )}
                  <code>{row.id}</code>
                  <small title={row.description || row.config_path}>
                    {row.description || (!row.scope && row.config_path)}
                  </small>
                </div>
                <div className="ext-state">
                  <Tag color={color}>{label}</Tag>
                </div>
              </div>
              <div className="ext-info">
                <div className="ext-meta">
                  <Tag>{transports[row.transport]}</Tag>
                  {row.auth_type && (
                    <Tag>
                      {row.auth_type === "oauth"
                        ? "OAuth 2.0"
                        : row.auth_type === "api_key"
                          ? "API Key"
                          : row.auth_type === "bearer"
                            ? "Bearer"
                            : authTypes.none}
                    </Tag>
                  )}
                </div>
                <div className="ext-connection">
                  <Connection row={row} />
                </div>
              </div>
              <div className="ext-actions">
                {mcps.supports_mcp_sync &&
                  !row.unregistered &&
                  row.sync_status !== "synced" && (
                    <button
                      className="primary"
                      disabled={busy}
                      onClick={() =>
                        external
                          ? confirm(
                              "覆盖本机服务",
                              "同步到当前 Agent 将替换同名外部配置，确认继续？",
                              sync,
                            )
                          : run(sync)
                      }
                    >
                      {owned ? "重同步" : "同步"}
                    </button>
                  )}
                {(owned || external) && (
                  <button
                    disabled={busy}
                    onClick={() =>
                      confirm(
                        "移除同步",
                        external
                          ? "此服务来自本机外部配置。确认移除 " + row.id + "？"
                          : "仅移除本机 " +
                              agent.display_name +
                              " 的 " +
                              row.id +
                              " 配置，注册项将保留。",
                        async () => {
                          await api(
                            path +
                              encodeURIComponent(row.id) +
                              "/sync" +
                              (external ? "?allow_external=true" : ""),
                            "DELETE",
                          );
                          return "已移除同步";
                        },
                      )
                    }
                  >
                    移除同步
                  </button>
                )}
                {!row.unregistered && (
                  <>
                    {row.auth_type === "oauth" &&
                      row.oauth?.state !== "authorized" && (
                        <button
                          className="link"
                          onClick={() => {
                            focusAuth(true);
                            editor();
                          }}
                        >
                          授权
                        </button>
                      )}
                    <button
                      disabled={busy}
                      onClick={() =>
                        run(async () => {
                          const r = await api<Probe>(
                            "registry/mcp/test",
                            "POST",
                            { id: row.id, scope: row.scope },
                          );
                          show(r);
                          return "";
                        })
                      }
                    >
                      测试
                    </button>
                    <button
                      className="icon ghost"
                      aria-label={"编辑 " + row.id}
                      title="编辑"
                      onClick={editor}
                    >
                      <Pencil />
                    </button>
                    <button
                      className="icon ghost"
                      aria-label={"删除 " + row.id}
                      title="删除"
                      disabled={busy}
                      onClick={() =>
                        confirm(
                          "删除 MCP 服务",
                          "删除注册项和本机保存的鉴权信息？已同步到各 Agent 的副本将保留。",
                          async () => {
                            await api(registryPath(row), "DELETE");
                            return "已删除服务";
                          },
                        )
                      }
                    >
                      <Trash2 />
                    </button>
                  </>
                )}
              </div>
            </div>
          );
        })}
      </ExtensionList>
      <details
        className="ext-projection-collapse"
        onToggle={(e) => toggle(e.currentTarget.open)}
      >
        <summary>查看配置投影预览</summary>
        {preview && <Projection agentId={agent.id} rev={rev} />}
      </details>
      {edit !== undefined && (
        <MCPServerModal
          agent={agent}
          item={current}
          twinId={mcps.twin_id}
          supportsSync={mcps.supports_mcp_sync}
          focusAuthorization={authorization}
          onClose={() => {
            focusAuth(false);
            open(undefined);
          }}
          refresh={refresh}
          onSaved={(row) => open(registryPath(row))}
        />
      )}
      {result && (
        <Modal title="连接测试" onClose={() => show(undefined)}>
          <div className="form">
            <ProbeResult result={result} />
          </div>
        </Modal>
      )}
    </>
  );
}

type Props = {
  agent: AgentItem;
  initialTab?: Tab;
  rev: number;
  onClose: () => void;
  onChange?: () => void;
};
export function AgentExtensionsModal({
  agent,
  initialTab = "mcp",
  rev,
  onClose,
  onChange,
}: Props) {
  const path = "agents/" + agent.id + "/";
  const [mcps, loadMcps, mcpError] = useData<Mcps>(path + "mcps", rev);
  const [skills, loadSkills, skillError] = useData<Skills>(
    path + "skills",
    rev,
  );
  function refresh() {
    loadMcps();
    loadSkills();
    onChange?.();
  }
  return (
    <ExtensionsView
      {...{
        agent,
        initialTab,
        rev,
        onClose,
        mcps,
        skills,
        mcpError,
        skillError,
        refresh,
      }}
    />
  );
}

export function ExtensionsView({
  agent,
  initialTab = "mcp",
  rev,
  onClose,
  mcps,
  skills,
  mcpError,
  skillError,
  refresh,
}: Props & {
  mcps?: Mcps;
  skills?: Skills;
  mcpError?: string;
  skillError?: string;
  refresh: () => void;
}) {
  const [tab, select] = useState<Tab>(initialTab);
  const [refreshKey, bump] = useState(0);
  const [busy, setBusy] = useState(false);
  const [question, ask] = useState<{
    title: string;
    message: string;
    operation: Operation;
  }>();
  useEffect(() => select(initialTab), [initialTab]);
  const actions: Actions = {
    busy,
    run: async (operation) => {
      setBusy(true);
      try {
        const message = await operation();
        if (message) notify(message);
      } catch (e) {
        notify(e);
      } finally {
        ask(undefined);
        setBusy(false);
        refresh();
      }
    },
    confirm: (title, message, operation) => ask({ title, message, operation }),
  };
  const count =
    mcps?.items.filter((i) => i.sync_status === "synced").length || 0;
  const installed =
    skills?.items.filter(
      (i) => i.status === "installed" || i.status === "external",
    ).length || 0;
  const error = tab === "mcp" ? mcpError : skillError;
  return (
    <>
      <Modal
        title={"MCP 与技能 · " + agent.display_name}
        icon={<AgentIcon agentId={agent.id} />}
        onClose={() => {
          if (!busy) onClose();
        }}
      >
        <div className="agent-extensions-modal">
          <div className="ext-agent-bar">
            <div>
              {mcps?.config_path && (
                <small title={mcps.config_path}>
                  MCP 配置：{mcps.config_path}
                </small>
              )}
              {skills?.primary_dir && (
                <small title={skills.primary_dir}>
                  技能目录：{skills.primary_dir}
                </small>
              )}
              {!!skills?.compat_dirs.length && (
                <small title={skills.compat_dirs.join("、")}>
                  兼容：{skills.compat_dirs.join("、")}
                </small>
              )}
              {mcps &&
                skills &&
                !mcps.supports_mcp_sync &&
                !skills.supports_skills_install && (
                  <small>不支持本机文件同步，仅可管理注册表与预览</small>
                )}
            </div>
            <button
              disabled={busy}
              onClick={() => {
                bump((n) => n + 1);
                refresh();
              }}
            >
              <RefreshCw />
              刷新检测
            </button>
          </div>
          {agent.status === "uninstalled" && (
            <div className="host-note">未检测到本机安装，仍可预置配置</div>
          )}
          <div role="tablist" className="view-tabs" aria-label="扩展类型">
            <button
              role="tab"
              aria-selected={tab === "mcp"}
              onClick={() => select("mcp")}
            >
              MCP 服务 ({count}/{mcps?.items.length || 0})
            </button>
            <button
              role="tab"
              aria-selected={tab === "skills"}
              onClick={() => select("skills")}
            >
              Skills 技能 ({installed})
            </button>
          </div>
          {error ? (
            <div role="alert" className="host-note failure">
              {error}
            </div>
          ) : tab === "mcp" ? (
            mcps ? (
              <McpPanel
                {...actions}
                {...{ agent, mcps, refresh, rev: rev + refreshKey }}
              />
            ) : (
              <Loading />
            )
          ) : skills ? (
            <SkillsPanel {...actions} {...{ agent, skills, refreshKey }} />
          ) : (
            <Loading />
          )}
        </div>
      </Modal>
      {question && (
        <ConfirmModal
          title={question.title}
          confirm="确认"
          busy={busy}
          onClose={() => ask(undefined)}
          onConfirm={() => actions.run(question.operation)}
        >
          {question.message}
        </ConfirmModal>
      )}
    </>
  );
}
