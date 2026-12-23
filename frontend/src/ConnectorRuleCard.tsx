import { useState, type ReactNode } from "react";
import {
  Bot,
  ChevronDown,
  CircleAlert,
  Filter,
  Timer,
  Tags,
} from "lucide-react";
import { AgentIcon } from "./AgentIcon";
import { ConnectorPlugins } from "./ReplyPlugins";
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
  type MessageFilterPolicy,
  type useBindingEditor,
} from "./ui";

type Rules = Omit<
  ConnectorReplyPolicy,
  "default_badge_text" | "default_message_filter" | "preview" | "message_filter"
>;

const filterSwitches = [
  ["filter_bots_and_digital_employees", "机器人和数字员工", "机器人"],
  ["filter_system_and_functional_messages", "系统、工作通知和功能消息", "通知"],
  ["filter_assistant_accounts", "助手类账号", "助手"],
] as const;
const filterLists = {
  assistant_keywords: ["助手关键词", 50, 40, "匹配发送者名称中的任意关键词。"],
  ignored_sender_keywords: [
    "忽略发送者关键词",
    50,
    64,
    "匹配发送者名称或 ID 中的关键词。",
  ],
  ignored_message_types: [
    "忽略消息类型",
    30,
    40,
    "输入类型标识，或点击下方标签添加和移除。",
  ],
  ignored_text_patterns: [
    "忽略内容关键词",
    50,
    64,
    "默认匹配包含的文字，^前缀 只匹配开头。不支持正则表达式。",
  ],
  allowed_senders: [
    "白名单例外",
    100,
    64,
    "精确匹配发送者名称或 ID。工作区黑名单始终生效。",
  ],
} as const;
type ListKey = keyof typeof filterLists;
type FilterDraft = Partial<
  Pick<MessageFilterPolicy, (typeof filterSwitches)[number][0]>
> &
  Partial<Record<ListKey, string | string[]>>;
const customLists = [
  "ignored_sender_keywords",
  "ignored_message_types",
  "ignored_text_patterns",
  "allowed_senders",
] as const;
const commonTypes = [
  "image",
  "voice",
  "file",
  "video",
  "card",
  "interactive",
  "work_notice",
];

export function filterSummary(filter: MessageFilterPolicy) {
  const enabled = filterSwitches.filter(([key]) => filter[key]);
  const custom =
    filter.ignored_sender_keywords.length +
    filter.ignored_message_types.length +
    filter.ignored_text_patterns.length;
  const builtins = enabled.map(([, , short]) => short).join("/");
  const label =
    [builtins, custom ? (builtins ? "+" : "") + custom + "自定义" : ""]
      .filter(Boolean)
      .join(" ") || "已关闭";
  const details = [
    ...enabled.map(([, name]) => name),
    ...customLists
      .filter((key) => filter[key].length)
      .map((key) => filterLists[key][0] + " " + filter[key].length + " 条"),
  ].join(" · ");
  return { label, details: details || label };
}

export function splitFilterList(text: string, lower = false) {
  const values = new Map<string, string>();
  for (const raw of text.split(/[,，\n]/)) {
    const value = raw.trim();
    const key = value.toLowerCase();
    if (key && !values.has(key)) values.set(key, lower ? key : value);
  }
  return Array.from(values.values());
}

export function filterPatch(
  saved: MessageFilterPolicy,
  draft: FilterDraft,
): Partial<MessageFilterPolicy> {
  // Keep separators intact while typing. Compare the parsed arrays when saving.
  const fields = Object.entries(draft).map(
    ([key, value]) =>
      [
        key,
        typeof value === "string"
          ? splitFilterList(value, key === "ignored_message_types")
          : value,
      ] as const,
  );
  return Object.fromEntries(
    fields.filter(
      ([key, value]) =>
        JSON.stringify(value) !==
        JSON.stringify(saved[key as keyof MessageFilterPolicy]),
    ),
  );
}

