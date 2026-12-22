import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
} from "react";
import { RefreshCw } from "lucide-react";
import { AgentIcon } from "./AgentIcon";
import {
  AgentItem,
  Modal,
  ModelCatalog,
  ModelOption,
  ModelSlots,
  ModelSource,
  Tag,
  api,
  clock,
  notify,
} from "./ui";

const sources: Record<ModelSource, string> = {
  acp_protocol: "ACP 协议",
  cli_command: "CLI 命令",
  cli_local_cache: "本地缓存",
  ma_openapi_session_modes: "MA Session Modes",
  ma_openapi_agent: "MA Agent 配置",
  mock_demo: "Mock 演示",
  unavailable: "未获取到",
};
const tiers = { flagship: "旗舰", fast: "快速", balanced: "均衡", unknown: "" };
const fields = {
  reply_model: ["消息回复与知识召回模型", "建议选择该 Agent 旗舰模型"],
  graph_model: ["个人图谱梳理模型", "建议选择最快速和便宜的模型"],
};

export function useModelCatalog(agent: AgentItem, initial?: ModelCatalog) {
  const [catalog, setCatalog] = useState(initial);
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState("");
  // A late GET must not replace a more recent handshake or an edited connection.
  const sequence = useRef(0);
  const replace = useCallback((value?: ModelCatalog, note = "") => {
    sequence.current++;
    setCatalog(value);
    setMessage(note);
    setLoading(false);
  }, []);
  const fetchModels = useCallback(
    async (refresh = false) => {
      const id = ++sequence.current;
      setLoading(true);
      try {
        const result = await api<ModelCatalog>(
          "agents/" + agent.id + "/models?refresh=" + refresh,
        );
        if (sequence.current === id) replace(result);
      } catch {
        if (sequence.current === id)
          replace(undefined, "模型列表请求失败，请重新获取或手动输入模型 ID。");
      }
    },
    [agent.id, replace],
  );

  useEffect(() => {
    if (
      !initial &&
      (agent.linked ||
        (agent.status === "detected" && agent.id !== "qwenwork-ma"))
    )
      void fetchModels();
    return () => {
      sequence.current++;
    };
  }, [agent.id, agent.linked, agent.status, initial, fetchModels]);

  return { catalog, loading, message, replace, fetchModels };
}

function ModelField({
  slot,
  models,
  value,
  recommended,
  change,
}: {
  slot: keyof ModelSlots;
  models: ModelOption[];
  value: string;
  recommended?: string | null;
  change: (value: string) => void;
}) {
  const [title, hint] = fields[slot];
  const [manual, setManual] = useState<boolean>();
  const selected = models.find((m) => m.id === value);
  const input = !models.length || (manual ?? (!!value && !selected));
  const id = "agent-" + slot;
  return (
    <div className="model-field">
      <div className="row wrap">
        <label htmlFor={id}>{title}</label>
        {!!models.length && (
          <button
            type="button"
            className="link"
            onClick={() => setManual(!input)}
          >
            {input ? "从列表选择" : "手动输入"}
          </button>
        )}
      </div>
      <small id={id + "-hint"}>{hint}</small>
      {input ? (
        <input
          id={id}
          name={slot}
          aria-describedby={id + "-hint"}
          maxLength={120}
          spellCheck={false}
          autoComplete="off"
          placeholder="输入模型 ID，留空使用默认模型"
          value={value}
          onChange={(e) => change(e.target.value)}
        />
      ) : (
        <select
          id={id}
          name={slot}
          aria-describedby={id + "-hint"}
          value={value}
          onChange={(e) => {
            change(e.target.value);
            setManual(undefined);
          }}
        >
          {value && !selected && (
            <option value={value} disabled>
              当前为手动值，点选后替换
            </option>
          )}
          <option value="">使用底座默认模型</option>
          {models.map((m) => (
            <option key={m.id} value={m.id} title={m.description}>
              {[
                m.label,
                m.label !== m.id && m.id,
                m.id === recommended
                  ? "推荐"
                  : m.tier_hint && tiers[m.tier_hint],
              ]
                .filter(Boolean)
                .join(" · ")}
            </option>
          ))}
        </select>
      )}
      {!input && selected?.description && <small>{selected.description}</small>}
    </div>
  );
}

