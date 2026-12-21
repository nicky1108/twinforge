import { useCallback, useEffect, useId, useRef, useState } from "react";
import {
  CheckCircle2,
  ChevronRight,
  CircleDashed,
  Clock3,
  Eye,
  Fingerprint,
  NotebookText,
  RefreshCw,
  Search,
  X,
} from "lucide-react";
import {
  api,
  Empty,
  Heading,
  type Health,
  type GraphConfig,
  Loading,
  notify,
  query,
  type RevProps,
  Tag,
  useData,
} from "./ui";
import { EntityDialog, ProjectDialog } from "./graph/Details";
import VaultPanel from "./graph/VaultPanel";
import { PeopleMap, ProjectMap } from "./graph/Maps";
import {
  kinds,
  type Bucket,
  type Entity,
  type Habit,
  type Workbench,
} from "./graph/model";

function EntitySearch({
  open,
  total,
}: {
  open: (id: string) => void;
  total: number;
}) {
  const [value, setValue] = useState("");
  const [results, setResults] = useState<Entity[]>();
  const [active, focus] = useState(0);
  const [show, expand] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const term = value.trim();
  const visible = show && !!term;
  useEffect(() => {
    const shortcut = (e: KeyboardEvent) => {
      if (
        e.key === "/" &&
        !e.ctrlKey &&
        !e.metaKey &&
        !e.altKey &&
        !document.querySelector('dialog[open], [role="dialog"]') &&
        !(e.target instanceof HTMLInputElement)
      ) {
        e.preventDefault();
        input.current?.focus();
      }
    };
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, []);
  useEffect(() => {
    if (!term) return;
    let live = true;
    const timer = window.setTimeout(async () => {
      try {
        const result = await api<{ items: Entity[] }>(
          "context/search?limit=30&q=" + query(term),
        );
        if (live) setResults(result.items);
      } catch (e) {
        if (live) {
          notify(e);
          expand(false);
        }
      }
    }, 140);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [term]);
  function change(s: string) {
    if (s.trim() !== term) setResults(undefined);
    setValue(s);
    focus(0);
    expand(true);
  }
  function choose(id: string) {
    change("");
    expand(false);
    open(id);
  }
  return (
    <div
      className="entity-search"
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) expand(false);
      }}
    >
      <Search size={17} />
      <input
        ref={input}
        aria-label="全局实体搜索"
        placeholder={"搜索全部 " + total + " 个实体"}
        title="检索名称、别名或正文"
        role="combobox"
        aria-expanded={visible}
        aria-controls="entity-results"
        autoComplete="off"
        aria-activedescendant={
          visible && results?.length ? "match-" + active : undefined
        }
        value={value}
        onFocus={() => expand(true)}
        onChange={(e) => change(e.target.value)}
        onKeyDown={(e) => {
          if (e.nativeEvent.isComposing) return;
          if (e.key === "Escape") {
            expand(false);
            return;
          }
          if (!results?.length) return;
          if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            expand(true);
            const index =
              (active + (e.key === "ArrowUp" ? -1 : 1) + results.length) %
              results.length;
            focus(index);
            document
              .getElementById("match-" + index)
              ?.scrollIntoView({ block: "nearest" });
          }
          if (e.key === "Enter" && visible && results[active]) {
            e.preventDefault();
            choose(results[active].id);
          }
        }}
      />
      {value ? (
        <button
          aria-label="清空搜索"
          className="ghost icon"
          onClick={() => {
            change("");
            input.current?.focus();
          }}
        >
          <X />
        </button>
      ) : (
        <kbd>/</kbd>
      )}
      {visible && (
        <div
          className="entity-results"
          role="listbox"
          id="entity-results"
          aria-label="匹配实体"
        >
          {results?.map((entity, i) => (
            <button
              role="option"
              id={"match-" + i}
              key={entity.id}
              aria-selected={active === i}
              onPointerMove={() => focus(i)}
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => choose(entity.id)}
            >
              <span>
                {entity.name}
                <small>{entity.rel_path}</small>
              </span>
              <Tag>{kinds[entity.type] || entity.type}</Tag>
            </button>
          ))}
          {!results ? (
            <small>正在搜索…</small>
          ) : (
            !results.length && <small>没有匹配实体</small>
          )}
        </div>
      )}
    </div>
  );
}

