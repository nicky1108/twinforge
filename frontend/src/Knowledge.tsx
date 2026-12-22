import { useEffect, useState } from "react";
import {
  Cloud,
  FolderOpen,
  Plus,
  RefreshCw,
  Search,
  Trash2,
} from "lucide-react";
import EnterpriseContextCard, {
  EnterpriseContextSummary,
} from "./EnterpriseContextCard";
import LiveSpacesCard from "./LiveSpacesCard";
import {
  api,
  disclosureScopes as scopes,
  Empty,
  EnterpriseContextConfig,
  EnterpriseContextStatus,
  Heading,
  LiveSpaceList,
  Loading,
  Modal,
  notify,
  query,
  RevProps,
  Select,
  Tag,
  trustZones as zones,
  useData,
} from "./ui";
const providers: Record<string, string> = {
  dingtalk_doc: "钉钉文档",
  feishu_doc: "飞书文档",
  web_page: "网页",
  note: "笔记",
};
type Source = {
  id: string;
  name: string;
  path: string;
  disclosure_scope: string;
  files: number;
  chunks: number;
  last_sync: number;
};
type Hit = {
  doc_uri: string;
  section_path: string;
  position: number;
  snippet: string;
  snippet_offset: number;
  source_name: string;
};
type Summary = { changed: number; skipped: number; deleted: number };
const sections = {
  local: "本地源",
  live: "实时知识库",
  ec: "企业上下文",
  recall: "召回测试",
};
type Section = keyof typeof sections;
export function KnowledgeTabs({
  section,
  local,
  spaces,
  status,
}: {
  section: Section;
  local: number;
  spaces?: LiveSpaceList;
  status?: EnterpriseContextStatus;
}) {
  const state = status?.oauth?.state;
  const expired = state === "expired" || status?.status === "needs_reauth";
  const warning = expired || state === "unauthorized";
  const ready = status?.status === "ready" && !warning;
  const label = expired
    ? "需重新授权"
    : state === "unauthorized"
      ? "未授权"
      : state === "authorizing"
        ? "授权中"
        : ready
          ? "已就绪"
          : status?.enabled
            ? "未配置"
            : "已停用";
  return (
    <>
      <div
        className="knowledge-tabs card"
        role="tablist"
        aria-label="知识源分区"
      >
        {Object.entries(sections).map(([key, title]) => (
          <a
            key={key}
            role="tab"
            aria-selected={key === section}
            href={"#knowledge?section=" + key}
          >
            {title}
            {key === "local" && <Tag>{local}</Tag>}
            {key === "live" && spaces && (
              <Tag>
                {spaces.items.filter((s) => s.enabled).length}/
                {spaces.items.length}
              </Tag>
            )}
            {key === "ec" && status && (
              <Tag color={warning ? "amber" : ready ? "green" : ""}>
                {label}
              </Tag>
            )}
          </a>
        ))}
      </div>
      {section !== "ec" && warning && (
        <a className="ec-attention" href="#knowledge?section=ec">
          {expired
            ? "企业上下文授权已过期，点击处理"
            : "企业上下文尚未授权，点击处理"}
        </a>
      )}
    </>
  );
}
export default function Knowledge({ rev, params }: RevProps) {
  const route = params?.get("section") || "local";
  const section: Section = Object.hasOwn(sections, route)
    ? (route as Section)
    : "local";
  const [dirty, onDirty] = useState(false);
  useEffect(() => onDirty(false), [section]);
  const [data, load] = useData<{
    items: Source[];
    adapters: { type: string; status: string; available: boolean }[];
  }>("knowledge/sources", rev);
  const [spaces, loadSpaces] = useData<LiveSpaceList>(
    "knowledge/live-spaces",
    rev,
  );
  const [ec, loadEC] = useData<EnterpriseContextConfig>(
    "knowledge/enterprise-context",
    rev,
  );
  const [status, loadStatus] = useData<EnterpriseContextStatus>(
    "knowledge/enterprise-context/status",
    rev,
  );
  const [form, toggle] = useState(false);
  const [scope, change] = useState("owner_only");
  const [zone, select] = useState("owner_self");
  const [hits, show] = useState<Hit[]>();
  const [busy, set] = useState(false);
  async function sync(path: string, body?: unknown) {
    set(true);
    try {
      const result = await api<Summary>(path, "POST", body);
      notify(
        "更新 " +
          result.changed +
          " · 跳过 " +
          result.skipped +
          " · 删除 " +
          result.deleted,
      );
      load();
      toggle(false);
      show(undefined);
    } catch (e) {
      notify(e);
    } finally {
      set(false);
    }
  }
  async function update(s: Source, value?: string) {
    if (
      !value &&
      !confirm("只移除本地索引，保留源文件。确认卸载 " + s.name + "？")
    )
      return;
    try {
      await api(
        "knowledge/sources/" + s.id + (value ? "?scope=" + value : ""),
        value ? "PATCH" : "DELETE",
      );
      show(undefined);
      load();
    } catch (e) {
      notify(e);
    }
  }
  if (!data) return <Loading />;
  return (
    <>
      <Heading
        title="知识源"
        subtitle="管理本地索引、钉钉知识库和企业上下文，按会话范围检索资料。"
      >
        {section === "local" && (
          <button
            className="primary"
            onClick={() => {
              change("owner_only");
              toggle(true);
            }}
          >
            <Plus />
            挂载本地源
          </button>
        )}
      </Heading>
      <KnowledgeTabs
        section={section}
        local={data.items.length}
        spaces={spaces}
        status={status}
      />
      {section === "live" && !spaces && <Loading />}
      {section === "live" && spaces && (
        <LiveSpacesCard
          data={spaces}
          refresh={() => {
            loadSpaces();
            load();
          }}
        />
      )}
      {section === "ec" && (!ec || !status) && <Loading />}
      {section === "ec" && ec && status && (
        <>
          <EnterpriseContextSummary
            status={status}
            refresh={loadStatus}
            dirty={dirty}
          />
          <details className="ec-inline-collapse card">
            <summary>展开代回策略快速编辑</summary>
            <EnterpriseContextCard
              policyOnly
              onDirty={onDirty}
              config={ec}
              status={status}
              refresh={loadStatus}
              onSave={loadEC}
            />
          </details>
        </>
      )}
      {section === "local" && (
        <>
          <section className="card">
            <header>
              <h2>本地知识源</h2>
              <Tag>{data.items.length}</Tag>
            </header>
            {!data.items.length ? (
              <Empty>
                <FolderOpen size={34} />
                <b>尚未挂载知识源</b>支持 Markdown、文本、代码及 JSON、YAML
                文件。
              </Empty>
            ) : (
              <div className="scroll">
                <table>
                  <thead>
                    <tr>
                      {[
                        "来源",
                        "文件 / 分块",
                        "披露级别",
                        "上次索引",
                        "操作",
                      ].map((t) => (
                        <th key={t}>{t}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {data.items.map((s) => (
                      <tr key={s.id}>
                        <td>
                          <b>{s.name}</b>
                          <small>{s.path}</small>
                        </td>
                        <td>
                          {s.files} / {s.chunks}
                        </td>
                        <td>
                          <Select
                            label="披露范围"
                            value={s.disclosure_scope}
                            choices={scopes}
                            onChange={(v) => update(s, v)}
                          />
                        </td>
                        <td>
                          {s.last_sync
                            ? new Date(s.last_sync).toLocaleString()
                            : "未同步"}
                        </td>
                        <td>
                          <div className="row">
                            <button
                              disabled={busy}
                              className="link"
                              onClick={() =>
                                sync("knowledge/sources/" + s.id + "/sync")
                              }
                            >
                              <RefreshCw />
                              增量索引
                            </button>
                            <button
                              aria-label="卸载"
                              className="ghost icon"
                              onClick={() => update(s)}
                            >
                              <Trash2 />
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
      {section === "recall" && (
        <section className="card">
          <header>
            <h2>
              <Search />
              知识召回测试
            </h2>
          </header>
          <form
            className="routing"
            onSubmit={async (e) => {
              e.preventDefault();
              const q = new FormData(e.currentTarget).get("q");
              try {
                show(
                  (
                    await api<{ items: Hit[] }>(
                      "knowledge/search?zone=" +
                        zone +
                        "&q=" +
                        query(String(q)),
                    )
                  ).items,
                );
              } catch (e) {
                notify(e);
              }
            }}
          >
            <label>
              关键词
              <input name="q" required placeholder="输入要检索的内容" />
            </label>
            <label>
              会话范围
              <Select
                label="会话范围"
                value={zone}
                choices={zones}
                onChange={(v) => {
                  show(undefined);
                  select(v);
                }}
              />
            </label>
            <button className="primary">检索知识</button>
          </form>
          {hits && (
            <div className="form">
              {hits.length ? (
                hits.map((hit, i) => (
                  <div className="result" key={i}>
                    <b>
                      {hit.source_name} · {hit.section_path || "正文"}
                    </b>
                    <p>{hit.snippet}</p>
                    <small>
                      {hit.doc_uri}　分块 {hit.position + 1} · 偏移{" "}
                      {hit.snippet_offset}
                    </small>
                  </div>
                ))
              ) : (
                <Empty>该范围内没有找到相关片段</Empty>
              )}
            </div>
          )}
        </section>
      )}
      {section === "local" && (
        <section className="card">
          <header>
            <h2>
              <Cloud />
              在线适配器
            </h2>
          </header>
          <div className="providers kb-providers">
            {data.adapters.map((a) => (
              <div key={a.type}>
                {providers[a.type]}
                <Tag color={a.available ? "green" : ""}>{a.status}</Tag>
              </div>
            ))}
          </div>
        </section>
      )}
      {form && (
        <Modal title="挂载本地源" onClose={() => toggle(false)}>
          <form
            className="form"
            onSubmit={(e) => {
              e.preventDefault();
              sync("knowledge/sources", {
                ...Object.fromEntries(new FormData(e.currentTarget)),
                disclosure_scope: scope,
              });
            }}
          >
            <label>
              显示名称
              <input name="name" placeholder="默认使用文件名或目录名" />
            </label>
            <label>
              守护进程所在机器的路径
              <input name="path" required placeholder="/path/to/notes" />
            </label>
            <label>
              披露级别
              <Select
                label="披露级别"
                value={scope}
                choices={scopes}
                onChange={change}
              />
            </label>
            <p>
              请仅选择可索引的资料目录。文件内容会保存在本工作区的 SQLite 索引。
            </p>
            <div className="modal-sticky-actions">
              <button className="primary" disabled={busy}>
                挂载并索引
              </button>
            </div>
          </form>
        </Modal>
      )}
    </>
  );
}
