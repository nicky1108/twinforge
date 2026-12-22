import { useEffect, useState } from "react";
import { Tags } from "lucide-react";
import { api, notify, type ReplyBadgeConfig, Tag } from "./ui";

const example = "收到，我看完同步你。";

export default function ReplyBadgeCard({
  config,
  refresh,
}: {
  config: ReplyBadgeConfig;
  refresh: () => void;
}) {
  const [enabled, toggle] = useState(config.reply_badge_enabled);
  const [text, edit] = useState(config.reply_badge_text);
  const [busy, saving] = useState(false);
  const clean = text.trim().replace(/\s+/g, " ");
  const changed = enabled !== config.reply_badge_enabled || clean !== config.reply_badge_text;
  const error = enabled && !clean ? "开启时文案不能为空" : "";
  const preview = enabled ? (clean || config.default_badge_text) + " " + example : example;
  useEffect(() => {
    toggle(config.reply_badge_enabled);
    edit(config.reply_badge_text);
  }, [config.reply_badge_enabled, config.reply_badge_text]);

  async function save() {
    saving(true);
    try {
      const result = await api<ReplyBadgeConfig>("orchestration/reply-badge", "PUT", {
        reply_badge_enabled: enabled,
        reply_badge_text: text,
      });
      edit(result.reply_badge_text);
      refresh();
      notify("回复标签已保存并生效");
    } catch (e) {
      notify(e);
    } finally {
      saving(false);
    }
  }

  return (
    <section className="card reply-badge" aria-label="回复标签">
      <header>
        <h2><Tags />回复标签</h2>
        <Tag color={enabled ? "green" : ""}>{enabled ? "已显示" : "已隐藏"}</Tag>
      </header>
      <div className="form">
        <div className="row">
          <button
            className="toggle"
            role="switch"
            aria-checked={enabled}
            aria-label="在代回消息前显示分身标签"
            disabled={busy}
            onClick={() => toggle(!enabled)}
          />
          在代回消息前显示分身标签
        </div>
        <label>
          <span className="row">自定义标签文案<small>{Array.from(text).length} / 32</small></span>
          <input
            aria-label="自定义标签文案"
            autoComplete="off"
            maxLength={32}
            aria-invalid={!!error}
            value={text}
            placeholder={config.default_badge_text}
            disabled={busy}
            className={enabled ? "" : "muted-input"}
            onChange={(e) => edit(e.target.value)}
          />
        </label>
        {error && <small role="alert">{error}</small>}
        <div className="badge-preview" aria-live="polite">
          <small>消息预览{!enabled && "（不拼接标签）"}</small>
          <div>{preview}</div>
        </div>
        <div className="row wrap">
          <button className="primary" onClick={save} disabled={busy || !changed || !!error}>
            {busy ? "正在保存…" : "保存设置"}
          </button>
          <button disabled={busy} onClick={() => {
            toggle(true);
            edit(config.default_badge_text);
          }}>恢复默认</button>
        </div>
        <p>保存后立即用于钉钉、飞书、Webhook 和模拟器的所有代回，包括降级与婉拒回复。隐藏后仍会识别分身回复，避免自循环和误判本人接管。</p>
      </div>
    </section>
  );
}
