import { useEffect, useState } from "react";
import {
  FileOutput,
  FlaskConical,
  Plus,
  Puzzle,
  Smile,
  Trash2,
} from "lucide-react";
import {
  api,
  clock,
  displayName,
  Empty,
  Heading,
  Loading,
  Modal,
  notify,
  Select,
  Tabs,
  Tag,
  useData,
  type Connector,
  type RevProps,
} from "./ui";

const root = "reply-plugins";
const labels = { material_forward: "材料检索转发", gif_reply: "GIF 表情回复" };
type Id = keyof typeof labels;
const ids = Object.keys(labels) as Id[];
const modes = { dry_run: "试运行", shadow: "影子模式", live: "正式发送" };
const actions: Record<string, string> = {
  auto: "自动",
  review: "待确认",
  deny: "禁止",
};
const kinds: Record<string, string> = {
  doc_link: "文档链接",
  forward_message: "转发原文件",
  emotion: "收藏表情",
};
const decisions: Record<string, string> = {
  auto_send: "自动交付",
  review: "待确认",
  deny: "已拦截",
  fallback: "询问关键词",
  skip: "跳过",
  gif_only: "仅表情",
  text_then_gif: "文字后追加表情",
  delivery: "投递结果",
};
export const pluginReasons: Record<string, string> = {
  NO_REQUEST: "未索取材料",
  NO_MATCH: "无可靠匹配",
  SCOPE_DENIED: "范围或身份未通过核验",
  AUTHORIZED_MATCH: "授权明确",
  AMBIGUOUS: "多份材料接近，请对方选择",
  CHOICE_OFFERED: "请对方从列表中选择",
  CHOICE_SELECTED: "对方已选择",
  MATERIAL_DENIED: "所选材料未通过授权复检",
  CONFIRM_REQUIRED: "需本人确认",
  SENSITIVE: "敏感内容",
  BULK: "批量请求",
  OTHER_RECIPIENT: "要求转给他人",
  NO_REPLY: "无需回复",
  NO_SCENE: "无匹配场景",
  MATERIAL_REQUEST: "索材场景",
  BUSINESS_TODO: "业务请求",
  SERIOUS_CONTEXT: "严肃场景",
  RELATION: "关系不适用",
  SAMPLED_OUT: "未抽中",
  NO_REVIEWED_EMOTION: "无可用收藏",
  SELECTED: "已选中",
  COOLDOWN: "会话冷却中",
  DAILY_CAP: "今日已达上限",
  DEDUP: "近期已使用",
  REJECTED: "已拒绝",
  CANCELLED: "已取消",
  PARTIAL: "部分送达",
  SENT: "已送达",
  FAILED: "发送失败",
  DELIVERY_UNKNOWN: "投递未知，已停止",
};
type Zone = "internal_dm" | "internal_group";
type Scope = Record<Zone, string> & { enabled: boolean };
type Config = {
  enabled: boolean;
  mode: keyof typeof modes;
  scopes: Record<string, Scope>;
  options: {
    auto_actions?: string[];
    history?: { enabled: boolean; backfill_days: number };
    probability?: number;
    allow_gif_only?: boolean;
    cooldown_hours?: number;
    daily_cap: number;
    dedup_days?: number;
  };
};
type Configs = Record<Id, Config>;
type Save = (id: Id, patch: object) => void;
export type PluginDecision = {
  plugin_id: Id;
  decision: string;
  reason: string;
  delivery_kind: string;
  candidate_count: number;
  filtered_count: number;
  eligible_count: number;
  top_score: number;
  mode: keyof typeof modes;
};
export function DecisionLine({ item: d }: { item: PluginDecision }) {
  return (
    <div className="row wrap decision-line">
      <Tag color={d.plugin_id === "gif_reply" ? "purple" : "blue"}>
        {labels[d.plugin_id]}
      </Tag>
      <span>
        {modes[d.mode]} · {decisions[d.decision]}
        {d.delivery_kind && " · " + kinds[d.delivery_kind]}
      </span>
      <small>
        {pluginReasons[d.reason] || d.reason}
        {d.plugin_id === "material_forward" &&
          d.decision !== "skip" &&
          ` · 命中 ${d.candidate_count} · 过滤 ${d.filtered_count} · 可用 ${d.eligible_count} · 最高 ${d.top_score} 分`}
      </small>
    </div>
  );
}

