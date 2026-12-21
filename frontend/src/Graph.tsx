import { useState } from "react";
import {
  ArrowRight,
  Network,
  RefreshCw,
  Search,
  TextSearch,
} from "lucide-react";
import {
  api,
  Empty,
  Heading,
  Health,
  Loading,
  notify,
  query,
  RevProps,
  Tag,
  useData,
} from "./ui";
type Entity = {
  id: string;
  name: string;
  type: string;
  aliases: string[];
  rel_path: string;
  body: string;
};
type Edge = {
  subject_id: string;
  object_id: string;
  predicate: string;
  evidence: string;
};
type Context = {
  tokens: number;
  blocks: { layer: string; text: string; id: string }[];
};
const kinds: Record<string, string> = {
  person: "人物",
  org: "组织",
  project: "项目",
  knowledge: "知识",
  topic: "主题",
  source: "来源",
};
function Diagram({
  center,
  others,
  select,
}: {
  center: Entity;
  others: Entity[];
  select: (s: string) => void;
}) {
  const nodes = others.slice(0, 10).map((n, i, a) => {
    const angle =
      (Math.PI * 2 * i) / a.length + (a.length % 2 ? Math.PI / 2 : 0);
    return { ...n, x: 50 + 34 * Math.cos(angle), y: 50 + 36 * Math.sin(angle) };
  });
  return (
    <div className="diagram">
      <svg width="100%" height="100%">
        {nodes.map((n) => (
          <line
            key={n.id}
            x1="50%"
            y1="50%"
            x2={n.x + "%"}
            y2={n.y + "%"}
            stroke="#aab2ec"
            strokeWidth={1.4}
            strokeDasharray="5 3"
          />
        ))}
      </svg>
      <button className="center primary" title={center.name}>
        {center.name}
      </button>
      {nodes.map((n) => (
        <button
          key={n.id}
          title={n.name}
          onClick={() => select(n.id)}
          style={{ left: n.x + "%", top: n.y + "%" }}
        >
          {n.name}
        </button>
      ))}
    </div>
  );
}
export default function Graph({ rev }: RevProps) {
  const [graph, reload] = useData<{
    entities: Entity[];
    relationships: Edge[];
  }>("context/graph", rev);
  const [health, refresh] = useData<Health>("health", rev);
  const [q, search] = useState("");
  const [results, reset] = useData<{ items: Entity[] }>(
    "context/search?limit=100&q=" + query(q),
    rev,
  );
  const [selected, select] = useState("");
  const [context, show] = useState<Context>();
  const [busy, setBusy] = useState(false);
  if (!graph || !health) return <Loading />;
  const entities = graph.entities;
  const current =
    entities.find((e) => e.id === selected) ||
    entities.find((e) => e.id === "people/owner") ||
    entities[0];
  const links = graph.relationships.filter(
    (e) => e.subject_id === current?.id || e.object_id === current?.id,
  );
  const adjacent = entities.filter(
    (e) =>
      e.id !== current.id &&
      links.some((l) => l.object_id === e.id || l.subject_id === e.id),
  );
  const name = (id: string) => entities.find((e) => e.id === id)?.name;
  async function rebuild() {
    setBusy(true);
    try {
      const res = await api<Health["graph"]>("context/rebuild", "POST");
      reload();
      refresh();
      reset();
      show(undefined);
      notify(
        "已重建 " + res.entities + " 个实体、" + res.relationships + " 条关系",
      );
    } catch (e) {
      notify(e);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <Heading title="个人图谱" subtitle={health.vault_path}>
        <button disabled={busy} onClick={rebuild}>
          <RefreshCw className={busy ? "spin" : ""} />
          重建索引
        </button>
      </Heading>
      {health.graph.warnings.length > 0 && (
        <p>以下文件含无法索引的条目　{health.graph.warnings.join("、")}</p>
      )}
      <div className="graphgrid">
        <section className="card">
          <header>
            <h2>实体浏览</h2>
            <Tag>{entities.length}</Tag>
          </header>
          <div className="search">
            <Search size={16} />
            <input
              placeholder="检索名称、别名或正文"
              value={q}
              onChange={(e) => search(e.target.value)}
            />
          </div>
          <div className="entitylist">
            {(q ? results?.items : entities)?.map((e) => (
              <button
                className={e.id === current?.id ? "selected" : ""}
                key={e.id}
                onClick={() => select(e.id)}
              >
                {e.name}
                <Tag>{kinds[e.type] || e.type}</Tag>
              </button>
            ))}
            {q && !results?.items.length && <Empty>没有匹配实体</Empty>}
          </div>
        </section>
        <section className="card">
          <header>
            <h2>
              <Network />
              {current?.name || "关系浏览"}
            </h2>
            <Tag color="purple">{links.length} 条相邻关系</Tag>
          </header>
          {current ? (
            <>
              <Diagram center={current} others={adjacent} select={select} />
              <div className="form">
                <small>
                  {current.rel_path}　{current.aliases.join(" · ")}
                </small>
                <div className="bodytext">{current.body}</div>
                {links.map((l, i) => (
                  <button
                    className="edge"
                    title={l.evidence}
                    key={i}
                    onClick={() =>
                      select(
                        l.subject_id === current.id
                          ? l.object_id
                          : l.subject_id,
                      )
                    }
                  >
                    {name(l.subject_id)}
                    <Tag color="purple">{l.predicate}</Tag>
                    <ArrowRight size={12} />
                    {name(l.object_id)}
                  </button>
                ))}
              </div>
            </>
          ) : (
            <Empty>当前图谱没有实体</Empty>
          )}
        </section>
      </div>
      <section className="card">
        <header>
          <h2>
            <TextSearch />
            上下文装配测试
          </h2>
          {context && <Tag>估算 {context.tokens} tokens</Tag>}
        </header>
        <form
          className="routing"
          onSubmit={async (e) => {
            e.preventDefault();
            const params = new URLSearchParams(
              new FormData(e.currentTarget) as unknown as Record<
                string,
                string
              >,
            );
            try {
              show(await api<Context>("context/assemble?" + params));
            } catch (e) {
              notify(e);
            }
          }}
        >
          <label>
            问题
            <input required name="q" defaultValue="星桥计划" />
          </label>
          <label>
            发送人
            <input name="sender" placeholder="名称或别名" />
          </label>
          <label>
            Token 预算
            <input
              required
              name="max_tokens"
              type="number"
              min="1"
              max="32000"
              defaultValue="1200"
            />
          </label>
          <button className="primary">检索并裁剪</button>
        </form>
        {context && (
          <div className="form">
            {context.blocks.map((b, i) => (
              <div className="result" key={i}>
                <Tag color="purple">{b.layer}</Tag> <code>{b.id}</code>
                <p>{b.text}</p>
              </div>
            ))}
          </div>
        )}
      </section>
    </>
  );
}
