import { useEffect, useState } from "react";
import {
  Bird,
  CheckCircle2,
  ChevronDown,
  Copy,
  Download,
  LoaderCircle,
  PlugZap,
  Radio,
  RefreshCw,
  Send,
  Terminal,
  Unplug,
} from "lucide-react";
import {
  api,
  type CLIConnectorStatus,
  type CLIStatusList,
  clock,
  type Connector,
  names,
  notify,
  Tag,
} from "./ui";

const states = {
  disconnected: ["未连接", ""],
  connecting: ["连接中", "purple"],
  connected: ["已连接监听", "green"],
  reconnecting: ["重连中", "orange"],
  needs_auth: ["需本机授权", "amber"],
  error: ["连接异常", "red"],
};

function RetryTime({ at }: { at: number }) {
  const [now, tick] = useState(Date.now);
  useEffect(() => {
    const id = window.setInterval(() => tick(Date.now()), 500);
    return () => clearInterval(id);
  }, []);
  return <span>{Math.max(0, Math.ceil((at - now) / 1000))} 秒后重试</span>;
}

export function AdvancedConfig({
  config,
  platform,
  className,
}: {
  config: Connector["config"];
  platform?: CLIConnectorStatus["platform"];
  className: string;
}) {
  return (
    <details className={className}>
      <summary>
        高级配置
        {platform &&
          " · " + (platform === "dingtalk" ? "Webhook" : "Webhook / WS")}
        <ChevronDown size={15} />
      </summary>
      {platform && (
        <p>
          在工作区 workspace.yaml 中配置并重启服务。连接 CLI
          会切换当前接入模式。
        </p>
      )}
      <pre>{JSON.stringify(config, null, 2)}</pre>
    </details>
  );
}