function useConfigs(rev = 0) {
  const [configs, refresh, error] = useData<Configs>(root, rev);
  const [busy, setBusy] = useState(false);
  async function save(id: Id, patch: object) {
    setBusy(true);
    try {
      await api(root + "/" + id, "PUT", patch);
      refresh();
      notify("回复插件设置已保存");
    } catch (e) {
      notify(e);
    } finally {
      setBusy(false);
    }
  }
  return { configs, busy, save, error };
}

function Switch({
  label,
  checked,
  change,
  disabled = false,
}: {
  label: string;
  checked: boolean;
  change: () => void;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      role="switch"
      className="toggle"
      aria-label={label}
      aria-checked={checked}
      disabled={disabled}
      onClick={change}
    />
  );
}

export function ConnectorPlugins({ connector: c }: { connector: Connector }) {
  const { configs, busy, save } = useConfigs();
  const supported =
    c.id === "simulator" || (c.id === "dingtalk" && c.config.mode === "dws");
  return (
    <div className="config-section">
      <div className="config-section-head">
        <h3>
          <Puzzle />
          回复插件
        </h3>
        <small>通道开关立即生效</small>
      </div>
      {!supported && (
        <small>
          当前通道仅支持普通文字代回，插件投递需使用钉钉 dws 或本地模拟器。
        </small>
      )}
      {ids.map((id) => {
        const cfg = configs?.[id];
        const scope = cfg?.scopes[c.id];
        return (
          <div key={id} className="rule-line">
            <div>
              {labels[id]}
              {cfg && scope && (
                <small>
                  {cfg.enabled ? modes[cfg.mode] : "总开关已关闭"} · 单聊
                  {actions[scope.internal_dm]} · 群聊
                  {actions[scope.internal_group]} · 外部禁止
                </small>
              )}
            </div>
            <Switch
              label={displayName(c.id) + labels[id]}
              checked={Boolean(scope?.enabled && supported)}
              disabled={!cfg || !supported || busy}
              change={() =>
                save(id, { scopes: { [c.id]: { enabled: !scope?.enabled } } })
              }
            />
          </div>
        );
      })}
    </div>
  );
}

export function PluginCard({
  id,
  config: c,
  save,
  busy = false,
}: {
  id: Id;
  config: Config;
  save: Save;
  busy?: boolean;
}) {
  const material = id === "material_forward";
  const o = c.options;
  const Icon = material ? FileOutput : Smile;
  const title = labels[id];
  return (
    <section className="card reply-plugin" aria-label={title}>
      <header className="row">
        <span className={"tile " + (material ? "blue" : "purple")}>
          <Icon size={21} />
        </span>
        <h2>{title}</h2>
        <Tag color={!c.enabled ? "" : c.mode === "live" ? "green" : "purple"}>
          {c.enabled ? modes[c.mode] : "已关闭"}
        </Tag>
        <Switch
          label={"启用" + title}
          checked={c.enabled}
          disabled={busy}
          change={() => save(id, { enabled: !c.enabled })}
        />
      </header>
      <fieldset className="stack" disabled={busy}>
        <div className="rule-line">
          <strong>运行模式</strong>
          <Select
            label={title + "运行模式"}
            value={c.mode}
            choices={modes}
            onChange={(mode) => save(id, { mode })}
          />
        </div>
        <div className="reply-preset">
          {material ? (
            <>
              <b>已核验内部单聊 · 单份高置信自动发送</b>
              <span>
                {o.auto_actions?.map((k) => kinds[k]).join("、") ||
                  "单份均需本人确认"}{" "}
                · 未核验一律禁止
              </span>
              <small>多份材料接近时，由对方自选，待确认范围也适用。</small>
              <small>
                本人发送历史 · {o.history?.backfill_days} 天 · 仅存元数据
              </small>
            </>
          ) : (
            <>
              <b>
                熟人内部单聊 · {Math.round((o.probability ?? 0) * 100)}%
                触发概率
              </b>
              <span>
                {o.allow_gif_only
                  ? "关闭分身标签后才可仅发表情"
                  : "仅在文字后追加表情"}
              </span>
              <small>
                冷却 {o.cooldown_hours} 小时 · 每日 {o.daily_cap} 次 · 同一表情{" "}
                {o.dedup_days} 天去重
              </small>
            </>
          )}
        </div>
        <div className="scope-grid">
          <small>连接器</small>
          <small>内部单聊</small>
          <small>内部群聊</small>
          <small>外部</small>
          {["dingtalk", "simulator", "feishu"].map((cid) => {
            const scope = c.scopes[cid];
            const name = cid === "dingtalk" ? "钉钉 dws" : displayName(cid);
            function cell(zone: Zone) {
              const dm = zone === "internal_dm";
              if (cid === "feishu" || (!dm && !material))
                return <small key={zone}>禁止</small>;
              const choices = Object.fromEntries(
                Object.entries(actions).filter(
                  ([v]) => v === "deny" || (v === "review" ? material : dm),
                ),
              );
              return (
                <Select
                  key={zone}
                  label={title + name + (dm ? "内部单聊" : "内部群聊")}
                  value={scope?.[zone] || "deny"}
                  choices={choices}
                  onChange={(value) =>
                    save(id, { scopes: { [cid]: { [zone]: value } } })
                  }
                />
              );
            }
            return (
              <div key={cid} className="scope-row">
                <label className="kb-check">
                  <input
                    type="checkbox"
                    disabled={cid === "feishu"}
                    aria-label={title + name}
                    checked={cid !== "feishu" && !!scope?.enabled}
                    onChange={(e) =>
                      save(id, {
                        scopes: { [cid]: { enabled: e.target.checked } },
                      })
                    }
                  />
                  {name}
                </label>
                {cell("internal_dm")}
                {cell("internal_group")}
                <small>禁止</small>
              </div>
            );
          })}
        </div>
      </fieldset>
    </section>
  );
}

