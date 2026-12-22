import { useState, type ReactNode } from "react";
import { Bot, ChevronDown, CircleAlert, Timer, Tags } from "lucide-react";
import { AgentIcon } from "./AgentIcon";
import {
  api,
  displayName,
  notify,
  ProtocolTag,
  statusLabels,
  Tag,
  type AgentList,
  type Connector,
  type ConnectorReplyPolicy,
  type useBindingEditor,
} from "./ui";

type Rules = Omit<ConnectorReplyPolicy, "default_badge_text" | "preview">;

export function formatPauseDuration(seconds: number) {
  return seconds % 60 === 0 ? seconds / 60 + " 分钟" : seconds + " 秒";
}

export function effectiveTakeoverLabel(c: Connector) {
  switch (c.takeover_runtime.effective_mode) {
    case "owner_read_polling_fallback":
      return "已读辅助检测";
    case "owner_reply_degraded":
      return "按本人回复（已读不可用）";
    case "owner_read":
      return "本人已读";
    case "owner_reply":
      return "本人回复";
  }
}

export function ruleSummary(c: Connector) {
  const p = c.reply_policy;
  return [
    p.silence_seconds + " 秒静默",
    effectiveTakeoverLabel(c),
    p.reply_badge_enabled ? p.reply_badge_text : "隐藏标签",
  ].join(" · ");
}

export async function resume(
  cid: string,
  refresh: () => void,
  conversation?: string,
) {
  try {
    await api(
      "connectors/" +
        cid +
        "/pauses" +
        (conversation
          ? "?conversation_id=" + encodeURIComponent(conversation)
          : ""),
      "DELETE",
    );
    refresh();
    notify("已解除暂停，下一条消息将重新判断");
  } catch (error) {
    notify(error);
  }
}

export type ConnectorEditorProps = {
  connector: Connector;
  agents: AgentList["items"];
  editor: ReturnType<typeof useBindingEditor>;
  refresh: () => void;
};

