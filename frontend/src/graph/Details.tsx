import { useState, type ReactNode } from "react";
import {
  ArrowLeft,
  ArrowRight,
  Building2,
  ChevronRight,
  FileText,
  Flag,
  Folder,
  GitBranch,
  Link2,
  ListChecks,
  LoaderCircle,
  Network,
  PanelRightOpen,
  SlidersHorizontal,
  Sparkles,
  TriangleAlert,
  UsersRound,
  X,
} from "lucide-react";
import { api, Loading, query, Tag, useData } from "../ui";
import { Canvas, MapNode, Overlay, type Size } from "./Canvas";
import { roleColor, short } from "./Maps";
import {
  kinds,
  type Branch,
  type Detail,
  type Edge,
  type Entity,
  type Entry,
  type Participant,
  type Person,
  type Project,
} from "./model";

type Actions = {
  close: () => void;
  back?: () => void;
  open: (id: string) => void;
};
type Assembly = {
  tokens: number;
  max_tokens: number;
  blocks: { layer: string; id: string; text: string }[];
};

function ContextPreview({ page }: { page: Entity }) {
  const [result, setResult] = useState<Assembly>();
  const [custom, configure] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <form
      className="context-preview"
      onSubmit={async (e) => {
        e.preventDefault();
        const form = new FormData(e.currentTarget);
        const params = new URLSearchParams({
          q: String(form.get("q")),
          sender: String(form.get("sender")),
          max_tokens: String(form.get("max_tokens")),
        });
        setBusy(true);
        setResult(undefined);
        setError("");
        try {
          setResult(await api<Assembly>("context/assemble?" + params));
        } catch (error) {
          setError(String(error));
        } finally {
          setBusy(false);
        }
      }}
    >
      <div className="row">
        <button className="try-context" disabled={busy}>
          {busy ? <LoaderCircle className="spin" /> : <Sparkles />}
          试算上下文组装
        </button>
        <button
          type="button"
          className="ghost icon"
          title="试算参数"
          aria-label="试算参数"
          aria-expanded={custom}
          onClick={() => configure(!custom)}
        >
          <SlidersHorizontal />
        </button>
      </div>
      <div hidden={!custom}>
        <div className="context-options">
          <label>
            问题
            <input required name="q" defaultValue={page.name} />
          </label>
          <label>
            发送人 / 实体 ID
            <input name="sender" defaultValue={page.id} />
          </label>
          <label>
            Token 预算
            <input
              name="max_tokens"
              type="number"
              required
              min={1}
              max={32000}
              defaultValue={4000}
            />
          </label>
        </div>
      </div>
      {error && <p role="alert">{error}</p>}
      {result && (
        <div className="context-blocks" aria-live="polite">
          <h3>
            Prompt Context{" "}
            <Tag color="purple">
              估算 {result.tokens} / {result.max_tokens} Token
            </Tag>
          </h3>
          {result.blocks.map((block, i) => (
            <section key={i}>
              <Tag>{block.layer}</Tag> <code>{block.id}</code>
              <p>{block.text}</p>
            </section>
          ))}
          {!result.blocks.length && <p>当前预算内没有召回内容</p>}
        </div>
      )}
    </form>
  );
}

function DetailContent({
  page,
  open,
  children,
}: {
  page: Detail;
  open: Actions["open"];
  children?: ReactNode;
}) {
  return (
    <div className="detail-content">
      {children}
      <ContextPreview page={page} />
      <div>
        <h3>
          <Link2 />
          关联关系 <span>{page.relations.length}</span>
        </h3>
        <div className="graph-relations">
          {page.relations.map((r, i) => (
            <button key={i} onClick={() => open(r.id)} title={"打开" + r.name}>
              <span>
                <b>
                  {page.id === r.subject_id ? page.name : r.name}
                  <ArrowRight />
                  <Tag color="purple">{r.predicate}</Tag>
                  <ArrowRight />
                  {page.id === r.subject_id ? r.name : page.name}
                </b>
                <small>{r.evidence}</small>
              </span>
              <ChevronRight />
            </button>
          ))}
          {!page.relations.length && <p>暂未记录关联关系</p>}
        </div>
      </div>
      <div>
        <h3>
          <FileText />
          Markdown 原文
        </h3>
        <code>{page.rel_path}</code>
        <pre>{page.body || "暂无正文"}</pre>
      </div>
    </div>
  );
}