type IndexStats = {
  total: number;
  latest_at_ms: number | null;
  account_bound: boolean;
  backfill_days: number;
  enabled: boolean;
};
export function MaterialIndex({
  stats: s,
  reload,
  save,
}: {
  stats: IndexStats;
  reload: () => void;
  save: Save;
}) {
  const [room, setRoom] = useState("");
  const [busy, setBusy] = useState(false);
  async function run(clear: boolean) {
    if (clear && !confirm("清空当前账号的材料索引？原始聊天和文件将保留。"))
      return;
    setBusy(true);
    try {
      const res = await api<{ indexed: number }>(
        root + "/material-index/" + (clear ? "clear" : "sync"),
        clear ? "DELETE" : "POST",
        clear ? undefined : { conversation_id: room.trim(), opt_in: true },
      );
      notify(clear ? "材料索引已清空" : `已同步 ${res.indexed} 条元数据`);
      setRoom("");
      reload();
    } catch (e) {
      notify(e);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="card">
      <div className="entry wrap">
        <div>
          <h2>材料索引 · {s.total} 条</h2>
          <small>
            按账号隔离，回溯 {s.backfill_days}{" "}
            天。仅保存本人已发送的材料元数据，排除分身代回、文件原件和聊天正文。
          </small>
          <small>
            {s.account_bound
              ? s.latest_at_ms
                ? "最近发送于 " +
                  new Date(s.latest_at_ms).toLocaleString("zh-CN")
                : "当前账号暂无记录"
              : "请先绑定钉钉个人账号与本人身份"}
          </small>
        </div>
        <Switch
          label="启用材料历史"
          checked={s.enabled}
          change={() =>
            save("material_forward", {
              options: { history: { enabled: !s.enabled } },
            })
          }
        />
        <button disabled={busy || !s.total} onClick={() => run(true)}>
          <Trash2 />
          清空索引
        </button>
      </div>
      <div className="entry wrap">
        <div>
          <b>单次授权同步</b>
          <small>仅查询指定的已核验会话，需开启材料插件与历史索引。</small>
        </div>
        <input
          aria-label="已核验会话标识"
          placeholder="已核验会话标识"
          value={room}
          onChange={(e) => setRoom(e.target.value)}
        />
        <button
          disabled={busy || !room.trim() || !s.account_bound || !s.enabled}
          onClick={() => run(false)}
        >
          授权并同步
        </button>
      </div>
    </section>
  );
}

type Review = PluginDecision & {
  id: string;
  connector_id: string;
  conversation: string;
  title: string;
  version: string;
  source: string;
  expires_at_ms: number;
};
function ReviewQueue({ rev }: RevProps) {
  const [items, load] = useData<Review[]>(root + "/reviews", rev);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!items?.length) return;
    const timer = setTimeout(
      load,
      Math.max(
        1000,
        Math.min(...items.map((x) => x.expires_at_ms)) - Date.now() + 50,
      ),
    );
    return () => clearTimeout(timer);
  }, [items, load]);
  async function decide(uid: string, action: "approve" | "reject") {
    setBusy(true);
    try {
      const res = await api<{ status: string }>(
        root + "/reviews/" + uid + "/" + action,
        "POST",
      );
      notify(pluginReasons[res.status] || res.status);
    } catch (e) {
      notify(e);
    } finally {
      setBusy(false);
      load();
    }
  }
  return (
    <section className="card">
      <header>
        <h2>待确认队列</h2>
        <small>5 分钟内有效 · 发送前再次核验</small>
      </header>
      {!items ? (
        <Loading />
      ) : !items.length ? (
        <Empty>暂无待确认的材料</Empty>
      ) : (
        items.map((r) => (
          <div className="entry wrap" key={r.id}>
            <div>
              <b>
                {r.title} {r.version}
              </b>
              <small>
                {displayName(r.connector_id)} · 会话 {r.conversation} ·{" "}
                {r.source} · {kinds[r.delivery_kind]} · {r.top_score} 分
              </small>
              <small>
                {pluginReasons[r.reason]} · {clock(r.expires_at_ms)} 过期
              </small>
            </div>
            <button disabled={busy} onClick={() => decide(r.id, "reject")}>
              拒绝
            </button>
            <button
              className="primary"
              disabled={busy}
              onClick={() => decide(r.id, "approve")}
            >
              确认发送
            </button>
          </div>
        ))
      )}
    </section>
  );
}

