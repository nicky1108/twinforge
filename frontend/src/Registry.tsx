import { useState } from "react";
import { Blocks, Code2, Copy, Pencil, Plus, Trash2 } from "lucide-react";
import {
  api,
  Empty,
  Heading,
  Loading,
  Modal,
  names,
  notify,
  RevProps,
  Select,
  Tabs,
  Tag,
  targets,
  useData,
} from "./ui";
type Entry = {
  id: string;
  scope: string;
  enabled: boolean;
  kind: string;
  transport: string;
  command: string;
  args: string[];
  url: string;
  description: string;
  env_refs: Record<string, string>;
  instructions: string;
};
const empty: Entry = {
  kind: "mcp",
  id: "",
  scope: "workspace",
  enabled: true,
  transport: "stdio",
  command: "",
  args: [],
  url: "",
  description: "",
  env_refs: {},
  instructions: "",
};
const scope: Record<string, string> = {
  workspace: "当前工作区",
  global: "全局",
};
const path = (e: Entry) => "registry/" + e.scope + "/" + e.id;
function Editor({
  item,
  close,
  refresh,
}: {
  item: Entry;
  close: () => void;
  refresh: () => void;
}) {
  const [draft, set] = useState(item);
  const patch = (v: Partial<Entry>) => set({ ...draft, ...v });
  const mcp = draft.kind === "mcp";
  return (
    <Modal title={item.id ? "编辑注册项" : "新增注册项"} onClose={close}>
      <form
        className="form"
        onSubmit={async (e) => {
          e.preventDefault();
          const fields = new FormData(e.currentTarget);
          try {
            const payload = { ...draft };
            if (mcp && draft.transport === "stdio") {
              payload.args = JSON.parse(String(fields.get("args") || "[]"));
              payload.env_refs = JSON.parse(String(fields.get("env") || "{}"));
            }
            await api(
              item.id ? path(item) : "registry",
              item.id ? "PUT" : "POST",
              payload,
            );
            refresh();
            close();
          } catch (e) {
            notify(
              e instanceof SyntaxError
                ? new Error("参数和凭据引用需要合法 JSON")
                : e,
            );
          }
        }}
      >
        {!item.id && (
          <Tabs
            tabs={["MCP Server", "Skill"]}
            current={mcp ? "MCP Server" : "Skill"}
            onChange={(t) =>
              set({ ...empty, kind: t === "Skill" ? "skill" : "mcp" })
            }
          />
        )}
        <div className="pair">
          <label>
            标识
            <input
              required
              disabled={!!item.id}
              value={draft.id}
              onChange={(e) => patch({ id: e.target.value })}
              placeholder={mcp ? "docs-read" : "concise-reply"}
            />
          </label>
          <label>
            作用域
            {item.id ? (
              <input disabled value={scope[draft.scope]} />
            ) : (
              <Select
                label="作用域"
                choices={scope}
                value={draft.scope}
                onChange={(scope) => patch({ scope })}
              />
            )}
          </label>
        </div>
        <label>
          说明
          <input
            value={draft.description}
            onChange={(e) => patch({ description: e.target.value })}
          />
        </label>
        {mcp ? (
          <>
            <label>
              传输方式
              <Select
                label="传输方式"
                value={draft.transport}
                choices={{
                  stdio: "stdio",
                  sse: "SSE",
                  "streamable-http": "Streamable HTTP",
                }}
                onChange={(transport) => patch({ transport })}
              />
            </label>
            {draft.transport === "stdio" ? (
              <>
                <label>
                  启动命令
                  <input
                    required
                    value={draft.command}
                    onChange={(e) => patch({ command: e.target.value })}
                    placeholder="uvx"
                  />
                </label>
                <label>
                  参数数组
                  <input
                    name="args"
                    defaultValue={JSON.stringify(draft.args)}
                    placeholder='["example-server"]'
                  />
                </label>
                <label>
                  凭据引用
                  <input
                    name="env"
                    defaultValue={
                      Object.keys(draft.env_refs).length
                        ? JSON.stringify(draft.env_refs)
                        : ""
                    }
                    placeholder={'{"API_KEY":"${MY_API_KEY}"}'}
                  />
                </label>
              </>
            ) : (
              <label>
                服务地址
                <input
                  required
                  value={draft.url}
                  onChange={(e) => patch({ url: e.target.value })}
                  placeholder="http://127.0.0.1:9000/mcp"
                />
              </label>
            )}
          </>
        ) : (
          <label>
            技能正文
            <textarea
              rows={6}
              value={draft.instructions}
              onChange={(e) => patch({ instructions: e.target.value })}
              placeholder="输入 Markdown 操作规程"
            />
          </label>
        )}
        <p>凭据只填环境变量引用。编译预览不会启动任何外部服务。</p>
        <div className="modal-sticky-actions">
          <button className="primary">保存注册项</button>
        </div>
      </form>
    </Modal>
  );
}