function DetailHeader({
  title,
  back,
  close,
  children,
}: Pick<Actions, "close" | "back"> & { title: string; children?: ReactNode }) {
  return (
    <header>
      <h2>
        {back && (
          <button
            className="icon ghost"
            onClick={back}
            title="返回"
            aria-label="返回"
          >
            <ArrowLeft />
          </button>
        )}
        {title}
      </h2>
      <div className="row">
        {children}
        <button className="ghost icon" aria-label="关闭" onClick={close}>
          <X />
        </button>
      </div>
    </header>
  );
}

function Avatar({ person }: { person: Participant }) {
  return (
    <span className="graph-avatar" style={{ background: roleColor(person) }}>
      {person.initial}
    </span>
  );
}

function PersonContent({
  person,
  open,
}: {
  person: Person;
  open: Actions["open"];
}) {
  return (
    <DetailContent page={person} open={open}>
      <div className="person-summary">
        <div className="row">
          <Avatar person={person} />
          <div>
            <h2>
              {person.name}
              <span className="tag">
                <i style={{ background: roleColor(person) }} />
                {person.role_label}
              </span>
            </h2>
            <p>
              {[person.title, ...person.aliases]
                .filter((s) => s && s !== person.role_label)
                .join(" · ")}
            </p>
          </div>
        </div>
        <p>{person.summary || "暂无人物摘要"}</p>
      </div>
    </DetailContent>
  );
}

// Topics, tasks, knowledge and sources can be reached from any relationship or search result.
function OtherContent({ id, open }: { id: string; open: Actions["open"] }) {
  const [hits] = useData<{ items: Entity[] }>(
    "context/search?sender=" + query(id) + "&limit=100",
  );
  const [adjacent] = useData<{ items: (Entity & Edge)[] }>(
    "context/neighbors?id=" + query(id),
  );
  if (!hits || !adjacent) return <Loading />;
  const page = hits.items.find((hit) => hit.id === id);
  if (!page) return <p className="empty">此实体已不在索引中</p>;
  return (
    <DetailContent
      page={{ ...page, relations: adjacent.items, summary: "" }}
      open={open}
    >
      <div>
        <h2>
          {page.name}
          <Tag>{kinds[page.type] || page.type}</Tag>
        </h2>
        <p>{page.aliases.join(" · ")}</p>
      </div>
    </DetailContent>
  );
}

export function EntityDialog({
  id,
  person,
  open,
  back,
  close,
}: Actions & { id: string; person?: Person }) {
  const label = person ? "人物详情" : "实体详情";
  return (
    <Overlay label={label} close={close} className="entity-dialog">
      <div className="detail-shell">
        <DetailHeader title={label} back={back} close={close} />
        {person ? (
          <PersonContent person={person} open={open} />
        ) : (
          <OtherContent id={id} open={open} />
        )}
      </div>
    </Overlay>
  );
}

const branches = {
  milestones: { label: "里程碑", color: "var(--status-blue-fg)", icon: Flag },
  decisions: {
    label: "决策",
    color: "var(--status-purple-fg)",
    icon: GitBranch,
  },
  risks: { label: "风险", color: "var(--status-red-fg)", icon: TriangleAlert },
  tasks: { label: "事项", color: "var(--status-orange-fg)", icon: ListChecks },
  participants: {
    label: "参与人",
    color: "var(--status-green-fg)",
    icon: UsersRound,
  },
};
const keys = Object.keys(branches) as Branch[];
type Selection = Branch | "overview";
type PanoramaProps = { page: Project; select: (key: Selection) => void };

