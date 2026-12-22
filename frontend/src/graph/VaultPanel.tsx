import { useEffect, useState } from "react";
import {
  ArrowUp,
  ChevronDown,
  ChevronRight,
  FileText,
  Folder,
  FolderOpen,
  Home,
  LoaderCircle,
  Sparkles,
} from "lucide-react";
import {
  api,
  type BrowseResponse,
  type GraphConfig,
  type GraphContextConfig,
  Modal,
  notify,
  query,
  type ReadonlyFile,
  Tag,
} from "../ui";
import type { Workbench } from "./model";

const labels = {
  idle: ["未运行", ""],
  running: ["梳理中", "purple"],
  completed: ["已完成", "green"],
  skipped_readonly: ["示例目录只读，已跳过", "amber"],
  skipped_disabled: ["已关闭自动梳理", ""],
  failed: ["梳理失败", "red"],
};

function VaultBrowserModal({
  onClose,
  onSelect,
}: {
  onClose: () => void;
  onSelect: (path: string, create: boolean) => void;
}) {
  const [folder, setFolder] = useState("");
  const [data, setData] = useState<BrowseResponse>();
  const [name, setName] = useState("");
  const [create, allow] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  useEffect(() => {
    let current = true;
    setLoading(true);
    setError("");
    api<BrowseResponse>(
      "graph/browse" + (folder ? "?path=" + query(folder) : ""),
    )
      .then((result) => {
        if (current) {
          setData(result);
          setName("");
          allow(false);
        }
      })
      .catch((e) => {
        if (current) setError(e.message);
      })
      .finally(() => {
        if (current) setLoading(false);
      });
    return () => {
      current = false;
    };
  }, [folder]);
  const child = name.trim();
  const invalid = child === "." || child === ".." || /[\\/\0]/.test(child);
  const reason = child
    ? invalid
      ? "请输入单个子目录名称"
      : !create
        ? "请勾选创建并初始化选项"
        : ""
    : data?.select_block_reason;
  const target = data?.current_path.replace(/\/$/, "") + "/" + child;
  return (
    <Modal title="选择本地图谱目录" onClose={onClose}>
      <form
        className="form vault-browser"
        onSubmit={(e) => {
          e.preventDefault();
          if (data && !reason && !loading && !error)
            onSelect(child ? target : data.current_path, create);
        }}
      >
        <div className="row wrap">
          <button
            type="button"
            disabled={loading || !data?.parent_path}
            onClick={() => setFolder(data?.parent_path || "")}
          >
            <ArrowUp />
            返回上级
          </button>
          <button
            type="button"
            disabled={loading}
            onClick={() => setFolder(data?.home_path || "")}
          >
            <Home />
            回到主目录
          </button>
          {loading && <LoaderCircle className="spin" size={16} />}
        </div>
        {error && (
          <div role="alert" className="host-note failure">
            {error}
          </div>
        )}
        {data && (
          <>
            <div className="row vault-location">
              <FolderOpen size={17} />
              <code>{data.current_path}</code>
            </div>
            <div className="vault-entries" key={data.current_path}>
              {data.entries.map((entry) => {
                const muted = !entry.writable || !entry.selectable;
                const hint =
                  entry.select_block_reason || (!entry.writable ? "只读" : "");
                return (
                  <button
                    type="button"
                    className={muted ? "muted" : ""}
                    key={entry.path}
                    disabled={loading}
                    title={hint || entry.path}
                    onClick={() => setFolder(entry.path)}
                  >
                    <Folder size={18} />
                    <span>{entry.name}</span>
                    {entry.is_vault_like && <Tag color="teal">已有图谱</Tag>}
                    {muted && (
                      <small>{entry.selectable ? "只读" : "仅浏览"}</small>
                    )}
                    <ChevronRight />
                  </button>
                );
              })}
              {!data.entries.length && <p>没有可浏览的子目录</p>}
              {data.truncated && (
                <small>仅显示前 200 项，也可以返回面板直接输入完整路径。</small>
              )}
            </div>
            <input
              aria-label="新子目录名"
              placeholder="新子目录名（可选）"
              maxLength={160}
              value={name}
              onChange={(e) => {
                setName(e.target.value);
                allow(!!e.target.value.trim());
              }}
            />
            <label className="row create-vault">
              <input
                type="checkbox"
                checked={create}
                onChange={(e) => allow(e.target.checked)}
              />
              不存在时创建并初始化标准骨架目录
            </label>
            {create && (
              <small>
                people / orgs / projects / topics / knowledge / sources / graph
              </small>
            )}
            {reason && <small>{reason}</small>}
            <div className="row vault-end modal-sticky-actions">
              <button type="button" onClick={onClose}>
                取消
              </button>
              <button
                className="primary"
                disabled={!!reason || loading || !!error}
              >
                {child ? "选定新目录" : "选定当前目录"}
              </button>
            </div>
          </>
        )}
      </form>
    </Modal>
  );
}

