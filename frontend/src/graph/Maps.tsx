import { useState } from "react";
import { Building2, Folder, Folders, Move, UsersRound } from "lucide-react";
import {
  Canvas,
  MapPanel,
  MapNode,
  Quantity,
  type Point,
  type Size,
} from "./Canvas";
import { type Person, type Project, type Workbench } from "./model";
import { Empty } from "../ui";

type SelectEntity = { open: (id: string) => void };
const roles = {
  superior: { label: "上级", color: "var(--status-orange-fg)" },
  subordinate: { label: "下级", color: "var(--status-purple-fg)" },
  customer: { label: "客户", color: "var(--status-blue-fg)" },
  peer: { label: "协同方 / 同事", color: "var(--status-green-fg)" },
};
export function roleColor(person: Pick<Person, "role_group" | "color">) {
  return person.role_group === "owner"
    ? person.color
    : roles[person.role_group].color;
}
const origin = { x: 0, y: 0 };
export const short = (s: string, n: number) =>
  s.length <= n ? s : s.slice(0, n - 1) + "…";

function Owner({
  owner,
  open,
  label = false,
}: { owner: Person; label?: boolean } & SelectEntity) {
  return (
    <MapNode
      at={origin}
      name={owner.id ? "我（Owner） · " + owner.name : "我（Owner）"}
      action={owner.id ? () => open(owner.id) : undefined}
    >
      <circle r={label ? 31 : 26} fill="#e8ecf3" />
      <circle
        r={label ? 26 : 22}
        fill={owner.color}
        stroke="white"
        strokeWidth={2.5}
      />
      <text fill="white" fontSize={label ? 19 : 17} y={6}>
        我
      </text>
      {label && (
        <text className="map-name" y={45}>
          Owner
        </text>
      )}
    </MapNode>
  );
}

function PeopleGraph({
  people,
  nodes,
  open,
  size,
}: {
  people: Workbench["people"];
  nodes: Person[];
  size: Size;
} & SelectEntity) {
  const [active, highlight] = useState("");
  // Distribute nodes across rings in proportion to the available circumference.
  // Offset the top pair to leave room for the owner's label on wide, short maps.
  const rings = Math.max(1, Math.ceil((Math.sqrt(1 + nodes.length) - 1) / 2));
  const scale = Math.min(
    size.width / (280 * rings + 70),
    size.height / (148 * rings + 68),
    1.6,
  );
  const rx = size.width / (2 * scale) - 38;
  const ry = size.height / (2 * scale) - 34;
  const positions = new Map<string, Point>();
  let first = 0;
  for (let ring = 1; ring <= rings; ring++) {
    const last = Math.round(
      (nodes.length * ring * (ring + 1)) / (rings * (rings + 1)),
    );
    const count = last - first;
    const start =
      count < 3 ? 0 : -Math.PI / 2 - (count % 4 === 0 ? Math.PI / count : 0);
    for (let i = 0; i < count; i++) {
      const angle = (2 * Math.PI * i) / count + start;
      const y = Math.sin(angle);
      positions.set(nodes[first + i].id, {
        x: ((rx * ring) / rings) * Math.cos(angle),
        y: ((ry * ring) / rings) * Math.sign(y) * Math.abs(y) ** 0.72,
      });
    }
    first = last;
  }
  return (
    <g transform={`scale(${scale}) translate(0 -7)`}>
      {people.edges.map(({ subject_id: a, object_id: b, predicate }) => {
        const from = positions.get(a),
          to = positions.get(b);
        if (!from || !to) return null;
        const lit = active === a || active === b;
        return (
          <path
            key={JSON.stringify([a, b, predicate])}
            d={`M${from.x},${from.y} Q${(from.x + to.x) * 0.62} ${(from.y + to.y) * 0.65} ${to.x},${to.y}`}
            fill="none"
            stroke={lit ? "#7f8ed1" : "#c7d0df"}
            strokeDasharray="4 4"
            strokeWidth={lit ? 1.6 : 1}
            opacity={!active || lit ? 0.85 : 0.25}
          />
        );
      })}
      {nodes.map((person) => {
        const { x, y } = positions.get(person.id)!;
        return (
          <line
            key={person.id}
            x2={x}
            y2={y}
            stroke={roleColor(person)}
            strokeWidth={active === person.id ? 2.6 : 1.45}
            opacity={!active ? 0.48 : active === person.id ? 1 : 0.17}
          />
        );
      })}
      {nodes.map((person) => (
        <MapNode
          key={person.id}
          at={positions.get(person.id)!}
          name={person.name + " · " + person.role_label + " · " + person.title}
          action={() => open(person.id)}
          onHighlight={(hover) => highlight(hover ? person.id : "")}
        >
          <circle
            r={22}
            fill={roleColor(person)}
            fillOpacity={active === person.id ? 0.3 : 0.12}
          />
          <circle
            r={18.5}
            fill={roleColor(person)}
            stroke="white"
            strokeWidth={2}
          />
          <text y={5.5} fontSize={16} fill="white">
            {person.initial}
          </text>
          <text className="map-name" y={36}>
            {short(person.name, 6)}
          </text>
        </MapNode>
      ))}
      <Owner owner={people.owner} open={open} label />
    </g>
  );
}

