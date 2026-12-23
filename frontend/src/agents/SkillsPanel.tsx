import { useState, useEffect, useRef } from "react";
import { Download, PenLine, Pencil, Trash2 } from "lucide-react";
import {
  api,
  notify,
  Modal,
  Tag,
  Tabs,
  Empty,
  Loading,
  type AgentItem,
} from "../ui";
import {
  registryPath,
  scopes,
  type CustomSkill,
  type HubItem,
  type Skill,
  type Skills,
  type SkillStatus,
  type Scope,
} from "./extensions";
import { ExtensionList, type Actions } from "./ExtensionList";

const states = {
  installed: ["已安装", "green"],
  external: ["本机已有", "teal"],
  downloaded: ["已下载未装入", "blue"],
  not_installed: ["未安装", ""],
};
export function uninstallMessage(skill: Skill) {
  return [
    !skill.managed_by_twinforge ? "此技能由本机外部安装。" : "",
    skill.is_shared_dir || skill.in_compat_dir
      ? "此技能位于共享目录，卸载会影响共用该目录的 Agent。"
      : "",
    "确认卸载 " + skill.skill_id + "？",
    skill.installed_path,
    skill.in_library ? "全局库中的副本会保留。" : "",
  ]
    .filter(Boolean)
    .join(" ");
}
export function marketPath(q: string, agent: string) {
  const query = q.trim();
  if ([...query].length === 1) return "";
  return (
    "skills-hub/" +
    (query ? "search?q=" + encodeURIComponent(query) + "&" : "popular?") +
    "agent_id=" +
    encodeURIComponent(agent)
  );
}
type Catalog = { items: HubItem[]; stale: boolean; cached: boolean };
type SkillProps = Actions & { agent: AgentItem; skills: Skills };
export function MarketResults({
  agent,
  skills,
  busy,
  run,
  query,
  data,
  error,
}: SkillProps & { query: string; data?: Catalog; error?: string }) {
  if ([...query.trim()].length === 1) return <p>至少输入 2 个字符开始搜索</p>;
  if (error)
    return (
      <div className="host-note failure" role="alert">
        {error}
      </div>
    );
  if (!data) return <Loading />;
  const local = new Map(skills.items.map((s) => [s.skill_id, s]));
  return (
    <>
      {data.stale && (
        <div className="host-note">
          技能源暂时不可用，正在显示上次获取的结果。
        </div>
      )}
      <ExtensionList
        kind="market"
        headings={["技能", "热度", "当前 Agent 状态", "操作"]}
      >
        {data.items.map((row) => {
          const item = local.get(row.skill_id);
          const match =
            item && (!item.source || item.source === row.source)
              ? item
              : undefined;
          const status: SkillStatus = match?.status ?? "not_installed";
          const [label, color] = states[status];
          const installed = status === "installed";
          const external =
            status === "external" ||
            (installed && match && !match.managed_by_twinforge);
          const action = installed
            ? "重新同步"
            : status === "downloaded"
              ? "装入本 Agent"
              : skills.supports_skills_install
                ? "下载并安装"
                : "下载到全局库";
          return (
            <div className="ext-list-row" key={row.source + "/" + row.skill_id}>
              <div className="ext-identity">
                <div className="ext-name">
                  <b>{row.name}</b>
                  {row.is_official && <Tag color="green">官方</Tag>}
                  <small>{row.source}</small>
                </div>
                <div className="ext-state">
                  <Tag color={color}>{label}</Tag>
                </div>
              </div>
              <div className="ext-info">
                <div className="ext-meta ext-installs">
                  {row.installs.toLocaleString("en-US")} 次安装
                </div>
              </div>
              <div className="ext-actions">
                <button
                  className={status === "not_installed" ? "primary" : ""}
                  disabled={
                    busy ||
                    !!external ||
                    (!skills.supports_skills_install && status === "downloaded")
                  }
                  onClick={() =>
                    run(async () => {
                      if (status === "downloaded") {
                        await api(
                          "agents/" + agent.id + "/skills/install",
                          "POST",
                          { from: "library", skill_id: row.skill_id },
                        );
                      } else {
                        const res = await api<{ partial_fallback: boolean }>(
                          "skills-hub/download",
                          "POST",
                          {
                            source: row.source,
                            skill_id: row.skill_id,
                            install_to_agent_id: skills.supports_skills_install
                              ? agent.id
                              : undefined,
                          },
                        );
                        if (res.partial_fallback)
                          return (
                            "上游限流，已通过备用地址仅下载 SKILL.md" +
                            (skills.supports_skills_install
                              ? " 并装入当前 Agent"
                              : "")
                          );
                      }
                      return skills.supports_skills_install
                        ? "已安装到 " + agent.display_name
                        : "已下载到全局库";
                    })
                  }
                >
                  {!external && <Download />}
                  {external ? "本机已有" : action}
                </button>
              </div>
            </div>
          );
        })}
      </ExtensionList>
    </>
  );
}