function AuditPanel({ rev }: RevProps) {
  const [items] = useData<
    (PluginDecision & {
      id: number;
      connector_id: string;
      created_at_ms: number;
    })[]
  >(root + "/audit", rev);
  return (
    <section className="card">
      <header>
        <h2>审计摘要</h2>
        <small>最近 100 条 · 仅记录决策和计数</small>
      </header>
      {!items ? (
        <Loading />
      ) : !items.length ? (
        <Empty>暂无插件记录</Empty>
      ) : (
        items.map((d) => (
          <div className="entry wrap" key={d.id}>
            <small>
              {clock(d.created_at_ms)} · {displayName(d.connector_id)}
            </small>
            <DecisionLine item={d} />
          </div>
        ))
      )}
    </section>
  );
}

type Emotion = {
  id: string;
  name: string;
  tags: string[];
  emotion: string;
  scenes: string[];
  relation_tiers: string[];
  intensity: number;
  weight: number;
  enabled: boolean;
  reviewed: boolean;
  bound: boolean;
};
const scenes = { casual_chat: "轻松闲聊", celebration: "庆祝", thanks: "感谢" };
export function EmotionCard({
  item: e,
  edit,
  remove,
}: {
  item: Emotion;
  edit: () => void;
  remove: () => void;
}) {
  return (
    <div className="config-section">
      <div className="row wrap">
        <Smile size={19} />
        <b>{e.name}</b>
        <Tag color={e.reviewed && e.enabled && e.bound ? "green" : "amber"}>
          {!e.reviewed
            ? "待审核"
            : !e.bound
              ? "待绑定"
              : e.enabled
                ? "已启用"
                : "已停用"}
        </Tag>
      </div>
      <small>
        {e.emotion} · 强度 {e.intensity} · 权重 {e.weight}
      </small>
      <div className="row wrap">
        {[
          ...e.scenes.map((s) => scenes[s as keyof typeof scenes]),
          ...e.tags,
        ].map((t, i) => (
          <Tag key={i}>{t}</Tag>
        ))}
      </div>
      <div className="row">
        <button onClick={edit}>编辑</button>
        <button onClick={remove}>删除</button>
      </div>
    </div>
  );
}