// Layered artwork uses one gradient per tile so it scales cleanly with the grid.
function HabitArt({ kind }: { kind: Habit }) {
  const id = useId();
  const fill = "url(#" + id + ")";
  return (
    <svg className="habit-art" viewBox="0 0 90 90" aria-hidden="true">
      <defs>
        <linearGradient id={id} x1="15%" y1="0%" x2="80%" y2="100%">
          <stop stopColor="var(--light)" />
          <stop offset="1" stopColor="var(--deep)" />
        </linearGradient>
      </defs>
      {kind === "expression" && (
        <>
          <path
            d="M45 36h16c14 0 21 8 21 19 0 7-3 12-9 16l2 10-13-7H45a19 19 0 1 1 0-38"
            fill={fill}
            opacity=".43"
          />
          <path
            d="M32 12h13c15 0 26 10 26 24S60 60 45 60H32L15 70l3-14C10 51 6 45 6 36 6 22 17 12 32 12"
            fill={fill}
          />
          {[24, 38, 52].map((x) => (
            <circle key={x} fill="white" cx={x} cy={36} r={4.2} />
          ))}
        </>
      )}
      {kind === "pace" && (
        <>
          <circle cx={47} cy={47} r={36} fill={fill} opacity={0.38} />
          <circle cx={43} cy={43} r={35} fill={fill} />
          <circle cx={43} cy={43} r={27} fill="white" opacity=".94" />
          <path
            d="M43 24v20l13 8"
            fill="none"
            stroke="var(--deep)"
            strokeWidth={5}
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <circle cx={43} cy={43} r={4} fill="var(--deep)" />
        </>
      )}
      {kind === "decision" && (
        <>
          {[32, 16, 0].map((y, i) => (
            <path
              key={y}
              transform={"translate(0 " + y + ")"}
              d="M40 8q5-3 10 0l30 16q6 4 0 8L50 49q-5 3-10 0L10 32q-6-4 0-8Z"
              opacity={[0.35, 0.66, 1][i]}
              fill={fill}
              strokeWidth={1.5}
              stroke="white"
              strokeOpacity=".6"
            />
          ))}
          <path
            d="m31 28 10 7 18-13"
            fill="none"
            stroke="white"
            strokeWidth={5}
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </>
      )}
      {kind === "focus" && (
        <>
          <circle cx={41} cy={49} r={34} fill={fill} />
          <circle cx={41} cy={49} r={25} fill="white" opacity=".93" />
          <circle cx={41} cy={49} r={18} fill={fill} />
          <circle cx={41} cy={49} r={9.5} fill="white" />
          <path
            d="M41 49 73 17"
            stroke="var(--deep)"
            strokeWidth={5}
            strokeLinecap="round"
          />
          <path d="m60 30 2-13L77 3l-1 11 11-1-15 15Z" fill={fill} />
        </>
      )}
    </svg>
  );
}

const tabs = {
  todo: { title: "我要处理的", icon: CircleDashed },
  watch: { title: "需要关注的", icon: Eye },
  done: { title: "我已完成的", icon: CheckCircle2 },
};
function Ledger({
  ledger,
  open,
}: {
  ledger: Workbench["ledger"];
  open: (id: string) => void;
}) {
  const [bucket, change] = useState<Bucket>("todo");
  const Icon = tabs[bucket].icon;
  return (
    <section className="graph-panel ledger" aria-label="我的工作台账">
      <header>
        <h2>
          <NotebookText />
          我的工作台账
        </h2>
        <small>
          <Clock3 size={13} />
          {ledger.updated_at ? "更新于 " + ledger.updated_at : "暂无更新"}
        </small>
      </header>
      <div className="graph-tabs" aria-label="台账分类">
        {(Object.keys(tabs) as Bucket[]).map((key) => (
          <button
            key={key}
            aria-pressed={bucket === key}
            onClick={() => change(key)}
          >
            {tabs[key].title}
            <span>{ledger[key].length}</span>
          </button>
        ))}
      </div>
      <div className={"ledger-list " + bucket} key={bucket}>
        {ledger[bucket].map((row) => (
          <button
            key={row.id}
            onClick={() => open(row.entity_id)}
            title={row.summary}
          >
            <Icon />
            <span className="ledger-copy">
              <span>
                <b>{row.title}</b>
                <em>{row.entity_name}</em>
              </span>
              <small>{row.summary}</small>
            </span>
            <time dateTime={row.updated_at}>
              {row.updated_at.slice(5, 10).replace("-", "/")}
            </time>
            <ChevronRight />
          </button>
        ))}
        {!ledger[bucket].length && <Empty>暂无{tabs[bucket].title}事项</Empty>}
      </div>
    </section>
  );
}