const sources: [ReadonlyFile, string, string][] = [
  ["readonly_habits_file", "外部习惯文件", "habits.json"],
  ["readonly_style_file", "外部风格偏好文件", "memory.json"],
  ["readonly_ledger_file", "外部台账文件", "ledger.json"],
];
const methods: Record<string, string> = {
  config: "手动指定", index_md: "index.md", format_md: "FORMAT.md",
  people_owner: "people/owner", alias: "本人标记或别名",
};
const defaults: GraphContextConfig = {
  mode: "local",
  owner_entity_id: "",
  readonly_habits_file: null,
  readonly_style_file: null,
  readonly_ledger_file: null,
  extract_ledger_from_messages: true,
  ledger_max_items_per_bucket: 50,
};

type VaultProps = {
  config: GraphConfig;
  owner?: Workbench["owner_resolution"];
  refresh: () => void;
};

function SourceSettings({ config, owner, refresh, disabled }: VaultProps & { disabled: boolean }) {
  const saved = config.graph_context ?? defaults;
  const [draft, edit] = useState<Partial<GraphContextConfig>>({});
  const [busy, saving] = useState(false);
  const fields = { ...saved, ...draft };
  const changes = Object.fromEntries(Object.entries(draft).filter(([key, value]) =>
    value !== (saved[key as keyof GraphContextConfig] ?? "")
  ));
  const dirty = !!Object.keys(changes).length;
  const extract = fields.extract_ledger_from_messages;
  async function save() {
    saving(true);
    try {
      await api("graph/config", "PUT", changes);
      edit({});
      refresh();
      notify("图谱来源设置已保存");
    } catch (e) {
      notify(e);
    } finally {
      saving(false);
    }
  }
  return (
    <details className="source-settings">
      <summary>
        中心人物与外部只读数据源（高级）
        <small>{owner?.owner_id
          ? owner.owner_name + "（" + methods[owner.method] + "）"
          : "未识别中心人物"}</small>
        <ChevronDown size={15} />
      </summary>
      <p>外部文件仅本机只读，绝不写回。填写绝对路径或以 ~/ 开头的路径，清空后保存即可解除关联。支持 JSON、Markdown 与 TXT，每个文件不超过 2 MiB。</p>
      <div className="source-fields">
        <label>
          <span>指定中心人物（可选）</span>
          <input
            value={fields.owner_entity_id}
            maxLength={256}
            placeholder="实体 ID、图谱相对路径或唯一别名"
            disabled={busy}
            onChange={(e) => edit({ ...draft, owner_entity_id: e.target.value })}
          />
          <small>{owner?.hint || (owner?.method === "config" ? "清空后恢复自动识别" : "留空时自动识别")}</small>
        </label>
        {sources.map(([key, title, example]) => {
          const source = config.external_sources_status?.[key];
          const state = source?.status;
          return (
            <label key={key}>
              <span className="row wrap">
                {title}
                <Tag color={state === "ok" ? "green" : state === "unavailable" ? "amber" : ""}>
                  {key in changes ? "待保存" : state === "ok" ? "可读取" : state === "unavailable" ? "不可用" : "未配置"}
                </Tag>
              </span>
              <input
                aria-label={title}
                value={fields[key] ?? ""}
                placeholder={"只读文件路径，如 " + example}
                autoComplete="off"
                spellCheck={false}
                disabled={busy}
                onChange={(e) => edit({ ...draft, [key]: e.target.value })}
              />
              {source?.warning && <small>{source.warning}</small>}
            </label>
          );
        })}
      </div>
      <div className="row wrap">
        <button
          role="switch"
          className="toggle"
          aria-label="从 TwinForge 近期消息按规则提炼事项"
          aria-checked={extract}
          disabled={busy}
          onClick={() => edit({ ...draft, extract_ledger_from_messages: !extract })}
        />
        从 TwinForge 近期消息按规则提炼事项
        <button className="primary" disabled={busy || disabled || !dirty} onClick={save}>
          {busy ? "正在保存…" : "保存来源设置"}
        </button>
      </div>
      <small>仅在本机保留脱敏摘要，每类最多 60 条，展示近 30 天的事项。关闭后停止提炼并隐藏近期消息来源。</small>
    </details>
  );
}