export default function CLIConnectorCard({
  connector,
  status: s,
  refresh,
  embedded = false,
  hideAdvanced = false,
}: {
  connector: Connector;
  status: CLIConnectorStatus;
  refresh: () => void;
  embedded?: boolean;
  hideAdvanced?: boolean;
}) {
  const [busy, setBusy] = useState("");
  const [choice, choose] = useState("");
  const ding = s.platform === "dingtalk";
  const platform = names[s.platform];
  const active = s.profiles.filter((p) => p.status === "active");
  const selected =
    active.find((p) => p.profile === choice) ||
    active.find((p) => p.profile === s.selected_profile) ||
    (active.length === 1 && s.auth_status === "authenticated"
      ? active[0]
      : undefined);
  const installing = s.install_status === "installing";
  const failed = s.install_status === "failed";
  const listening = ["connecting", "connected", "reconnecting"].includes(
    s.connection_status,
  );
  const authorized =
    s.auth_status === "authenticated" ||
    (ding &&
      s.auth_status === "expired" &&
      !!selected &&
      choice === selected.profile);
  const canConnect = authorized && (!ding || !!selected);
  const [label, color] = installing
    ? ["安装中", "purple"]
    : !s.installed
      ? ["未安装", ""]
      : !listening && ["expired", "needs_auth"].includes(s.auth_status)
        ? states.needs_auth
        : states[s.connection_status];
  const Icon = ding ? Send : Bird;
  const binding = connector.binding;
  async function act(action: "connect" | "disconnect" | "install" | "refresh") {
    setBusy(action);
    try {
      if (action === "refresh") {
        await api<CLIStatusList>("connectors/cli/status?refresh=true");
      } else {
        await api(
          "connectors/" + s.platform + "/cli/" + action,
          "POST",
          action === "connect" && ding ? { profile: selected?.profile } : {},
        );
        notify(
          platform +
            { connect: "已连接", disconnect: "已断开", install: "开始安装" }[
              action
            ],
        );
      }
    } catch (e) {
      notify(e);
    } finally {
      setBusy("");
      refresh();
    }
  }
  return (
    <section
      className={embedded ? "config-section cli-embedded" : "card cli-card"}
      aria-label={platform + " CLI"}
    >
      <header className={embedded ? "config-section-head" : undefined}>
        {!embedded && (
          <div className={"tile " + (ding ? "blue" : "green")}>
            <Icon size={21} />
          </div>
        )}
        <div className="cli-title">
          {embedded ? (
            <h3>
              <Terminal />
              官方 CLI 连接与认证
            </h3>
          ) : (
            <h2>
              {platform}
              <Tag color="blue">CLI 推荐</Tag>
            </h2>
          )}
          <small>
            {s.binary}
            {s.version && " · v" + s.version}
          </small>
        </div>
        <Tag color={color}>
          {s.connection_status === "connected" && <i className="dot" />}
          {label}
        </Tag>
        <button
          title="重新检测"
          aria-label={"重新检测" + platform}
          className="ghost icon"
          disabled={!!busy || installing}
          onClick={() => act("refresh")}
        >
          <RefreshCw className={busy === "refresh" ? "spin" : ""} />
        </button>
      </header>
      <div className="form cli-body">
        {s.installed ? (
          <div className="row cli-path">
            <Terminal size={16} />
            <code title={s.binary_path || ""}>{s.binary_path}</code>
          </div>
        ) : (
          <p>
            安装 {s.binary} 后，在本机终端完成{ding ? "扫码登录" : "飞书授权"}
            。凭据由本机 CLI 管理。
          </p>
        )}
        {s.install_error && (
          <div className="host-note failure" role="alert">
            {s.install_error}
          </div>
        )}
        {(!s.installed || failed || installing) && (
          <button
            className="primary"
            disabled={!!busy || installing || listening}
            onClick={() => act("install")}
          >
            {installing ? (
              <>
                <LoaderCircle className="spin" />
                正在安装
              </>
            ) : (
              <>
                <Download />
                {failed ? "重试安装" : "下载并安装 CLI"}
              </>
            )}
          </button>
        )}
        {(installing || !!s.install_log_tail.length) && (
          <details className="cli-log" open={installing || failed}>
            <summary>
              <Terminal size={15} />
              安装日志
              <ChevronDown size={14} />
            </summary>
            <pre>{s.install_log_tail.join("\n") || "等待安装程序输出…"}</pre>
          </details>
        )}
        {s.installed && (
          <>
            <div className="row wrap cli-account">
              {authorized ? (
                <Tag color="green">
                  <CheckCircle2 size={13} />
                  已登录
                </Tag>
              ) : (
                <Tag color="amber">
                  {s.auth_status === "expired"
                    ? "授权已过期"
                    : s.auth_status === "error"
                      ? "检测异常"
                      : "待授权"}
                </Tag>
              )}
              {ding && s.profiles.length > 0 ? (
                <div className="select">
                  <select
                    aria-label="钉钉 Profile"
                    value={selected?.profile || ""}
                    disabled={listening || !!busy}
                    onChange={(e) => choose(e.target.value)}
                  >
                    <option value="" disabled>
                      选择钉钉 Profile
                    </option>
                    {s.profiles.map((p) => (
                      <option
                        key={p.profile}
                        value={p.profile}
                        disabled={p.status !== "active"}
                      >
                        {[p.user_name, p.corp_name]
                          .filter(Boolean)
                          .join(" · ") || p.profile}{" "}
                        ·{" "}
                        {p.status === "active"
                          ? "有效"
                          : p.status === "expired"
                            ? "已过期"
                            : "不可用"}
                        {p.is_current ? "（当前）" : ""}
                      </option>
                    ))}
                  </select>
                  <ChevronDown />
                </div>
              ) : (
                <>
                  {s.account_name && <b>{s.account_name}</b>}
                  {s.auth_identities.map((id) => (
                    <Tag key={id} color="teal">
                      {id}
                    </Tag>
                  ))}
                </>
              )}
            </div>
            {["needs_auth", "expired"].includes(s.auth_status) &&
              !authorized && (
                <div className="host-note">
                  {s.auth_hint}
                  <div className="row auth-command">
                    <code>{s.auth_command}</code>
                    <button
                      className="ghost icon"
                      title="复制授权命令"
                      aria-label="复制授权命令"
                      onClick={async () => {
                        try {
                          await navigator.clipboard.writeText(s.auth_command);
                          notify("授权命令已复制");
                        } catch {
                          notify(new Error("请手动复制授权命令"));
                        }
                      }}
                    >
                      <Copy />
                    </button>
                  </div>
                  <button
                    className="link"
                    disabled={!!busy}
                    onClick={() => act("refresh")}
                  >
                    刷新登录态
                  </button>
                </div>
              )}
            {!listening && !failed && (
              <button
                className="primary"
                disabled={!canConnect || !!busy || installing}
                onClick={() => act("connect")}
              >
                <PlugZap />
                {busy === "connect" ? "连接中…" : "一键连接并监听消息"}
              </button>
            )}
          </>
        )}
        {listening && (
          <>
            <div className="row wrap cli-monitor" aria-live="polite">
              <Radio size={16} />
              已接收 {s.events_received} 条事件
              {s.last_event_at_ms && (
                <span>最近 {clock(s.last_event_at_ms)}</span>
              )}
              {s.pid && <span>PID {s.pid}</span>}
              {s.connection_status === "reconnecting" && (
                <>
                  第 {s.reconnect_attempt} / {s.max_reconnect_attempts} 次
                  {s.next_retry_at_ms && <RetryTime at={s.next_retry_at_ms} />}
                </>
              )}
            </div>
            <button
              disabled={busy === "disconnect"}
              onClick={() => act("disconnect")}
            >
              <Unplug />
              断开连接
            </button>
            {!binding.routable && s.connection_status === "connected" && (
              <div className="host-note">
                通道已监听，但未绑定运行中的 Agent，收到的消息暂不自动代回。{" "}
                {binding.agent_id ? (
                  <a href="#agents" className="link">
                    前往启动
                  </a>
                ) : (
                  <button
                    className="link"
                    onClick={() => {
                      const owner = document.getElementById(
                        "owner-" + s.platform,
                      );
                      owner?.scrollIntoView({
                        behavior: matchMedia("(prefers-reduced-motion: reduce)")
                          .matches
                          ? "auto"
                          : "smooth",
                        block: "center",
                      });
                      owner?.focus({ preventScroll: true });
                    }}
                  >
                    立即绑定
                  </button>
                )}
              </div>
            )}
          </>
        )}
        {s.last_error && (
          <div className="host-note failure" role="alert">
            {s.last_error}
          </div>
        )}
      </div>
      {!hideAdvanced && (
        <AdvancedConfig
          className="cli-advanced"
          config={connector.config}
          platform={s.platform}
        />
      )}
    </section>
  );
}
