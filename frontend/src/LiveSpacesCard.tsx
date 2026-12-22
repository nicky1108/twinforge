import { useState, type FormEvent } from "react";
import {
  BookOpen,
  ExternalLink,
  Pencil,
  Plus,
  Search,
  Trash2,
} from "lucide-react";
import {
  api,
  commaList,
  disclosureScopes,
  Empty,
  LiveKnowledgeSpace,
  LiveSpaceList,
  LiveSpaceSearchResponse,
  Modal,
  notify,
  Select,
  Tag,
  trustZones,
} from "./ui";

const path = "knowledge/live-spaces";
const quotas = [
  ["max_docs", "每次检索篇数", 1, 20, 5],
  ["max_read", "读取正文篇数", 0, 5, 2],
  ["search_timeout_sec", "检索超时（秒）", 1, 30, 8],
  ["read_timeout_sec", "读取超时（秒）", 1, 30, 8],
] as const;

function SpaceEditor({
  space,
  busy,
  close,
  save,
}: {
  space: LiveKnowledgeSpace | null;
  busy: boolean;
  close: () => void;
  save: (body: unknown) => void;
}) {
  const [scope, setScope] = useState<string>(
    space?.disclosure_scope ?? "external_safe",
  );
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    save({
      name: form.get("name"),
      workspace_url: form.get("workspace_url"),
      disclosure_scope: scope,
      topic_keywords: commaList(form.get("topic_keywords")),
      dws_profile: String(form.get("dws_profile")).trim() || null,
      enabled: form.has("enabled"),
      ...Object.fromEntries(
        quotas.map(([key]) => [key, Number(form.get(key))]),
      ),
    });
  }
  return (
    <Modal title={space ? "编辑空间" : "新增空间"} onClose={close}>
      <form className="form kb-editor" onSubmit={submit}>
        <div className="pair">
          <label>
            空间名称
            <input
              name="name"
              required
              maxLength={120}
              defaultValue={space?.name}
            />
          </label>
          <label>
            披露级别
            <Select
              label="空间披露级别"
              choices={disclosureScopes}
              value={scope}
              onChange={setScope}
            />
          </label>
        </div>
        {scope === "external_safe" && (
          <p className="host-note">
            允许在回复外部联系人时引用此空间。请确认资料可以对外分享。
          </p>
        )}
        <label>
          知识库 HTTPS 地址或空间 ID
          <input
            name="workspace_url"
            required
            maxLength={512}
            defaultValue={space?.workspace_url}
            autoComplete="off"
          />
        </label>
        <label>
          话题关键词
          <input
            name="topic_keywords"
            defaultValue={space?.topic_keywords.join(", ")}
            placeholder="多个关键词用逗号分隔"
          />
        </label>
        <label>
          DWS Profile（可选）
          <input
            name="dws_profile"
            defaultValue={space?.dws_profile ?? ""}
            placeholder="留空继承工作区默认账号"
            autoComplete="off"
          />
        </label>
        <div className="pair kb-quotas">
          {quotas.map(([key, title, min, max, value]) => (
            <label key={key}>
              {title}
              <input
                type="number"
                name={key}
                required
                min={min}
                max={max}
                step={key.endsWith("_sec") ? "any" : 1}
                defaultValue={space?.[key] ?? value}
              />
            </label>
          ))}
        </div>
        <div className="row wrap kb-between modal-sticky-actions">
          <label className="kb-check">
            <input
              type="checkbox"
              name="enabled"
              defaultChecked={space?.enabled ?? true}
            />
            启用空间
          </label>
          <button className="primary" disabled={busy}>
            保存空间
          </button>
        </div>
      </form>
    </Modal>
  );
}

const reasons: Record<string, string> = {
  SENSITIVE_HR_TOPIC:
    "涉及敏感人事话题，已拦截检索。请直接联系本人或 HR 确认。",
  CHITCHAT: "识别为寒暄或简短应答，未触发检索。",
  NON_BUSINESS: "未匹配业务话题或空间关键词，未触发检索。",
  NO_ENABLED_SPACES: "当前会话范围内没有可用的空间。",
  EMPTY_QUERY: "未提取到有效的检索词。",
};

export function LiveSearchResults({
  result,
}: {
  result: LiveSpaceSearchResponse;
}) {
  if (result.blocked_reason)
    return (
      <div role="alert" className="host-note">
        {reasons[result.blocked_reason] || "本次未触发检索。"}
      </div>
    );
  return (
    <div className="stack kb-results" aria-live="polite">
      <div className="row wrap">
        <Tag color="purple">改写词</Tag>
        <b>{result.rewritten_query}</b>
        <small>
          {result.items.length} 条命中 · {result.latency_ms} ms
        </small>
      </div>
      {result.space_errors.map((error) => (
        <div key={error.space_id} className="host-note">
          {error.space_id} · {error.message}
        </div>
      ))}
      {result.items.map((item) => (
        <div key={item.url} className="result">
          <a href={item.url} target="_blank" rel="noopener noreferrer">
            {item.title} <ExternalLink size={14} />
          </a>
          <small>
            {item.space_name} {item.extension && "· " + item.extension}
          </small>
          {item.excerpt && <p>{item.excerpt}</p>}
        </div>
      ))}
      {!result.items.length && !result.space_errors.length && (
        <p>没有找到可引用的文档。</p>
      )}
    </div>
  );
}