export function PeopleMap({
  people,
  open,
}: { people: Workbench["people"] } & SelectEntity) {
  const [limit, setLimit] = useState(people.nodes.length > 8 ? 8 : 0);
  const order = Object.keys(roles);
  const nodes = people.nodes
    .slice(0, limit || undefined)
    .sort((a, b) => order.indexOf(a.role_group) - order.indexOf(b.role_group));
  return (
    <MapPanel
      title="协作"
      icon={UsersRound}
      count={people.nodes.length + " 人"}
    >
      <div className="map-tools">
        <Quantity
          label="显示人数"
          limit={limit}
          setLimit={setLimit}
          values={[4, 6, 8, 12, 20, 50]}
        />
        <small>
          <Move size={13} />
          拖拽平移 · 滚轮缩放
        </small>
      </div>
      {nodes.length || people.owner.id ? (
        <Canvas key={limit} label="人物关系网络" legend={Object.values(roles)}>
          {(size) => (
            <PeopleGraph
              size={size}
              people={people}
              nodes={nodes}
              open={open}
            />
          )}
        </Canvas>
      ) : (
        <Empty>
          暂无协作人物
          <br />在 people/ 添加人物档案后重建索引
        </Empty>
      )}
    </MapPanel>
  );
}

function projectPositions(count: number, width: number, height: number) {
  const x = width / 2 - 78,
    y = height / 2 - 35;
  if (count <= 2)
    return [
      { x: -x, y: 0 },
      { x, y: 0 },
    ];
  const rows = Math.ceil(count / 2);
  return Array.from({ length: count }, (_, i) => {
    const t = (Math.floor(i / 2) / (rows - 1)) * 2 - 1;
    const side = i % 2 === 0 ? -1 : 1;
    return {
      x: side * (x - Math.abs(t) * Math.max(0, x - 102) * 0.78),
      y: t * y,
    };
  });
}

function ProjectCard({
  page,
  at,
  open,
}: { page: Project; at: Point } & SelectEntity) {
  const customer = page.kind === "customer";
  const Icon = customer ? Building2 : Folder;
  const tone = customer ? "var(--status-blue-fg)" : "var(--primary)";
  const badge = Math.min(page.status.length, 4) * 11 + 12;
  const [surface, ink] = customer
    ? ["var(--status-blue-bg)", tone]
    : /设计|计划|准备/.test(page.status)
      ? ["var(--status-purple-bg)", "var(--status-purple-fg)"]
      : /验证|试运行|暂停/.test(page.status)
        ? ["var(--status-orange-bg)", "var(--status-orange-fg)"]
        : ["var(--status-green-bg)", "var(--status-green-fg)"];
  return (
    <MapNode
      at={at}
      name={
        page.name +
        " · " +
        page.status +
        " · " +
        page.participants.length +
        " 人参与"
      }
      action={() => open(page.id)}
    >
      <rect
        className="map-rect"
        x={-68}
        y={-29}
        width={136}
        height={58}
        rx={10}
        stroke={customer ? "var(--status-blue-fg)" : "#dce2ed"}
        fill={customer ? "#f3f7ff" : "white"}
        strokeWidth={1.25}
      />
      <Icon
        x={-56}
        y={-19}
        size={15}
        stroke={tone}
        fill={customer ? "#dbeafe" : "#ecebff"}
      />
      <text
        textAnchor="start"
        fontSize={13.5}
        fontWeight={600}
        x={-35}
        y={-6}
        fill="#283249"
      >
        {short(page.name, 7)}
      </text>
      <rect x={-56} y={2} width={badge} height={18} rx={5} fill={surface} />
      <text x={-56 + badge / 2} y={15} fontSize={12} fill={ink}>
        {short(page.status, 4)}
      </text>
      <UsersRound size={12.5} x={9} y={4.5} stroke="#8794a9" />
      <text textAnchor="end" x={54} y={15} fontSize={12} fill="var(--gray)">
        {page.participants.length} 人
      </text>
    </MapNode>
  );
}