export default function VaultPanel({
  config,
  owner,
  refresh,
}: VaultProps) {
  const [path, edit] = useState(config.vault_path);
  const [create, allow] = useState(false);
  const [show, browse] = useState(false);
  const [busy, setBusy] = useState(false);
  const c = config.curation;
  const running = c.status === "running";
  const pending = path.trim() !== config.vault_path;
  const sample = config.is_sample_graph;
  const [label, color] = labels[c.status];
  const disabledReason = sample
    ? "请先切换到自定义目录"
    : !config.writable
      ? "当前目录不可写"
      : pending
        ? "请先保存目录更改"
        : running
          ? "正在梳理中"
          : "";
  useEffect(() => {
    edit(config.vault_path);
    allow(false);
  }, [config.vault_path]);
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(refresh, 3000);
    return () => clearInterval(timer);
  }, [running, refresh]);

  async function update(action: "switch" | "toggle" | "run") {
    setBusy(true);
    try {
      if (action === "run") {
        await api("graph/curate/auto", "POST", { wait: false });
      } else {
        const result = await api<GraphConfig>(
          "graph/config",
          "PUT",
          action === "switch"
            ? {
                vault_path: path.trim(),
                create_if_missing: create,
                init_skeleton: true,
              }
            : {
                auto_curate_on_agent_start: !config.auto_curate_on_agent_start,
              },
        );
        if (action === "switch") {
          edit(result.vault_path);
          allow(false);
          notify("已切换图谱目录并重建索引");
        }
      }
    } catch (e) {
      notify(e);
    } finally {
      setBusy(false);
      refresh();
    }
  }
  return (
    <section className="card vault-panel" aria-label="个人图谱目录与自动梳理">
      <form
        className="row wrap vault-path"
        onSubmit={(e) => {
          e.preventDefault();
          if (!busy && !running && pending && path.trim()) update("switch");
        }}
      >
        <label className="row" htmlFor="vault-path">
          <FolderOpen size={18} />
          图谱目录
        </label>
        <Tag color={sample ? "amber" : config.writable ? "green" : "red"}>
          {sample
            ? "内置示例 · 只读"
            : config.writable
              ? "自定义目录 · 可写"
              : "不可写"}
        </Tag>
        <input
          id="vault-path"
          title={path}
          value={path}
          disabled={busy || running}
          maxLength={1024}
          placeholder="绝对路径或 ~/my-graph"
          onChange={(e) => edit(e.target.value)}
        />
        <button
          type="button"
          onClick={() => browse(true)}
          disabled={busy || running}
        >
          选择目录
        </button>
        <button
          type="submit"
          className="primary"
          disabled={!pending || !path.trim() || busy || running}
        >
          切换目录
        </button>
      </form>
      {pending && (
        <label className="row create-vault">
          <input
            type="checkbox"
            checked={create}
            onChange={(e) => allow(e.target.checked)}
          />
          目录不存在时创建并初始化标准骨架
        </label>
      )}
      <div className="row wrap vault-controls">
        <button
          type="button"
          className="toggle"
          role="switch"
          aria-label="Agent 启动后自动梳理并落盘"
          aria-checked={config.auto_curate_on_agent_start}
          disabled={busy}
          onClick={() => update("toggle")}
        />
        <span>Agent 启动后自动梳理并落盘</span>
        <Tag color={color}>
          {running && <LoaderCircle className="spin" size={13} />}
          {label}
        </Tag>
        <small>
          {sample
            ? "切换到自定义目录后可写入"
            : c.trigger === "agent_start"
              ? "Agent 启动自动"
              : c.trigger === "manual"
                ? "手动触发"
                : ""}
          {!sample && c.finished_at_ms
            ? " · " +
              new Date(c.finished_at_ms).toLocaleString("zh-CN", {
                hour12: false,
              })
            : ""}
        </small>
        <button
          className="curate-now"
          disabled={busy || !!disabledReason}
          title={disabledReason || "使用运行中 Agent 的图谱模型增量写入"}
          onClick={() => update("run")}
        >
          {running ? <LoaderCircle className="spin" /> : <Sparkles />}
          立即重新梳理
        </button>
      </div>
      {c.error && (
        <div role="alert" className="host-note failure">
          {c.error}
        </div>
      )}
      {(c.run_id || c.warnings.length > 0) && (
        <details>
          <summary className="wrap">
            <span className="row">
              <FileText size={15} />
              落盘 {c.written_files.length} 个文件
            </span>
            <small>
              新增 {c.entities_created} / 更新 {c.entities_updated} 实体 · 新增{" "}
              {c.relationships_added} 关系 · {c.insights_count} 条洞察
            </small>
            {c.model_used && (
              <small>
                {c.model_used} · {c.model_slot}
              </small>
            )}
            <ChevronDown size={15} />
          </summary>
          <div className="vault-report">
            {c.summary && <p>{c.summary}</p>}
            {c.written_files.map((f) => (
              <code key={f}>{f}</code>
            ))}
            {c.warnings.map((w, i) => (
              <div className="host-note" key={i}>
                {w}
              </div>
            ))}
          </div>
        </details>
      )}
      <SourceSettings config={config} refresh={refresh} owner={owner} disabled={busy || running || pending} />
      {show && (
        <VaultBrowserModal
          onClose={() => browse(false)}
          onSelect={(value, init) => {
            edit(value);
            allow(init);
            browse(false);
          }}
        />
      )}
    </section>
  );
}