export default function Graph({ rev }: RevProps) {
  const [board, reload] = useData<Workbench>("context/workbench", rev);
  const [health, refresh] = useData<Health>("health", rev);
  const [config, reloadConfig] = useData<GraphConfig>("graph/config", rev);
  const [trail, navigate] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [index, setIndex] = useState(0);
  const refreshGraph = useCallback(() => {
    reloadConfig();
    reload();
    refresh();
  }, [reloadConfig, reload, refresh]);
  useEffect(() => {
    navigate([]);
    setIndex((v) => v + 1);
  }, [config?.vault_path]);
  async function rebuild() {
    setBusy(true);
    try {
      const res = await api<Health["graph"]>("context/rebuild", "POST");
      refreshGraph();
      setIndex((v) => v + 1);
      notify(
        "已重建 " + res.entities + " 个实体、" + res.relationships + " 条关系",
      );
    } catch (e) {
      notify(e);
    } finally {
      setBusy(false);
    }
  }
  if (!board || !health || !config) return <Loading />;
  const id = trail.at(-1);
  const pages = [...board.projects.items, ...board.projects.customers];
  const person = [board.people.owner, ...board.people.nodes].find(
    (p) => p.id === id,
  );
  const project = pages.find((p) => p.id === id);
  const total = Object.values(board.entity_stats).reduce((a, b) => a + b, 0);
  const open = (next: string) => navigate((list) => [...list, next]);
  const actions = {
    open,
    close: () => navigate([]),
    back:
      trail.length > 1
        ? () => navigate((list) => list.slice(0, -1))
        : undefined,
  };
  return (
    <>
      <Heading
        title="个人图谱"
        subtitle="在本机管理 Markdown 实体页、关系和工作台账。"
      >
        <EntitySearch key={index} open={open} total={total} />
        <button className="primary rebuild" disabled={busy} onClick={rebuild}>
          <RefreshCw className={busy ? "spin" : ""} />
          {busy ? "正在重建" : "重建索引"}
        </button>
      </Heading>
      <VaultPanel config={config} refresh={refreshGraph} />
      {health.graph.warnings.length > 0 && (
        <p role="alert">
          以下文件含无法索引的条目　{health.graph.warnings.join("、")}
        </p>
      )}
      <div className="workbench">
        <section className="graph-panel" aria-label="我的工作习惯">
          <header>
            <h2>
              <Fingerprint />
              我的工作习惯
            </h2>
          </header>
          <div className="habits">
            {board.habits.map((card) => (
              <div className={"habit " + card.key} key={card.key}>
                <div>
                  <h3>{card.title}</h3>
                  <p title={card.text}>{card.text}</p>
                </div>
                <HabitArt kind={card.key} />
              </div>
            ))}
          </div>
        </section>
        <PeopleMap people={board.people} open={open} />
        <Ledger ledger={board.ledger} open={open} />
        <ProjectMap projects={board.projects} open={open} />
      </div>
      {id &&
        (project ? (
          <ProjectDialog
            page={project}
            pages={pages}
            {...actions}
            switchPage={(next) =>
              navigate((list) => [...list.slice(0, -1), next])
            }
          />
        ) : (
          <EntityDialog key={id} id={id} person={person} {...actions} />
        ))}
    </>
  );
}
