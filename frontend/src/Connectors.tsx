import { useState } from "react";
import { RefreshCw, SlidersHorizontal } from "lucide-react";
import { AgentIcon } from "./AgentIcon";
import { ConnectorIcon } from "./ConnectorIcon";
import { ConnectorConfigModal } from "./ConnectorConfigModal";
import {
  effectiveTakeoverLabel,
  filterSummary,
  formatPauseDuration,
} from "./ConnectorRuleCard";
import {
  api,
  displayName,
  Heading,
  Loading,
  notify,
  ProtocolTag,
  Tag,
  useBindingEditor,
  useData,
  type AgentList,
  type CLIStatusList,
  type Connector,
  type RevProps,
} from "./ui";

export type ConnectorStatusBadge = {
  label: string;
  color: "" | "green" | "purple" | "orange" | "amber" | "red" | "blue";
  dot?: boolean;
  connected?: boolean;
  needsAttention?: boolean;
};

export function getConnectorStatus(c: Connector): ConnectorStatusBadge {
  const { cli } = c;
  if (cli?.install_status === "installing")
    return { label: "安装中", color: "purple" };
  if (!cli?.installed) {
    if (c.available)
      return { label: "已就绪", color: "green", dot: true, connected: true };
    if (cli) return { label: "未安装 CLI", color: "", needsAttention: true };
    return c.config.enabled
      ? { label: "待连接", color: "orange", needsAttention: true }
      : { label: "未启用", color: "", needsAttention: true };
  }
  switch (cli.connection_status) {
    case "connected":
      return {
        label: "已连接监听",
        color: "green",
        dot: true,
        connected: true,
      };
    case "connecting":
      return { label: "连接中", color: "purple" };
    case "reconnecting":
      return { label: "重连中", color: "orange", needsAttention: true };
    case "error":
      return { label: "连接异常", color: "red", needsAttention: true };
    case "needs_auth":
      return { label: "需本机授权", color: "amber", needsAttention: true };
  }
  switch (cli.auth_status) {
    case "needs_auth":
    case "expired":
      return { label: "需本机授权", color: "amber", needsAttention: true };
    case "error":
      return { label: "检测异常", color: "red", needsAttention: true };
    case "authenticated":
      return { label: "已授权 · 未连接", color: "blue", needsAttention: true };
    default:
      return { label: "未连接", color: "", needsAttention: true };
  }
}

export function channelTypeLabel({ cli, config }: Connector) {
  if (!cli) return String(config.mode || "IM 渠道");
  if (config.mode === "webhook" && cli.connection_status !== "connected")
    return "Webhook / CLI · " + cli.binary;
  return "官方 CLI · " + cli.binary + (cli.version ? " · v" + cli.version : "");
}