function LiveSearch({ spaces }: { spaces: LiveKnowledgeSpace[] }) {
  const [result, setResult] = useState<LiveSpaceSearchResponse>();
  const [busy, setBusy] = useState(false);
  const [zone, setZone] = useState("owner_self");
  const [target, setTarget] = useState("");
  const choices = Object.fromEntries(
    spaces.map((space) => [space.id, space.name]),
  );
  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setResult(undefined);
    try {
      setResult(
        await api<LiveSpaceSearchResponse>(path + "/search", "POST", {
          query: form.get("query"),
          space_ids: target ? [target] : undefined,
          zone,
          bypass_trigger: !form.has("trigger"),
          read_body: form.has("read"),
        }),
      );
    } catch (error) {
      notify(error);
    } finally {
      setBusy(false);
    }
  }
  return (
    <form className="form kb-search" onSubmit={search}>
      <div className="kb-search-row">
        <label>
          询时试搜
          <input
            name="query"
            maxLength={4000}
            required
            placeholder="输入一条业务问题"
          />
        </label>
        <label>
          检索空间
          <Select
            value={target}
            label="检索空间"
            choices={{ "": "全部已启用空间", ...choices }}
            onChange={setTarget}
          />
        </label>
        <label>
          会话范围
          <Select
            value={zone}
            label="试搜会话范围"
            choices={trustZones}
            onChange={setZone}
          />
        </label>
        <button disabled={busy || !spaces.length}>
          <Search />
          {busy ? "检索中…" : "试搜"}
        </button>
      </div>
      <div className="row wrap">
        <label className="kb-check">
          <input type="checkbox" name="trigger" />
          验证业务触发判定
        </label>
        <label className="kb-check">
          <input type="checkbox" name="read" defaultChecked />
          读取正文摘要
        </label>
      </div>
      {result && <LiveSearchResults result={result} />}
    </form>
  );
}

export default function LiveSpacesCard({
  data,
  refresh,
}: {
  data: LiveSpaceList;
  refresh: () => void;
}) {
  const [editing, edit] = useState<LiveKnowledgeSpace | null>();
  const [busy, setBusy] = useState(false);
  const enabled = data.items.filter((s) => s.enabled);
  async function change(
    method: string,
    space?: LiveKnowledgeSpace | null,
    body?: unknown,
  ) {
    setBusy(true);
    try {
      await api(path + (space ? "/" + space.id : ""), method, body);
      edit(undefined);
      refresh();
      notify(method === "DELETE" ? "空间已删除" : "空间配置已更新");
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
            <BookOpen />
            钉钉知识库 · 询时检索
          </h2>
          <Tag color={enabled.length ? "green" : ""}>
            已启用 {enabled.length} / {data.items.length}
          </Tag>
        </div>
        <button
          className="primary"
          disabled={busy || data.items.length >= 20}
          onClick={() => edit(null)}
        >
          <Plus />
          新增空间
        </button>
      </header>
      <div className="form kb-overview">
        <div className="row wrap kb-between">
          <p>仅在需要时检索，正文摘要不写入本地索引。敏感人事话题始终拦截。</p>
          <small>
            默认 DWS Profile · {data.default_dws_profile || "跟随 dws 当前账号"}
          </small>
        </div>
        {!data.dws_installed && (
          <p className="host-note">
            未检测到 dws，请前往 <a href="#connectors">IM 连接器</a>{" "}
            安装并登录。
          </p>
        )}
        {!data.items.length ? (
          <Empty>尚未添加知识库空间</Empty>
        ) : (
          data.items.map((s) => (
            <div className="kb-space" key={s.id}>
              <div>
                <div className="row wrap">
                  <b>{s.name}</b>
                  <Tag color={s.enabled ? "green" : ""}>
                    {s.enabled ? "已启用" : "已停用"}
                  </Tag>
                  <Tag>{disclosureScopes[s.disclosure_scope]}</Tag>
                </div>
                <small>{s.workspace_url}</small>
                {!!s.topic_keywords.length && (
                  <div className="row wrap kb-words">
                    {s.topic_keywords.map((k) => (
                      <Tag color="purple" key={k}>
                        {k}
                      </Tag>
                    ))}
                  </div>
                )}
              </div>
              <div>
                搜 {s.max_docs} / 读 {s.max_read} · {s.search_timeout_sec}s
                {s.read_timeout_sec !== s.search_timeout_sec &&
                  " / " + s.read_timeout_sec + "s"}
                <small>
                  {s.dws_profile
                    ? "覆盖 Profile · " + s.dws_profile
                    : "继承默认 Profile"}
                </small>
              </div>
              <div className="row">
                <button
                  disabled={busy}
                  onClick={() => change("PATCH", s, { enabled: !s.enabled })}
                >
                  {s.enabled ? "停用" : "启用"}
                </button>
                <button
                  disabled={busy}
                  className="link"
                  onClick={() => edit(s)}
                >
                  <Pencil />
                  编辑
                </button>
                <button
                  disabled={busy}
                  className="icon ghost"
                  aria-label={"删除空间 " + s.name}
                  onClick={() => {
                    if (
                      confirm(
                        "确认删除空间「" +
                          s.name +
                          "」的配置？云端文档将保留。",
                      )
                    )
                      change("DELETE", s);
                  }}
                >
                  <Trash2 />
                </button>
              </div>
            </div>
          ))
        )}
      </div>
      <LiveSearch
        spaces={enabled}
        key={JSON.stringify([data.default_dws_profile, data.items])}
      />
      {editing !== undefined && (
        <SpaceEditor
          space={editing}
          busy={busy}
          close={() => {
            if (!busy) edit(undefined);
          }}
          save={(body) => change(editing ? "PUT" : "POST", editing, body)}
        />
      )}
    </section>
  );
}