export default function ConnectorRuleCard({
  connector: c,
  agents,
  editor,
  refresh,
  embedded = false,
  hideRawConfig = false,
  onSavingChange,
  children,
}: ConnectorEditorProps & {
  embedded?: boolean;
  hideRawConfig?: boolean;
  onSavingChange?: (saving: boolean) => void;
  children?: ReactNode;
}) {
  const { default_badge_text, preview, ...saved } = c.reply_policy;
  const [changes, edit] = useState<Partial<Rules>>({});
  const p = { ...saved, ...changes };
  const patch = (next: Partial<Rules>) =>
    edit((prev) => ({ ...prev, ...next }));
  const [saving, setSaving] = useState(false);
  const [unit, setUnit] = useState<number>();
  const scale = unit ?? (saved.takeover_pause_seconds % 60 === 0 ? 60 : 1);
  const [error, fail] = useState("");
  const badge = p.reply_badge_text.trim().replace(/\s+/g, " ");
  const invalidBadge = p.reply_badge_enabled && !badge;
  const validTime =
    p.silence_seconds >= 1 &&
    p.silence_seconds <= 600 &&
    Number.isInteger(p.takeover_pause_seconds) &&
    p.takeover_pause_seconds >= 1 &&
    p.takeover_pause_seconds <= 86400;
  const changed = (Object.keys(saved) as (keyof Rules)[]).some(
    (key) => saved[key] !== p[key],
  );
  const degraded =
    p.takeover_detection_mode === "owner_read" &&
    !c.capabilities.supports_read_receipt_event;
  const b = c.binding;
  const name = displayName(c.id);
  const example = "收到，我看完同步你。";

  async function save() {
    setSaving(true);
    onSavingChange?.(true);
    fail("");
    try {
      await api("connectors/" + c.id + "/reply-policy", "PATCH", changes);
      edit({});
      setUnit(undefined);
      refresh();
      notify(name + "回复规则已生效");
    } catch (e) {
      fail(e instanceof Error ? e.message : "保存失败");
    } finally {
      setSaving(false);
      onSavingChange?.(false);
    }
  }

  function reset() {
    const sim = c.id === "simulator";
    edit({
      silence_seconds: sim ? 5 : 30,
      pause_on_owner_takeover: true,
      takeover_pause_seconds: sim ? 300 : 1800,
      takeover_detection_mode: c.id === "feishu" ? "owner_reply" : "owner_read",
      reply_badge_enabled: true,
      reply_badge_text: default_badge_text,
    });
    setUnit(60);
    fail("");
  }

  const sectionClass = embedded
    ? "rule-section config-section"
    : "rule-section";
  const RuleHeading = embedded ? "h3" : "h2";
  const actions = (
    <div className={embedded ? "modal-sticky-actions" : "row wrap"}>
      {error ? (
        <small role="alert">{error}</small>
      ) : (
        embedded && (
          <small role="status">
            {saving
              ? "正在保存…"
              : invalidBadge || !validTime
                ? "请检查规则设置"
                : changed
                  ? "有未保存的更改"
                  : "规则已生效"}
          </small>
        )
      )}
      <button
        type="button"
        className="primary"
        disabled={saving || !changed || invalidBadge || !validTime}
        onClick={save}
      >
        {saving ? "正在保存…" : "保存规则"}
      </button>
      <button type="button" disabled={saving} onClick={reset}>
        恢复默认
      </button>
    </div>
  );

  return (
    <section
      className={
        embedded ? "connector-rule-editor" : "card connector-rule-card"
      }
      aria-label={name + "回复规则"}
      id={"rules-" + c.id}
    >
      {!embedded && (
        <header>
          <h2>{name}</h2>
          <Tag color={c.available ? "green" : ""}>
            {c.available ? "已就绪" : c.config.enabled ? "待连接" : "未启用"}
          </Tag>
        </header>
      )}
      <div className={sectionClass}>
        {embedded && (
          <div className="config-section-head">
            <h3>
              <Bot />
              归属 Agent（1:1 绑定）
            </h3>
            <small>切换后立即生效</small>
          </div>
        )}
        <div className="row wrap rule-owner">
          {b.agent_id ? <AgentIcon agentId={b.agent_id} /> : null}
          <select
            aria-label={name + "归属 Agent"}
            id={"owner-" + c.id}
            value={b.agent_id || ""}
            disabled={editor.busy}
            onChange={(e) => editor.save(c.id, e.target.value, true)}
          >
            <option value="" disabled>
              选择归属 Agent
            </option>
            {agents
              .filter((a) => a.linked)
              .map((a) => (
                <option key={a.id} value={a.id}>
                  {a.display_name} ·{" "}
                  {a.status === "linked_stopped"
                    ? "已停止"
                    : statusLabels[a.status]}
                </option>
              ))}
          </select>
          {b.agent_id && (
            <button
              className="link"
              disabled={editor.busy}
              onClick={() => editor.save(c.id, "", false)}
            >
              解绑
            </button>
          )}
        </div>
        {embedded && !agents.some((agent) => agent.linked) && (
          <small>
            暂无可绑定的 Agent，请先
            <a href="#agents" className="link">
              前往链接底座
            </a>
          </small>
        )}
        <div className="row wrap">
          {b.agent_protocol && <ProtocolTag protocol={b.agent_protocol} />}
          <Tag color={b.routable ? "green" : "orange"}>
            {b.routable
              ? "可路由"
              : b.agent_id
                ? "未运行 · 暂停代回"
                : "未绑定 · 暂停代回"}
          </Tag>
          {c.active_pauses_count > 0 && (
            <>
              <Tag color="orange">{c.active_pauses_count} 个会话暂停中</Tag>
              <button className="link" onClick={() => resume(c.id, refresh)}>
                解除暂停
              </button>
            </>
          )}
        </div>
      </div>
      <fieldset className={sectionClass} disabled={saving}>
        <RuleHeading>
          <Timer />
          {embedded ? "独立回复规则" : "回复规则"}
        </RuleHeading>
        <label className="row rule-value">
          静默时长（秒）
          <input
            type="number"
            min={1}
            max={600}
            step="any"
            value={p.silence_seconds || ""}
            placeholder="1–600"
            onChange={(e) => patch({ silence_seconds: Number(e.target.value) })}
          />
        </label>
        <div className="rule-presets">
          {[5, 15, 30, 60].map((n) => (
            <button
              key={n}
              aria-pressed={p.silence_seconds === n}
              onClick={() => patch({ silence_seconds: n })}
            >
              {n}s
            </button>
          ))}
        </div>
        <div className="rule-line">
          <b>本人接管后暂停回复</b>
          <button
            role="switch"
            className="toggle"
            aria-label="本人接管后暂停回复"
            aria-checked={p.pause_on_owner_takeover}
            onClick={() =>
              patch({
                pause_on_owner_takeover: !p.pause_on_owner_takeover,
                ...(p.takeover_pause_seconds < 1 ||
                p.takeover_pause_seconds > 86400
                  ? { takeover_pause_seconds: saved.takeover_pause_seconds }
                  : {}),
              })
            }
          />
        </div>
        {p.pause_on_owner_takeover ? (
          <>
            <div className="row rule-value">
              <label htmlFor={c.id + "-pause"}>暂停时长</label>
              <input
                id={c.id + "-pause"}
                type="number"
                min={1 / scale}
                max={86400 / scale}
                step="any"
                value={p.takeover_pause_seconds / scale || ""}
                onChange={(e) =>
                  patch({
                    takeover_pause_seconds: Math.round(
                      Number(e.target.value) * scale,
                    ),
                  })
                }
              />
              <select
                aria-label="暂停时长单位"
                value={scale}
                onChange={(e) => setUnit(+e.target.value)}
              >
                <option value={1}>秒</option>
                <option value={60}>分钟</option>
              </select>
            </div>
            <div className="rule-presets">
              {[5, 15, 30, 60].map((n) => (
                <button
                  key={n}
                  aria-pressed={p.takeover_pause_seconds === n * 60}
                  onClick={() => {
                    setUnit(60);
                    patch({ takeover_pause_seconds: n * 60 });
                  }}
                >
                  {n} 分
                </button>
              ))}
            </div>
          </>
        ) : (
          <small>接管仅取消当前批次，后续消息可继续代回。</small>
        )}
        {!validTime && (
          <small role="alert">
            静默时长为 1–600 秒，暂停时长为 1 秒至 24 小时。
          </small>
        )}
        <b>接管判断方式</b>
        <div className="rule-modes" role="radiogroup" aria-label="接管判断方式">
          {(["owner_reply", "owner_read"] as const).map((mode) => (
            <label key={mode}>
              <input
                type="radio"
                name={"mode-" + c.id}
                value={mode}
                checked={p.takeover_detection_mode === mode}
                onChange={() => patch({ takeover_detection_mode: mode })}
              />
              {mode === "owner_reply" ? "本人回复" : "本人已读"}
            </label>
          ))}
        </div>
        {degraded ? (
          <div className="capability-notice" role="status">
            <CircleAlert size={16} />
            <span>{c.capabilities.takeover_detection_note}</span>
          </div>
        ) : (
          <small>
            {p.takeover_detection_mode === "owner_read"
              ? c.capabilities.takeover_detection_note
              : c.capabilities.supports_read_receipt_event
                ? "本人回复即接管，已读不影响代回。"
                : "此通道无实时已读回执，仅按本人回复接管。"}
          </small>
        )}
      </fieldset>
      <fieldset className={sectionClass + " rule-badge"} disabled={saving}>
        <div className="rule-line">
          <RuleHeading>
            <Tags />
            AI 分身标签
          </RuleHeading>
          <small>{p.reply_badge_enabled ? "已显示" : "已隐藏"}</small>
          <button
            className="toggle"
            role="switch"
            aria-checked={p.reply_badge_enabled}
            aria-label="在代回消息前显示分身标签"
            onClick={() =>
              patch({ reply_badge_enabled: !p.reply_badge_enabled })
            }
          />
        </div>
        <label>
          <span className="row">
            自定义标签文案
            <small>{Array.from(p.reply_badge_text).length} / 32</small>
          </span>
          <input
            autoComplete="off"
            aria-label="自定义标签文案"
            maxLength={32}
            aria-invalid={invalidBadge}
            value={p.reply_badge_text}
            placeholder={default_badge_text}
            onChange={(e) => patch({ reply_badge_text: e.target.value })}
          />
        </label>
        {invalidBadge && <small role="alert">开启时文案不能为空</small>}
        <small>
          修改标签文案后，系统会自动保留并识别历史标签，避免将历史代回误判为本人接管。
        </small>
        <div className="badge-preview" aria-live="polite">
          <small>消息预览{!p.reply_badge_enabled && "（不拼接标签）"}</small>
          <div>
            {p.reply_badge_enabled && badge ? badge + " " + example : example}
          </div>
        </div>
        {!embedded && actions}
        {!hideRawConfig && (
          <details>
            <summary>
              查看通道配置
              <ChevronDown size={15} />
            </summary>
            <pre>{JSON.stringify(c.config, null, 2)}</pre>
          </details>
        )}
      </fieldset>
      {children}
      {embedded && actions}
    </section>
  );
}