function Marketplace(props: SkillProps & { refreshKey: number }) {
  const [query, search] = useState("");
  const [result, setResult] = useState<{
    path: string;
    data?: Catalog;
    error?: string;
  }>();
  const path = marketPath(query, props.agent.id);
  const tick = props.refreshKey;
  const previous = useRef(tick);
  useEffect(() => {
    if (!path) return;
    let live = true;
    const timer = setTimeout(
      () => {
        const manual = previous.current !== tick;
        previous.current = tick;
        api<Catalog>(path + (manual ? "&refresh=true" : ""))
          .then((data) => {
            if (live) setResult({ path, data });
          })
          .catch((e) => {
            if (live) setResult({ path, error: e.message });
          });
      },
      query.trim() ? 300 : 0,
    );
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [path, tick]);
  return (
    <>
      <div className="ext-toolbar">
        <b>{query.trim() ? "搜索结果" : "热门榜单"}</b>
        <input
          aria-label="搜索 skills.sh"
          type="search"
          value={query}
          placeholder="搜索 skills.sh 技能，例如 pdf"
          onChange={(e) => search(e.target.value)}
        />
      </div>
      <MarketResults
        {...props}
        query={query}
        data={result?.path === path ? result.data : undefined}
        error={result?.path === path ? result.error : undefined}
      />
    </>
  );
}

function CustomSkillModal({
  item,
  onClose,
  busy,
  run,
}: { item: CustomSkill; onClose: () => void } & Actions) {
  const [draft, change] = useState(item);
  return (
    <Modal
      title={item.id ? "编辑自定义 Skill" : "手写自定义 Skill"}
      onClose={() => {
        if (!busy) onClose();
      }}
    >
      <form
        className="form"
        onSubmit={(e) => {
          e.preventDefault();
          run(async () => {
            await api(
              item.id ? registryPath(item) : "registry",
              item.id ? "PUT" : "POST",
              draft,
            );
            onClose();
            return "自定义技能已保存";
          });
        }}
      >
        <div className="pair">
          <label>
            技能标识
            <input
              required
              maxLength={64}
              readOnly={!!item.id}
              value={draft.id}
              placeholder="brief-notes"
              onChange={(e) => change({ ...draft, id: e.target.value })}
            />
          </label>
          <label>
            作用域
            <select
              disabled={!!item.id}
              value={draft.scope}
              onChange={(e) =>
                change({ ...draft, scope: e.target.value as Scope })
              }
            >
              {Object.entries(scopes).map(([key, label]) => (
                <option key={key} value={key}>
                  {label}
                </option>
              ))}
            </select>
          </label>
        </div>
        <label>
          名称
          <input
            value={draft.display_name}
            maxLength={120}
            onChange={(e) => change({ ...draft, display_name: e.target.value })}
          />
        </label>
        <label>
          说明
          <input
            value={draft.description}
            maxLength={400}
            onChange={(e) => change({ ...draft, description: e.target.value })}
          />
        </label>
        <label>
          技能正文
          <textarea
            rows={8}
            maxLength={16000}
            placeholder="输入 Markdown 操作规程"
            value={draft.instructions}
            onChange={(e) => change({ ...draft, instructions: e.target.value })}
          />
        </label>
        <label className="kb-check">
          <input
            type="checkbox"
            checked={draft.enabled}
            onChange={(e) => change({ ...draft, enabled: e.target.checked })}
          />
          在配置投影中启用
        </label>
        <div className="modal-sticky-actions">
          <button className="primary" disabled={busy}>
            保存注册项
          </button>
        </div>
      </form>
    </Modal>
  );
}

type Preview = {
  name: string;
  files: string[];
  content: string;
  truncated: boolean;
};
export function SkillsPanel(props: SkillProps & { refreshKey: number }) {
  const { agent, skills, busy, run, confirm } = props;
  const path = "agents/" + agent.id + "/skills/";
  const [market, setMarket] = useState(false);
  const [preview, show] = useState<Preview>();
  const [edit, open] = useState<CustomSkill>();
  const tabs = [
    "已管理与已检测 (" + skills.items.length + ")",
    "skills.sh 技能市场",
  ];
  return (
    <>
      <div className="ext-toolbar">
        <Tabs
          tabs={tabs}
          current={tabs[market ? 1 : 0]}
          onChange={(tab) => setMarket(tab === tabs[1])}
        />
        <button
          onClick={() =>
            open({
              id: "",
              scope: "workspace",
              kind: "skill",
              description: "",
              display_name: "",
              enabled: true,
              instructions: "",
            })
          }
        >
          <PenLine />
          手写自定义 Skill
        </button>
      </div>
      {market ? (
        <Marketplace {...props} />
      ) : skills.items.length ? (
        <ExtensionList
          kind="skills"
          headings={["技能名称", "安装状态", "来源 / 规模", "安装路径", "操作"]}
        >
          {skills.items.map((s) => {
            const registered = s.registry_entry;
            const [label, color] = states[s.status];
            const installed = !!s.installed_path;
            return (
              <div key={s.skill_id} className="ext-list-row">
                <div className="ext-identity">
                  <div className="ext-name">
                    <b>{s.name}</b>
                    <Tag>
                      {s.source_type === "skills_sh"
                        ? "skills.sh"
                        : s.source_type === "registry"
                          ? "注册表"
                          : "外部"}
                    </Tag>
                    <code>{s.skill_id}</code>
                    <small title={s.description}>{s.description}</small>
                  </div>
                  <div className="ext-state">
                    <Tag color={color}>
                      {s.status === "installed"
                        ? "已安装到 " + agent.display_name
                        : s.status === "external"
                          ? "本机已有（外部安装）"
                          : label}
                    </Tag>
                    {(s.in_compat_dir || s.is_shared_dir) && (
                      <Tag>共享目录</Tag>
                    )}
                    {s.needs_update && <Tag color="amber">可更新</Tag>}
                  </div>
                </div>
                <div className="ext-info">
                  <div className="ext-meta">
                    {s.source || (registered ? "本地编写" : "本机外部")}
                    <small>{s.files_count} 个文件</small>
                  </div>
                  <code className="ext-path" title={s.installed_path}>
                    {s.installed_path || "—"}
                  </code>
                </div>
                <div className="ext-actions">
                  {skills.supports_skills_install &&
                    (!installed || s.managed_by_twinforge) &&
                    (s.in_library || registered) && (
                      <button
                        disabled={busy}
                        className={installed ? "" : "primary"}
                        onClick={() =>
                          run(async () => {
                            await api(path + "install", "POST", {
                              skill_id: s.skill_id,
                              from:
                                registered && s.source_type === "registry"
                                  ? "registry"
                                  : "library",
                              scope: registered?.scope,
                            });
                            return "已安装到 " + agent.display_name;
                          })
                        }
                      >
                        {installed
                          ? "重新同步"
                          : "安装到 " + agent.display_name}
                      </button>
                    )}
                  <button
                    disabled={busy}
                    onClick={() =>
                      api<Preview>(path + s.skill_id + "/preview")
                        .then(show)
                        .catch(notify)
                    }
                  >
                    预览
                  </button>
                  {installed && (
                    <button
                      className="ghost"
                      disabled={busy}
                      onClick={() =>
                        confirm("卸载技能", uninstallMessage(s), async () => {
                          await api(
                            path +
                              s.skill_id +
                              "?location=" +
                              (s.in_compat_dir ? "compat" : "primary") +
                              (!s.managed_by_twinforge
                                ? "&allow_external=true"
                                : ""),
                            "DELETE",
                          );
                          return "已卸载 " + s.skill_id;
                        })
                      }
                    >
                      卸载
                    </button>
                  )}
                  {registered && (
                    <>
                      <button
                        className="icon ghost"
                        aria-label="编辑技能"
                        title="编辑技能"
                        onClick={() => open(registered)}
                      >
                        <Pencil />
                      </button>
                      <button
                        className="icon ghost"
                        aria-label="删除注册项"
                        title="删除注册项"
                        onClick={() =>
                          confirm(
                            "删除注册项",
                            "删除 " +
                              s.skill_id +
                              " 的注册项？已安装副本和全局下载副本将保留。",
                            async () => {
                              await api(registryPath(registered), "DELETE");
                              return "已删除注册项";
                            },
                          )
                        }
                      >
                        <Trash2 />
                      </button>
                    </>
                  )}
                </div>
              </div>
            );
          })}
        </ExtensionList>
      ) : (
        <Empty>
          <b>尚未发现技能</b>
          <button onClick={() => setMarket(true)}>
            发现 / 安装 skills.sh 技能
          </button>
        </Empty>
      )}
      {preview && (
        <Modal
          title={preview.name + " · SKILL.md"}
          onClose={() => show(undefined)}
        >
          <div className="form ext-preview">
            <small>{preview.files.join(" · ")}</small>
            <pre>{preview.content}</pre>
            {preview.truncated && <small>仅展示前 64 KiB</small>}
          </div>
        </Modal>
      )}
      {edit && (
        <CustomSkillModal
          {...props}
          item={edit}
          onClose={() => {
            open(undefined);
            setMarket(false);
          }}
        />
      )}
    </>
  );
}