function listError(key: ListKey, values: string[]) {
  const [, count, size] = filterLists[key];
  if (values.length > count) return "最多填写 " + count + " 条";
  if (values.some((value) => Array.from(value).length > size))
    return "每条最多 " + size + " 个字符";
  if (
    key === "ignored_message_types" &&
    values.some((value) => !/^[a-z0-9][a-z0-9_.:-]*$/.test(value))
  )
    return "类型需以字母或数字开头，仅支持字母、数字及 _ . : -";
  if (key === "ignored_text_patterns" && values.includes("^"))
    return "请在 ^ 后填写要匹配的前缀";
  return "";
}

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
  const {
    default_badge_text,
    default_message_filter,
    message_filter: savedFilter,
    preview,
    ...saved
  } = c.reply_policy;
  const [draft, setDraft] = useState<FilterDraft>({});
  const changeFilter = (next: FilterDraft) => {
    setDraft((prev) => ({ ...prev, ...next }));
    fail("");
  };
  const filterChanges = filterPatch(savedFilter, draft);
  const filters = { ...savedFilter, ...filterChanges };
  const invalidFilter = (Object.keys(filterLists) as ListKey[]).some((key) =>
    listError(key, filters[key]),
  );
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
  const payload = {
    ...Object.fromEntries(
      Object.entries(changes).filter(
        ([key, value]) => saved[key as keyof Rules] !== value,
      ),
    ),
    ...(Object.keys(filterChanges).length
      ? { message_filter: filterChanges }
      : {}),
  };
  const changed = Object.keys(payload).length > 0;
  const invalid = invalidBadge || !validTime || invalidFilter;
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
      await api("connectors/" + c.id + "/reply-policy", "PATCH", payload);
      setDraft({});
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
    setDraft(default_message_filter);
    fail("");
  }

  function filterField(key: ListKey) {
    const [label, limit, , hint] = filterLists[key];
    const raw = draft[key] ?? savedFilter[key];
    const values = filters[key];
    const error = listError(key, values);
    return (
      <div className="filter-field">
        <label>
          <span className="row">
            {label}
            <small className="tabular">
              {values.length}/{limit}
            </small>
          </span>
          <textarea
            aria-label={label}
            aria-invalid={!!error}
            autoComplete="off"
            spellCheck={false}
            rows={key === "assistant_keywords" ? 3 : 2}
            value={typeof raw === "string" ? raw : raw.join("，")}
            onChange={(e) => changeFilter({ [key]: e.target.value })}
          />
        </label>
        {error ? <small role="alert">{error}</small> : <small>{hint}</small>}
        {key === "ignored_message_types" && (
          <div className="filter-tags row wrap" aria-label="常用消息类型">
            {commonTypes.map((type) => (
              <button
                key={type}
                type="button"
                aria-pressed={values.includes(type)}
                onClick={() =>
                  changeFilter({
                    ignored_message_types: values.includes(type)
                      ? values.filter((v) => v !== type)
                      : [...values, type],
                  })
                }
              >
                {type}
              </button>
            ))}
          </div>
        )}
      </div>
    );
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
              : invalid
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
        disabled={saving || !changed || invalid}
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
      <fieldset
        className={sectionClass + " message-filter"}
        disabled={saving}
        id={"message-filter-" + c.id}
        tabIndex={-1}
        aria-label="消息过滤规则"
      >
        <div className="config-section-head">
          <RuleHeading>
            <Filter />
            消息过滤规则
          </RuleHeading>
          <button
            className="link"
            type="button"
            onClick={() => {
              setDraft(default_message_filter);
              fail("");
            }}
          >
            恢复默认过滤
          </button>
        </div>
        <small>
          拦截后不进入静默等待或自动代回。本人接管、已读和撤回仍然生效。
        </small>
        {filterSwitches.map(([key, label]) => (
          <div className="rule-line" key={key}>
            <b>{label}</b>
            <button
              className="toggle"
              role="switch"
              type="button"
              aria-label={label}
              aria-checked={filters[key]}
              onClick={() => changeFilter({ [key]: !filters[key] })}
            />
          </div>
        ))}
        <small>以下列表用逗号、中文逗号或换行分隔，不区分大小写。</small>
        {filterField("assistant_keywords")}
        <details open={customLists.some((key) => savedFilter[key].length > 0)}>
          <summary>
            自定义规则与白名单
            <ChevronDown size={15} />
          </summary>
          <div className="filter-custom">
            {customLists.map((key) => (
              <div key={key}>{filterField(key)}</div>
            ))}
          </div>
        </details>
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
      <ConnectorPlugins connector={c} />
      {children}
      {embedded && actions}
    </section>
  );
}