export default function Registry({ rev }: RevProps) {
  const [data, load] = useData<{ items: Entry[] }>("registry", rev);
  const [target, choose] = useState("agy");
  const [preview, compile] = useData<{ files: Record<string, string> }>(
    "registry/projection?target=" + target,
    rev,
  );
  const [edit, set] = useState<Entry>();
  const refresh = () => {
    load();
    compile();
  };
  async function change(item: Entry, remove = false) {
    if (remove && !confirm("确定删除 " + item.id + "？")) return;
    try {
      await api(
        path(item),
        remove ? "DELETE" : "PATCH",
        remove ? undefined : { enabled: !item.enabled },
      );
      refresh();
    } catch (e) {
      notify(e);
    }
  }
  if (!data || !preview) return <Loading />;
  return (
    <>
      <Heading
        title="MCP 与技能"
        subtitle="管理服务与技能声明，预览各 Agent 底座的隔离配置。"
      >
        <button className="primary" onClick={() => set(empty)}>
          <Plus />
          新增注册项
        </button>
      </Heading>
      <div className="pair management">
        <section className="card">
          <header>
            <h2>
              <Blocks />
              注册表
            </h2>
            <Tag>{data.items.length}</Tag>
          </header>
          {!data.items.length ? (
            <Empty>
              <Blocks size={34} />
              <b>注册表为空</b>添加 MCP Server 或 Skill 以生成投影。
            </Empty>
          ) : (
            data.items.map((e) => (
              <div key={path(e)} className="entry">
                <div>
                  <b>{e.id}</b>
                  <small>
                    {e.kind === "mcp" ? "MCP · " + e.transport : "Skill"} ·{" "}
                    {scope[e.scope]}
                  </small>
                </div>
                <button
                  className="toggle"
                  role="switch"
                  aria-label={"启停 " + e.id}
                  aria-checked={e.enabled}
                  onClick={() => change(e)}
                />
                <button
                  className="ghost icon"
                  aria-label="编辑"
                  onClick={() => set(e)}
                >
                  <Pencil />
                </button>
                <button
                  className="ghost icon"
                  aria-label="删除"
                  onClick={() => change(e, true)}
                >
                  <Trash2 />
                </button>
              </div>
            ))
          )}
        </section>
        <section className="card">
          <header>
            <h2>
              <Code2 />
              配置投影
            </h2>
            <Select
              label="目标底座"
              value={target}
              choices={Object.fromEntries(targets.map((t) => [t, names[t]]))}
              onChange={choose}
            />
          </header>
          <div className="form">
            {Object.entries(preview.files).map(([k, v]) => (
              <div className="editor" key={k}>
                <div>
                  {k}
                  <button
                    className="icon ghost"
                    aria-label="复制配置"
                    onClick={() =>
                      navigator.clipboard
                        .writeText(v)
                        .then(() => notify("已复制"))
                        .catch(notify)
                    }
                  >
                    <Copy />
                  </button>
                </div>
                <pre>{v || "暂无启用的技能"}</pre>
              </div>
            ))}
          </div>
        </section>
      </div>
      {edit && (
        <Editor item={edit} close={() => set(undefined)} refresh={refresh} />
      )}
    </>
  );
}