function ProjectGraph({
  nodes,
  owner,
  size,
  open,
}: { nodes: Project[]; owner: Person; size: Size } & SelectEntity) {
  const scale = Math.min(
    1.35,
    size.width / 395,
    size.height / Math.max(142, Math.ceil(nodes.length / 2) * 70),
  );
  const coords = projectPositions(
    nodes.length,
    size.width / scale,
    size.height / scale,
  );
  const teams = nodes.map(
    (p) => new Set(p.participants.map((person) => person.id)),
  );
  return (
    <g transform={`scale(${scale})`}>
      {nodes.map((page, i) => (
        <line
          key={page.id}
          x2={coords[i].x}
          y2={coords[i].y}
          stroke={page.kind === "customer" ? "#adcaff" : "#c9cfea"}
          strokeWidth={1.5}
        />
      ))}
      {nodes.map((page, i) =>
        nodes.slice(0, i).map((other, j) => {
          const shared = other.participants.filter((p) => teams[i].has(p.id));
          if (shared.length < 2) return null;
          const a = coords[i],
            b = coords[j];
          // Bend chords through the origin away from the solid owner links.
          const bend =
            Math.abs(a.y + b.y) < 1 && Math.abs(a.x + b.x) < 1 ? -92 : 0;
          return (
            <path
              key={j}
              d={`M${a.x},${a.y} Q${(a.x + b.x) / 2},${(a.y + b.y) / 2 + bend} ${b.x},${b.y}`}
              fill="none"
              stroke="#94a7c8"
              strokeDasharray="4 4"
              strokeWidth={1.25}
            >
              <title>
                {page.name} · {other.name} ·{" "}
                {shared.map((p) => p.name).join("、")}
              </title>
            </path>
          );
        }),
      )}
      {nodes.map((page, i) => (
        <ProjectCard key={page.id} page={page} at={coords[i]} open={open} />
      ))}
      <Owner owner={owner} open={open} />
    </g>
  );
}

const filters = { all: "全部", project: "项目", customer: "客户组织" };
export function ProjectMap({
  projects,
  open,
}: { projects: Workbench["projects"] } & SelectEntity) {
  const pages = [...projects.items, ...projects.customers];
  const [filter, setFilter] = useState("all");
  const [limit, setLimit] = useState(pages.length > 6 ? 6 : 0);
  const nodes = pages
    .filter((p) => filter === "all" || p.kind === filter)
    .slice(0, limit || undefined);
  return (
    <MapPanel title="项目与客户" icon={Folders} count={pages.length + " 个"}>
      <div className="map-tools">
        <div className="graph-tabs" aria-label="项目类型">
          {Object.entries(filters).map(([key, label]) => (
            <button
              key={key}
              aria-pressed={filter === key}
              onClick={() => setFilter(key)}
            >
              {label}
            </button>
          ))}
        </div>
        <Quantity
          label="显示"
          limit={limit}
          setLimit={setLimit}
          values={[2, 4, 6, 10, 20]}
        />
      </div>
      {nodes.length ? (
        <Canvas key={filter + limit} label="项目与客户网络">
          {(size) => (
            <ProjectGraph
              nodes={nodes}
              size={size}
              owner={projects.owner}
              open={open}
            />
          )}
        </Canvas>
      ) : (
        <Empty>
          暂无
          {filter === "all"
            ? "项目或客户组织"
            : filters[filter as keyof typeof filters]}
        </Empty>
      )}
    </MapPanel>
  );
}