function BranchCard({ page, branch }: { page: Project; branch: Branch }) {
  const { label, color, icon: Icon } = branches[branch];
  const rows = page[branch];
  return (
    <>
      <rect
        className="map-rect"
        x={-102}
        y={-54}
        width={204}
        height={108}
        rx={15}
        stroke="#dfe5f0"
        fill="white"
        strokeWidth={1}
      />
      <rect
        x={-87}
        y={-40}
        width={28}
        height={28}
        rx={8}
        fill={color}
        fillOpacity={0.12}
      />
      <Icon stroke={color} size={17} x={-81.5} y={-34.5} />
      <text
        x={-49}
        y={-21}
        fontSize={15}
        fontWeight={600}
        textAnchor="start"
        fill="#2d3750"
      >
        {label}
      </text>
      <text x={82} y={-21} fontSize={14} fill={color}>
        {rows.length}
      </text>
      {branch === "participants" && rows.length ? (
        page.participants.slice(0, 6).map((p, i) => (
          <g key={p.id} transform={`translate(${-70 + i * 27},16)`}>
            <circle r={17} strokeWidth={2} stroke="white" fill={roleColor(p)} />
            <text fill="white" y={5} fontSize={14}>
              {p.initial}
            </text>
          </g>
        ))
      ) : (
        <>
          <text
            x={-85}
            y={12}
            fontSize={13.5}
            fill="#364259"
            textAnchor="start"
          >
            {short(rows[0]?.title || "暂无记录", 12)}
          </text>
          <text
            x={-85}
            y={34}
            fontSize={12}
            fill="var(--gray)"
            textAnchor="start"
          >
            {branch !== "participants" &&
              short(page[branch][0]?.summary || "", 14)}
          </text>
        </>
      )}
    </>
  );
}

function Panorama({ page, select, size }: PanoramaProps & { size: Size }) {
  // On a phone, give the center card its own row instead of shrinking all three columns.
  const vertical = size.height > size.width && size.width < 650;
  const scale = vertical
    ? Math.min(size.width / 464, size.height / 620, 1.15)
    : Math.min(size.width / 708, size.height / 500, 1.4);
  const x = Math.min(300, size.width / (2 * scale) - 114),
    y = Math.min(vertical ? 320 : 240, size.height / (2 * scale) - 68);
  const centerY = vertical ? -y / 3 : -23;
  const points = vertical
    ? [
        { x: -x, y: -y },
        { x, y: -y },
        { x, y: y / 3 },
        { x: -x, y: y / 3 },
        { x: 0, y },
      ]
    : [
        { x: -x * 0.8, y: -y },
        { x: x * 0.8, y: -y },
        { x, y: y * 0.35 },
        { x: -x, y: y * 0.35 },
        { x: 0, y },
      ];
  const Icon = page.kind === "project" ? Folder : Building2;
  return (
    <g transform={`scale(${scale})`}>
      {points.map((pos, i) => (
        <path
          key={i}
          d={`M0,${centerY} C${pos.x * 0.5},${centerY} ${pos.x * 0.6},${pos.y} ${pos.x},${pos.y}`}
          fill="none"
          strokeWidth={2}
          stroke={branches[keys[i]].color}
          opacity={0.5}
        />
      ))}
      {keys.map((branch, i) => (
        <MapNode
          key={branch}
          at={points[i]}
          name={branches[branch].label}
          action={() => select(branch)}
        >
          <BranchCard branch={branch} page={page} />
        </MapNode>
      ))}
      <MapNode
        at={{ x: 0, y: centerY }}
        name={page.name}
        action={() => select("overview")}
      >
        <rect
          x={-100}
          y={-60}
          width={200}
          height={120}
          rx={21}
          fill="#eae9ff"
        />
        <rect
          className="map-rect"
          x={-94}
          y={-54}
          width={188}
          height={108}
          rx={17}
          fill="#5f5bed"
        />
        <Icon size={21} x={-10.5} y={-38} stroke="white" />
        <text y={9} fill="white" fontSize={17} fontWeight={600}>
          {short(page.name, 9)}
        </text>
        <text y={33} fill="#f2f4ff" fontSize={12}>
          {short(page.status, 6)} · {page.participants.length} 人参与
        </text>
      </MapNode>
    </g>
  );
}