export function DualModelFields({
  state,
  value,
  onChange,
  onRefresh,
  checking = false,
}: {
  state: ReturnType<typeof useModelCatalog>;
  value: ModelSlots;
  onChange: (v: ModelSlots) => void;
  onRefresh: () => void;
  checking?: boolean;
}) {
  const { catalog, message } = state;
  const loading = state.loading || checking;
  const models = catalog?.available_models || [];
  const source = catalog?.model_list_source;
  return (
    <section className="dual-fields" aria-label="双模型选择">
      <div className="row wrap model-tools">
        <strong>双模型选择</strong>
        <button type="button" onClick={onRefresh} disabled={loading}>
          <RefreshCw className={loading ? "spin" : ""} />
          重新获取模型列表
        </button>
      </div>
      <div className="row wrap catalog-status" role="status" aria-live="polite">
        <Tag color={loading ? "blue" : models.length ? "teal" : "amber"}>
          {loading ? "加载中…" : source ? sources[source] : "待获取"}
        </Tag>
        {!loading && catalog && (
          <small>
            {models.length
              ? "已获取 " + models.length + " 个模型"
              : catalog.model_list_status === "error"
                ? "获取失败"
                : "暂无可选模型"}
            {" · "}
            {clock(catalog.fetched_at)}
            {catalog.cached ? " · 缓存" : ""}
          </small>
        )}
      </div>
      {!loading && !models.length && (
        <div className="host-note">
          {message ||
            catalog?.model_list_message ||
            "填写连接参数并测试后可查看模型列表，也可直接输入模型 ID。"}
        </div>
      )}
      {(["reply_model", "graph_model"] as const).map((slot) => (
        <ModelField
          key={slot}
          slot={slot}
          models={models}
          value={value[slot]}
          recommended={
            catalog?.[
              slot === "reply_model"
                ? "recommended_reply_model"
                : "recommended_graph_model"
            ]
          }
          change={(v) => onChange({ ...value, [slot]: v })}
        />
      ))}
    </section>
  );
}

export type ModelEditor = { agent: AgentItem; initial?: ModelCatalog };

export function DualModelModal({
  agent,
  initial,
  onClose,
  onSaved,
}: ModelEditor & {
  onClose: () => void;
  onSaved: () => void;
}) {
  const state = useModelCatalog(agent, initial);
  const [value, setValue] = useState<ModelSlots>({
    reply_model: agent.reply_model || initial?.recommended_reply_model || "",
    graph_model: agent.graph_model || initial?.recommended_graph_model || "",
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function save(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const response = await api<{ synced_to_runtime: boolean }>(
        "agents/" + agent.id + "/models",
        "PATCH",
        {
          reply_model: value.reply_model.trim(),
          graph_model: value.graph_model.trim(),
        },
      );
      notify(
        response.synced_to_runtime
          ? "双模型配置已保存并立即同步到运行态"
          : "双模型配置已保存，下次启动生效",
      );
      onSaved();
    } catch (e) {
      setError(e instanceof Error ? e.message : "配置保存失败，请重试。");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      title={"配置双模型 · " + agent.display_name}
      icon={<AgentIcon agentId={agent.id} />}
      onClose={() => {
        if (!busy) onClose();
      }}
    >
      <form className="form link-agent models-only" onSubmit={save}>
        <fieldset disabled={busy}>
          <p>
            {initial && initial.available_models.length
              ? "已按本次获取的模型列表预选，确认保存后生效。"
              : "运行中的 Agent 无需停机，下次请求即使用新配置。留空使用底座默认模型。"}
          </p>
          <DualModelFields
            state={state}
            value={value}
            onChange={setValue}
            onRefresh={() => state.fetchModels(true)}
          />
          {error && (
            <div className="host-note failure" role="alert">
              {error}
            </div>
          )}
          <div className="row wrap host-actions modal-sticky-actions">
            <button type="button" onClick={onClose}>
              取消
            </button>
            <button type="submit" className="primary">
              {busy ? "保存中…" : "保存双模型"}
            </button>
          </div>
        </fieldset>
      </form>
    </Modal>
  );
}