function Library({ rev }: RevProps) {
  const [items, load] = useData<Emotion[]>(root + "/emotions", rev);
  const [draft, edit] = useState<Partial<Emotion>>();
  const [busy, setBusy] = useState(false);
  async function save(item?: Partial<Emotion>, form?: FormData) {
    if (!form && !confirm("从本地表情库删除此条记录？钉钉收藏将保留。")) return;
    setBusy(true);
    try {
      const body = form
        ? {
            name: form.get("name"),
            emotion: form.get("emotion"),
            tags: String(form.get("tags"))
              .split(/[,，]/)
              .map((x) => x.trim())
              .filter(Boolean),
            weight: Number(form.get("weight")),
            intensity: Number(form.get("intensity")),
            reviewed: form.has("reviewed"),
            enabled: form.has("enabled"),
            scenes: form.getAll("scenes"),
            relation_tiers: form.getAll("relation_tiers"),
            ...(form.get("media_id") || form.get("emotion_id")
              ? {
                  media_id: form.get("media_id"),
                  emotion_id: form.get("emotion_id"),
                }
              : {}),
          }
        : undefined;
      await api(
        root + "/emotions" + (item?.id ? "/" + item.id : ""),
        form ? (item?.id ? "PUT" : "POST") : "DELETE",
        body,
      );
      edit(undefined);
      load();
    } catch (e) {
      notify(e);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="card">
      <header>
        <h2>表情库管理</h2>
        <button className="primary" onClick={() => edit({})}>
          <Plus />
          添加表情
        </button>
      </header>
      {!items ? (
        <Loading />
      ) : !items.length ? (
        <Empty>暂无精选表情。只有已绑定、审核并启用的收藏才会参与选择。</Empty>
      ) : (
        <div className="emotion-grid">
          {items.map((e) => (
            <EmotionCard
              key={e.id}
              item={e}
              edit={() => edit(e)}
              remove={() => save(e)}
            />
          ))}
        </div>
      )}
      {draft && (
        <Modal
          title={draft.id ? "编辑表情" : "添加表情"}
          onClose={() => edit(undefined)}
        >
          <form
            className="form"
            onSubmit={(e) => {
              e.preventDefault();
              save(draft, new FormData(e.currentTarget));
            }}
          >
            <div className="pair">
              <label>
                名称
                <input
                  name="name"
                  required
                  maxLength={48}
                  defaultValue={draft.name}
                />
              </label>
              <label>
                情绪
                <input
                  name="emotion"
                  required
                  maxLength={48}
                  defaultValue={draft.emotion || "开心"}
                />
              </label>
            </div>
            <label>
              标签（逗号分隔）
              <input name="tags" defaultValue={draft.tags?.join("，")} />
            </label>
            <div className="pair">
              <label>
                强度（1–5）
                <input
                  name="intensity"
                  type="number"
                  min={1}
                  max={5}
                  required
                  defaultValue={draft.intensity ?? 2}
                />
              </label>
              <label>
                权重
                <input
                  name="weight"
                  type="number"
                  min={0.1}
                  max={100}
                  step={0.1}
                  required
                  defaultValue={draft.weight ?? 1}
                />
              </label>
            </div>
            <div className="row wrap">
              场景
              {Object.entries(scenes).map(([s, label]) => (
                <label key={s} className="kb-check">
                  <input
                    name="scenes"
                    type="checkbox"
                    value={s}
                    defaultChecked={(draft.scenes ?? ["casual_chat"]).includes(
                      s,
                    )}
                  />
                  {label}
                </label>
              ))}
            </div>
            <div className="row wrap">
              关系
              {Object.entries({
                familiar_peer: "熟人",
                internal_general: "一般同事",
              }).map(([s, label]) => (
                <label key={s} className="kb-check">
                  <input
                    name="relation_tiers"
                    type="checkbox"
                    value={s}
                    defaultChecked={(
                      draft.relation_tiers ?? ["familiar_peer"]
                    ).includes(s)}
                  />
                  {label}
                </label>
              ))}
            </div>
            <small>
              绑定当前账号已有收藏。两个标识留空
              {draft.bound ? "保留原绑定" : "仅保存元数据"}。
            </small>
            <div className="pair">
              <label>
                媒体标识
                <input name="media_id" autoComplete="off" />
              </label>
              <label>
                表情标识
                <input name="emotion_id" autoComplete="off" />
              </label>
            </div>
            <div className="row wrap">
              <label className="kb-check">
                <input
                  name="reviewed"
                  type="checkbox"
                  defaultChecked={draft.reviewed}
                />
                本人已审核
              </label>
              <label className="kb-check">
                <input
                  name="enabled"
                  type="checkbox"
                  defaultChecked={draft.enabled}
                />
                启用
              </label>
            </div>
            <button className="primary" disabled={busy}>
              保存表情
            </button>
          </form>
        </Modal>
      )}
    </section>
  );
}

function Preview({ close }: { close: () => void }) {
  const [rows, setRows] = useState<PluginDecision[]>([]);
  const [text, setText] = useState("把产品使用手册发我一下");
  const [zone, setZone] = useState("internal_dm");
  const [batch, setBatch] = useState(1);
  async function run() {
    try {
      const data = await api<{ decisions: PluginDecision[] }>(
        root + "/preview",
        "POST",
        { text, zone, batch_id: String(batch) },
      );
      setRows(data.decisions);
    } catch (e) {
      notify(e);
    }
  }
  return (
    <Modal title="试运行回复插件" onClose={close}>
      <div className="form">
        <small>
          材料请求会只读查询本地索引、已同步历史和可用的钉钉知识库、文档与网盘。试算使用模拟权限，不调用模型或发送消息。
        </small>
        <div className="row wrap">
          {["把产品使用手册发我一下", "产品方案发我", "哈哈太棒了"].map((t) => (
            <button key={t} onClick={() => setText(t)}>
              {t}
            </button>
          ))}
        </div>
        <label>
          模拟入站
          <input
            value={text}
            maxLength={1000}
            onChange={(e) => setText(e.target.value)}
          />
        </label>
        <div className="pair">
          <label>
            信任区
            <Select
              label="信任区"
              choices={{
                internal_dm: "内部单聊",
                internal_group: "内部群聊",
                external: "外部",
              }}
              value={zone}
              onChange={setZone}
            />
          </label>
          <label>
            抽样批次
            <input
              type="number"
              value={batch}
              min={1}
              onChange={(e) => setBatch(Number(e.target.value))}
            />
          </label>
        </div>
        <button className="primary" disabled={!text.trim()} onClick={run}>
          试算决策
        </button>
        <div aria-live="polite">
          {rows.map((d) => (
            <DecisionLine key={d.plugin_id} item={d} />
          ))}
        </div>
      </div>
    </Modal>
  );
}

const tabs = ["材料索引", "待确认队列", "审计摘要", "表情库管理"];
export default function ReplyPlugins({ rev }: RevProps) {
  const { configs, busy, save, error } = useConfigs(rev);
  const [tab, change] = useState(tabs[0]);
  const [preview, show] = useState(false);
  const [stats, load] = useData<IndexStats>(root + "/material-index", rev);
  if (!configs) return error ? <Empty>{error}</Empty> : <Loading />;
  return (
    <div className="stack reply-center">
      <Heading
        title="回复插件"
        subtitle="试运行仅用模拟器，影子模式只记录建议。正式发送仍需通过身份与权限核验。"
      >
        <button onClick={() => show(true)}>
          <FlaskConical />
          试运行
        </button>
      </Heading>
      <div className="pair">
        {ids.map((id) => (
          <PluginCard
            key={id}
            id={id}
            config={configs[id]}
            save={save}
            busy={busy}
          />
        ))}
      </div>
      <Tabs tabs={tabs} current={tab} onChange={change} />
      {tab === tabs[0] &&
        (stats ? (
          <MaterialIndex stats={stats} reload={load} save={save} />
        ) : (
          <Loading />
        ))}
      {tab === tabs[1] && <ReviewQueue rev={rev} />}
      {tab === tabs[2] && <AuditPanel rev={rev} />}
      {tab === tabs[3] && <Library rev={rev} />}
      {preview && <Preview close={() => show(false)} />}
    </div>
  );
}