function BranchDetails({
  page,
  section,
  open,
}: {
  page: Project;
  section: Selection;
  open: Actions["open"];
}) {
  if (section === "overview")
    return (
      <div className="project-intro">
        <h2>
          {page.name}
          <Tag color="purple">{page.status}</Tag>
        </h2>
        <p>{page.summary || "暂无摘要"}</p>
      </div>
    );
  return (
    <div className="branch-details">
      <p>
        {page.name} · {page.status}
      </p>
      {section === "participants"
        ? page.participants.map((person) => (
            <button key={person.id} onClick={() => open(person.id)}>
              <Avatar person={person} />
              <span>
                {person.name}
                <small>{person.title}</small>
              </span>
              <ChevronRight />
            </button>
          ))
        : page[section].map((item: Entry) => (
            <section key={item.id}>
              <strong>{item.title}</strong>
              <p>{item.summary}</p>
              <small>{item.updated_at}</small>
            </section>
          ))}
      {!page[section].length && (
        <small>暂无{branches[section].label}记录</small>
      )}
    </div>
  );
}

export function ProjectDialog({
  page,
  pages,
  switchPage,
  back,
  close,
  open,
}: Actions & {
  page: Project;
  pages: Project[];
  switchPage: (id: string) => void;
}) {
  const [section, select] = useState<Selection>();
  const label = page.kind === "project" ? "项目全景" : "组织全景";
  return (
    <Overlay
      label={label}
      className="project-dialog"
      close={() => (section ? select(undefined) : close())}
    >
      <div className="detail-shell">
        <DetailHeader title={label} close={close} back={back}>
          <button
            className="source-toggle"
            aria-expanded={!!section}
            onClick={() => select("overview")}
          >
            <PanelRightOpen />
            查看原文与上下文
          </button>
        </DetailHeader>
        <div className="panorama">
          <div className="project-rail">
            {(["project", "customer"] as const).map((kind) => {
              const group = pages.filter((p) => p.kind === kind);
              const Icon = kind === "project" ? Folder : Building2;
              return (
                group.length > 0 && (
                  <div key={kind}>
                    <h3>
                      {kinds[kind]} <span>{group.length}</span>
                    </h3>
                    {group.map((p) => (
                      <button
                        key={p.id}
                        aria-pressed={p.id === page.id}
                        onClick={() => {
                          if (p.id !== page.id) {
                            select(undefined);
                            switchPage(p.id);
                          }
                        }}
                      >
                        <Icon />
                        <span>
                          {p.name}
                          <small>
                            {p.status} · {p.participants.length} 人参与
                          </small>
                        </span>
                      </button>
                    ))}
                  </div>
                )
              );
            })}
          </div>
          <div className="project-scene">
            <div className="map-tools">
              <strong>
                <Network size={16} />
                {page.name}
              </strong>
              <small>拖拽平移 · 滚轮缩放</small>
            </div>
            <Canvas
              label={page.name + "关联画布"}
              legend={Object.values(branches)}
              key={page.id}
            >
              {(size) => <Panorama page={page} size={size} select={select} />}
            </Canvas>
          </div>
          {section && (
            <div className="project-drawer" key={page.id + section}>
              <header>
                <h2>
                  {section === "overview"
                    ? "原文与上下文"
                    : branches[section].label}
                </h2>
                <button
                  className="ghost icon"
                  aria-label="收起详情"
                  onClick={() => select(undefined)}
                >
                  <X />
                </button>
              </header>
              <DetailContent page={page} open={open}>
                <BranchDetails page={page} section={section} open={open} />
              </DetailContent>
            </div>
          )}
        </div>
      </div>
    </Overlay>
  );
}
