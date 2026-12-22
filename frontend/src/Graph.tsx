import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type ReactNode,
} from "react";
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
  type Health,
  type GraphConfig,
  type GraphMode,
  Loading,
  Modal,
  notify,
  query,
  type RevProps,
  Tag,
  useData,
} from "./ui";
import Pagination, { PageData } from "./Pagination";
import { EntityDialog, ProjectDialog } from "./graph/Details";
import VaultPanel from "./graph/VaultPanel";
import EnterpriseGraphPanel from "./graph/EnterpriseGraphPanel";
import { ECPortal } from "./EnterpriseContextCard";
import { PeopleMap, ProjectMap } from "./graph/Maps";
import {
  kinds,
  type Bucket,
  type Entity,
  type Entry,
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

export function HabitsPanel({
  habits,
  style,
}: {
  habits: Workbench["habits"];
  style?: Workbench["style_profile"];
}) {
  const [show, expand] = useState(false);
  const expression = habits.find((card) => card.key === "expression");
  const labels = [
    ...new Set(
      habits
        .filter((c) => !c.is_empty && c.source_label)
        .map((c) => c.source_label),
    ),
  ];
  const warnings = style?.sources.filter((s) => s.warning) ?? [];
  return (
    <>
      <section className="graph-panel habit-panel" aria-label="我的工作习惯">
        <header>
          <h2>
            <Fingerprint />
            我的工作习惯
          </h2>
          {warnings.length ? (
            <Tag color="amber">
              {warnings.map((s) => s.label).join("、")}不可用
            </Tag>
          ) : (
            <small className="habit-sources" title={labels.join(" / ")}>
              {labels.length ? "来自" + labels.join(" / ") : "未配置风格来源"}
            </small>
          )}
        </header>
        <div className="habits">
          {habits.map((card) => (
            <div className={"habit " + card.key} key={card.key}>
              <div>
                <h3>{card.title}</h3>
                <p title={card.full_text || card.text}>{card.text}</p>
                <small>
                  {!card.is_empty && card.source_label}
                  {card.key === "expression" && !card.is_empty && (
                    <button
                      className="link"
                      onClick={() => expand(true)}
                      aria-label="查看完整沟通风格"
                    >
                      全文
                    </button>
                  )}
                </small>
              </div>
              <HabitArt kind={card.key} />
            </div>
          ))}
        </div>
        {expression?.is_empty && (
          <p className="graph-hint">
            尚未读取到沟通风格。可新建 <code>profile/style.md</code>
            ，在中心人物页添加「沟通风格」章节，或在上方指定只读风格或习惯文件。
          </p>
        )}
      </section>
      {show && expression && (
        <Modal title="沟通风格" onClose={() => expand(false)}>
          <div className="form source-detail">
            <b>{expression.source_label || expression.title}</b>
            <p>{expression.full_text || expression.text}</p>
            {style?.summary && style.summary !== expression.full_text && (
              <>
                <b>代回使用的风格</b>
                <p>{style.summary}</p>
              </>
            )}
            <small>
              代回先采用图谱档案，再补充只读风格偏好、中心人物页、图谱风格页和习惯文件中的规则。只使用当前会话可见的内容，保密与事实边界始终优先。
            </small>
          </div>
        </Modal>
      )}
    </>
  );
}

const tabs = {
  todo: { title: "我要处理的", icon: CircleDashed },
  watch: { title: "需要关注的", icon: Eye },
  done: { title: "我已完成的", icon: CheckCircle2 },
};
export function LedgerPanel({
  ledger,
  meta,
  open,
}: {
  ledger: Workbench["ledger"];
  meta?: Workbench["ledger_meta"];
  open: (id: string) => void;
}) {
  const [bucket, change] = useState<Bucket>("todo");
  const [page, setPage] = useState(1);
  const [result, setResult] = useState<PageData<Entry>>();
  const [loading, setLoading] = useState(false);
  const limit = Math.min(20, ledger[bucket].length || 20);
  const total =
    result?.total ??
    Math.min(meta?.bucket_totals?.[bucket] ?? ledger[bucket].length, 1000);
  const items = result?.items ?? ledger[bucket].slice(0, limit);
  const requestId = useRef(0);
  function reset(key: Bucket) {
    requestId.current++;
    change(key);
    setPage(1);
    setResult(undefined);
    setLoading(false);
  }
  async function jump(next: number) {
    if (next === 1) {
      reset(bucket);
      return;
    }
    const id = ++requestId.current;
    setLoading(true);
    try {
      const data = await api<PageData<Entry>>(
        `context/ledger?bucket=${bucket}&page=${next}&page_size=${limit}`,
      );
      if (requestId.current === id) {
        setResult(data);
        setPage(next);
      }
    } catch (e) {
      notify(e);
    } finally {
      if (requestId.current === id) setLoading(false);
    }
  }
  const [detail, view] = useState<Entry>();
  const empty =
    !ledger.todo.length && !ledger.watch.length && !ledger.done.length;
  const Icon = tabs[bucket].icon;
  return (
    <>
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
        {meta && (
          <div className="row wrap ledger-sources">
            {meta.sources.map((s) =>
              s.warning ? (
                <Tag key={s.source} color="amber">
                  {s.label}不可用
                </Tag>
              ) : s.count ? (
                <Tag key={s.source}>
                  {s.label} {s.count}
                </Tag>
              ) : null,
            )}
            {meta.truncated && (
              <small>共 {meta.total_before_limit} 项，按分类分页查看</small>
            )}
          </div>
        )}
        <div className="graph-tabs" aria-label="台账分类">
          {(Object.keys(tabs) as Bucket[]).map((key) => (
            <button
              key={key}
              aria-pressed={bucket === key}
              onClick={() => reset(key)}
            >
              {tabs[key].title}
              <span>{meta?.bucket_totals?.[key] ?? ledger[key].length}</span>
            </button>
          ))}
        </div>
        <div className={"ledger-list " + bucket} key={bucket + page}>
          {items.map((row) => (
            <button
              key={row.id}
              onClick={() =>
                row.entity_id && row.clickable !== false
                  ? open(row.entity_id)
                  : view(row)
              }
              title={row.summary}
            >
              <Icon />
              <span className="ledger-copy">
                <span>
                  <b>{row.title}</b>
                  <em>{row.entity_name || row.source_label}</em>
                </span>
                <small>{row.summary}</small>
              </span>
              <time dateTime={row.updated_at}>
                {row.updated_at.slice(5, 10).replace("-", "/")}
              </time>
              <ChevronRight />
            </button>
          ))}
          {empty ? (
            <p className="graph-hint">
              暂无工作事项。可在图谱页面使用 <code>- [ ]</code>{" "}
              复选框或「待办」「风险」章节，也可在上方开启近期消息提炼或配置只读台账文件。
            </p>
          ) : (
            !ledger[bucket].length && (
              <Empty>暂无{tabs[bucket].title}事项</Empty>
            )
          )}
        </div>
        {total > limit && (
          <Pagination
            total={total}
            page={page}
            pageSize={limit}
            totalPages={Math.ceil(total / limit)}
            loading={loading}
            onPageChange={jump}
          />
        )}
      </section>
      {detail && (
        <Modal title="事项详情" onClose={() => view(undefined)}>
          <div className="form source-detail">
            <b>{detail.title}</b>
            <p>{detail.summary || "暂无摘要"}</p>
            <div className="row wrap">
              <Tag>{tabs[bucket].title}</Tag>
              <Tag>{detail.source_label || detail.entity_name}</Tag>
              <small>
                {detail.updated_at
                  ? "更新于 " + detail.updated_at
                  : "暂无更新日期"}
              </small>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}

export function GraphHeading({
  mode,
  reload,
  saved = false,
  children,
}: {
  saved?: boolean;
  mode: GraphMode;
  reload: () => void;
  children?: ReactNode;
}) {
  const [saving, setSaving] = useState(false);
  const [error, fail] = useState("");
  async function choose(next: GraphMode) {
    fail("");
    if (next === mode) return;
    setSaving(true);
    try {
      await api("graph/config", "PUT", { graph_mode: next });
      reload();
    } catch (e) {
      fail(e instanceof Error ? e.message : "保存失败");
      notify(e);
    } finally {
      setSaving(false);
    }
  }
  return (
    <div className="heading graph-heading">
      <div>
        <div className="row wrap">
          <h1>个人图谱</h1>
          <span className="mode-prefix">图谱模式</span>
          <div
            className="graph-tabs graph-modes graph-mode-switch"
            role="group"
            aria-label="图谱模式"
          >
            <button
              disabled={saving}
              aria-pressed={mode === "local"}
              onClick={() => choose("local")}
            >
              本地模式
            </button>
            <button
              disabled={saving}
              aria-pressed={mode === "qwenwork_ec"}
              onClick={() => choose("qwenwork_ec")}
            >
              千问办公 EC 模式
            </button>
          </div>
          <span
            className={
              "mode-save-badge " + (error ? "failure" : saved ? "saved" : "")
            }
            role="status"
            aria-live="polite"
          >
            {saving
              ? "保存中…"
              : error
                ? "保存失败 · " + error
                : saved
                  ? "已保存"
                  : "切换即保存"}
          </span>
        </div>
        <p>
          {mode === "local"
            ? "在本机管理 Markdown 实体页、关系和工作台账。"
            : "本地图谱目录与数据已保留，随时可切回。切换模式不会改变代回权限。"}
        </p>
      </div>
      <div className="row">{children}</div>
    </div>
  );
}

export default function Graph({ rev }: RevProps) {
  const [config, reloadConfig] = useData<GraphConfig>("graph/config", rev);
  const [stamp, savedAt] = useState(0);
  useEffect(() => {
    if (!stamp) return;
    const timer = window.setTimeout(() => savedAt(0), 2400);
    return () => clearTimeout(timer);
  }, [stamp]);
  const modeSaved = () => {
    savedAt(Date.now());
    reloadConfig();
  };
  if (!config) return <Loading />;
  if (config.graph_mode === "qwenwork_ec")
    return (
      <>
        <GraphHeading mode="qwenwork_ec" saved={!!stamp} reload={modeSaved}>
          <ECPortal />
        </GraphHeading>
        <EnterpriseGraphPanel rev={rev} />
      </>
    );
  return (
    <LocalGraph
      saved={!!stamp}
      modeSaved={modeSaved}
      rev={rev}
      config={config}
      reloadConfig={reloadConfig}
    />
  );
}

function LocalGraph({
  saved,
  modeSaved,
  rev,
  config,
  reloadConfig,
}: RevProps & {
  saved: boolean;
  modeSaved: () => void;
  config: GraphConfig;
  reloadConfig: () => void;
}) {
  const [board, reload] = useData<Workbench>("context/workbench", rev);
  const [health, refresh] = useData<Health>("health", rev);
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
      <GraphHeading mode="local" saved={saved} reload={modeSaved}>
        <EntitySearch key={index} open={open} total={total} />
        <button className="primary rebuild" disabled={busy} onClick={rebuild}>
          <RefreshCw className={busy ? "spin" : ""} />
          {busy ? "正在重建" : "重建索引"}
        </button>
      </GraphHeading>
      <VaultPanel
        config={config}
        refresh={refreshGraph}
        owner={board.owner_resolution}
      />
      {health.graph.warnings.length > 0 && (
        <p role="alert">
          以下文件含无法索引的条目　{health.graph.warnings.join("、")}
        </p>
      )}
      <div className="workbench">
        <HabitsPanel habits={board.habits} style={board.style_profile} />
        <PeopleMap people={board.people} open={open} />
        <LedgerPanel
          ledger={board.ledger}
          meta={board.ledger_meta}
          open={open}
        />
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