export function ConnectorCard({
  connector: c,
  onOpen,
}: {
  connector: Connector;
  onOpen: (id: string) => void;
}) {
  const { binding, cli, reply_policy: policy } = c;
  const status = getConnectorStatus(c);
  const name = displayName(c.id);
  const listening = cli?.connection_status === "connected";
  const account = cli?.account_name || cli?.selected_profile;
  const error = cli?.last_error || cli?.install_error;
  const agentError = binding.agent_status === "error";
  const takeover =
    (policy.pause_on_owner_takeover
      ? formatPauseDuration(policy.takeover_pause_seconds)
      : "仅取消当前批次") +
    " · " +
    effectiveTakeoverLabel(c);
  const timing =
    policy.silence_seconds +
    "s · " +
    (policy.reply_badge_enabled ? policy.reply_badge_text : "标签已关闭");
  const filter = filterSummary(policy.message_filter);
  return (
    <section
      className={"card connector-card" + (status.connected ? " connected" : "")}
      aria-label={name}
      onClick={(e) => {
        if ((e.target as Element).closest("a, button, input, select, summary"))
          return;
        e.currentTarget.querySelector("button")?.focus({ preventScroll: true });
        onOpen(c.id);
      }}
    >
      <div className="connector-header">
        <ConnectorIcon connectorId={c.id} />
        <div className="connector-title">
          <h2>{name}</h2>
          <small>{channelTypeLabel(c)}</small>
        </div>
        <Tag color={status.color}>
          {status.dot && <i className="dot" />}
          {status.label}
        </Tag>
      </div>
      <div
        className="connector-binding"
        role="group"
        aria-label="1:1 归属 Agent"
      >
        {binding.agent_id ? (
          <>
            <AgentIcon agentId={binding.agent_id} />
            <b>{binding.agent_name || displayName(binding.agent_id)}</b>
            {binding.agent_protocol && (
              <ProtocolTag protocol={binding.agent_protocol} />
            )}
            <Tag
              color={binding.routable ? "green" : agentError ? "red" : "orange"}
            >
              {binding.routable
                ? "可路由"
                : agentError
                  ? "Agent 异常"
                  : "Agent 未启动"}
            </Tag>
          </>
        ) : (
          <>
            <Tag color="orange">未绑定 Agent</Tag>
            <small>暂不自动代回</small>
          </>
        )}
      </div>
      {listening && (
        <div className="connector-activity tabular">
          {account && <small title={account}>{account}</small>}
          <small>已接收 {cli.events_received} 条事件</small>
          {!binding.routable && (
            <small className="connector-warning">已监听但未路由</small>
          )}
        </div>
      )}
      <dl className="connector-rules-summary">
        <dt>静默 / 标签</dt>
        <dd title={timing}>{timing}</dd>
        <dt>接管暂停</dt>
        <dd title={takeover}>{takeover}</dd>
        <dt>消息过滤</dt>
        <dd title={filter.details}>{filter.label}</dd>
      </dl>
      <div className="connector-footer">
        {error && (
          <small className="connector-card-error" title={error}>
            {error}
          </small>
        )}
        {c.active_pauses_count > 0 && (
          <Tag color="orange">{c.active_pauses_count} 个会话暂停中</Tag>
        )}
        <button
          type="button"
          className={
            status.needsAttention || !binding.routable ? "primary" : ""
          }
          aria-haspopup="dialog"
          aria-label={"配置 · " + name}
          onClick={() => onOpen(c.id)}
        >
          <SlidersHorizontal />
          配置
        </button>
      </div>
    </section>
  );
}

export default function Connectors({ rev }: RevProps) {
  const [agents] = useData<AgentList>("agents", rev);
  const [connectors, refresh] = useData<Connector[]>("connectors", rev);
  if (!connectors || !agents) return <Loading />;
  return (
    <ConnectorsPanel
      connectors={connectors}
      agents={agents.items}
      rev={rev}
      refresh={refresh}
    />
  );
}

const priority = (c: Connector) =>
  c.id === "dingtalk" ? 0 : c.id === "feishu" ? 1 : 2;

export function ConnectorsPanel({
  connectors,
  agents,
  refresh,
}: {
  connectors: Connector[];
  agents: AgentList["items"];
  rev: number;
  refresh: () => void;
}) {
  const [activeId, setActiveId] = useState<string | null>(null);
  const [probing, setProbing] = useState(false);
  const editor = useBindingEditor(refresh);
  const imConnectors = connectors
    .filter((c) => c.id !== "simulator")
    .sort((a, b) => priority(a) - priority(b));
  const activeConnector = imConnectors.find((c) => c.id === activeId);
  const routableCount = imConnectors.filter((c) => c.binding.routable).length;
  const totalPauses = imConnectors.reduce(
    (sum, c) => sum + c.active_pauses_count,
    0,
  );

  async function probeAll() {
    setProbing(true);
    try {
      await api<CLIStatusList>("connectors/cli/status?refresh=true");
      refresh();
      notify("已完成连接器检测");
    } catch (e) {
      notify(e);
    } finally {
      setProbing(false);
    }
  }

  return (
    <>
      <Heading
        title="IM 连接器"
        subtitle="管理本机 IM 渠道接入、1:1 归属 Agent 与独立回复规则。点击卡片进行配置。"
      >
        <button type="button" onClick={probeAll} disabled={probing}>
          <RefreshCw className={probing ? "spin" : ""} />
          重新检测
        </button>
      </Heading>
      <div className="connector-section-head">
        <h2>IM 渠道 ({imConnectors.length})</h2>
        <Tag color="green">{routableCount} 个可路由</Tag>
        {totalPauses > 0 && (
          <Tag color="orange">{totalPauses} 个会话暂停中</Tag>
        )}
      </div>
      <div className="connector-grid">
        {imConnectors.map((c) => (
          <ConnectorCard key={c.id} connector={c} onOpen={setActiveId} />
        ))}
      </div>
      {activeConnector && (
        <ConnectorConfigModal
          key={activeConnector.id}
          connector={activeConnector}
          agents={agents}
          editor={editor}
          refresh={refresh}
          onClose={() => setActiveId(null)}
        />
      )}
    </>
  );
}
