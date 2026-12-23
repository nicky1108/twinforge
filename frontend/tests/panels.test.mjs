import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { after, test } from "node:test";
import { Children, createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

// Exercise the same TSX components as the bundle without a browser or network.
const vite = await createServer({
  configFile: false,
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  esbuild: { jsx: "automatic" },
  optimizeDeps: { noDiscovery: true },
});
after(() => vite.close());
const { default: CLIConnectorCard } = await vite.ssrLoadModule(
  "/src/CLIConnectorCard.tsx",
);
const { default: VaultPanel } = await vite.ssrLoadModule(
  "/src/graph/VaultPanel.tsx",
);

const { default: LiveSpacesCard, LiveSearchResults } = await vite.ssrLoadModule(
  "/src/LiveSpacesCard.tsx",
);
const { default: EnterpriseContextCard, ECHealth } = await vite.ssrLoadModule(
  "/src/EnterpriseContextCard.tsx",
);

const { ImageComposer, MediaSummary, checkImages, imageInput } = await vite.ssrLoadModule(
  "/src/ImageAttachments.tsx",
);
const { reasons } = await vite.ssrLoadModule("/src/Dashboard.tsx");
const { SimulatorPanel, SimulatorDecision, SimulatorScenarios, FilterScenarios, MaterialChoices } = await vite.ssrLoadModule("/src/Simulator.tsx");
const { ConnectorCard, ConnectorsPanel, getConnectorStatus, channelTypeLabel } =
  await vite.ssrLoadModule("/src/Connectors.tsx");
const { ConnectorIcon } = await vite.ssrLoadModule("/src/ConnectorIcon.tsx");
const { ConnectorConfigModal } = await vite.ssrLoadModule("/src/ConnectorConfigModal.tsx");

const { default: ConnectorRuleCard, filterPatch, filterSummary, splitFilterList } = await vite.ssrLoadModule("/src/ConnectorRuleCard.tsx");
const { HabitsPanel, LedgerPanel } = await vite.ssrLoadModule("/src/Graph.tsx");

const { GraphHeading } = await vite.ssrLoadModule("/src/Graph.tsx");
const { ECPortal } = await vite.ssrLoadModule("/src/EnterpriseContextCard.tsx");
const { ECEditor } = await vite.ssrLoadModule(
  "/src/graph/EnterpriseGraphPanel.tsx",
);
const { ECJsonForm, ECJsonInput, ECConnectorForm, importedFields, initDraft, payload } =
  await vite.ssrLoadModule("/src/graph/ECConnectorForm.tsx");

const { Pagination } = await vite.ssrLoadModule("/src/Pagination.tsx");
const { Overview, AuditRows, TraceModal, TraceRule, TraceContextSummary } =
  await vite.ssrLoadModule("/src/Dashboard.tsx");
const { AgentPanel, LinkAgentModal } = await vite.ssrLoadModule("/src/Agents.tsx");
const { AgentIcon } = await vite.ssrLoadModule("/src/AgentIcon.tsx");
const { DualModelModal } = await vite.ssrLoadModule("/src/DualModels.tsx");
const { KnowledgeTabs } = await vite.ssrLoadModule("/src/Knowledge.tsx");
const { parseHash, protocolLabel, targets } = await vite.ssrLoadModule("/src/ui.tsx");

const ecConfig = {
  server_name: "ec-oauth",
  server_url: "",
  transport: "streamable_http",
  auth_type: "oauth",
  api_key_header: "Authorization",
  headers: [],
  allowed_tools: [],
  denied_tools: ["personal_context_search"],
  allowed_mcp_servers: ["ec-oauth"],
  denied_mcp_servers: ["contextui"],
  preferred_tool: "context_graph_ask",
  max_calls_per_reply: 2,
  pass_server_in_acp_session: true,
  require_nested_payload_query: true,
  enabled: false,
};
const legacyAuth = /\bagy\b|antigravity|mcp_oauth_tokens|本机目录|托管|复制启动命令|向 ACP 会话传入服务地址/i;
const ecStatus = {
  ...ecConfig,
  connection_state: "not_configured",
  server_url_configured: false,
  warnings: [],
  oauth: {
    state: "not_configured",
    scopes: [],
    managed_by: "twinforge",
  },
};

const { openOAuth, watchOAuth, clearOAuth } = await vite.ssrLoadModule("/src/graph/useECOAuth.ts");

function cli(overrides) {
  const status = {
    platform: "dingtalk",
    binary: "dws",
    profiles: [],
    auth_identities: [],
    install_log_tail: [],
    connection_status: "disconnected",
    ...overrides,
  };
  return renderToStaticMarkup(
    createElement(CLIConnectorCard, {
      status,
      connector: { binding: { routable: false }, config: { enabled: false } },
      refresh() {},
    }),
  );
}

function graph(status, sample = false) {
  const config = {
    vault_path: "~/vault",
    is_sample_graph: sample,
    writable: !sample,
    auto_curate_on_agent_start: true,
    curation: { written_files: [], warnings: [], ...status },
  };
  return renderToStaticMarkup(
    createElement(VaultPanel, { config, refresh() {} }),
  );
}

test("安装、滚动日志、登录命令和高级配置", () => {
  assert.match(cli({}), /下载并安装 CLI/);
  assert.match(
    cli({ install_status: "installing", install_log_tail: ["安装进度"] }),
    /正在安装.*安装日志.*安装进度/,
  );
  const markup = cli({
    platform: "feishu",
    binary: "lark-cli",
    installed: true,
    auth_status: "needs_auth",
    auth_command: "lark-cli auth login",
  });
  assert.match(
    markup,
    /lark-cli auth login.*复制授权命令.*刷新登录态.*Webhook \/ WS/,
  );
  assert.match(
    markup,
    /<button[^>]*disabled=""[^>]*>[^<]*<svg[^>]*lucide-plug-zap/,
  );
});

test("多个活跃 Profile 未指定当前账号时必须先选择", () => {
  const profiles = ["one", "two"].map((profile) => ({
    profile,
    status: "active",
  }));
  const props = {
    installed: true,
    profiles,
    auth_status: "authenticated",
    version: "1.2.3",
    binary_path: "~/.local/bin/dws",
  };
  const choose = cli(props);
  assert.match(choose, /v1.2.3.*\.local\/bin\/dws.*选择钉钉 Profile/);
  assert.doesNotMatch(choose, /value="(one|two)" selected/);
  assert.match(choose, /<button class="primary" disabled=""/);
  const listening = cli({
    ...props,
    selected_profile: "two",
    connection_status: "connected",
    events_received: 9,
    pid: 123,
  });
  assert.match(
    listening,
    /已连接监听.*已接收 9 条事件.*PID 123.*断开连接.*立即绑定/,
  );
});

test("只读目录与梳理中禁用重复触发，完成后显示模型和文件清单", () => {
  const sample = graph({ status: "skipped_readonly" }, true);
  assert.match(
    sample,
    /内置示例 · 只读.*选择目录.*切换目录.*Agent 启动后自动梳理并落盘/,
  );
  for (const html of [sample, graph({ status: "running" })]) {
    assert.match(html, /class="curate-now" disabled=""/);
  }
  assert.match(
    graph({
      status: "completed",
      run_id: "test",
      model_used: "demo",
      model_slot: "graph_model",
      written_files: ["graph/auto-insights.md"],
    }),
    /已完成.*落盘 1 个文件.*demo · graph_model.*graph\/auto-insights.md/,
  );
});

function render(Component, props) {
  return renderToStaticMarkup(createElement(Component, props));
}

test("钉钉知识库空态、账号继承、披露范围和空间操作", () => {
  const empty = render(LiveSpacesCard, {
    data: { items: [], dws_installed: false },
  });
  assert.match(empty, /新增空间.*未检测到 dws.*尚未添加知识库空间/);
  assert.match(empty, /询时试搜.*验证业务触发判定.*读取正文摘要/);
  const space = {
    id: "example",
    name: "示例空间",
    workspace_url: "https://example.org/wiki",
    enabled: true,
    topic_keywords: ["演示关键词"],
    disclosure_scope: "workspace_internal",
    max_docs: 5,
    max_read: 2,
    search_timeout_sec: 8,
    read_timeout_sec: 8,
    cli_profile: null,
  };
  const data = {
    items: [
      space,
      {
        ...space,
        id: "another",
        name: "另一空间",
        enabled: false,
        cli_profile: "sample",
      },
    ],
    dws_installed: true,
    default_cli_profile: "demo",
  };
  const html = render(LiveSpacesCard, { data });
  assert.match(html, /已启用 1 \/ 2.*默认 DWS Profile · demo/);
  assert.match(
    html,
    /示例空间.*工作区内部.*https:\/\/example\.org\/wiki.*演示关键词.*搜 5 \/ 读 2 · 8s.*继承默认 Profile/,
  );
  assert.match(html, /停用<\/button>.*编辑.*删除空间 示例空间/);
  assert.match(html, /另一空间.*覆盖 Profile · sample.*启用<\/button>/);
});

test("询时试搜展示改写、可打开链接、摘要、降级与敏感拦截", () => {
  const item = {
    title: "测试文档",
    url: "https://alidocs.dingtalk.com/i/nodes/example",
    space_name: "示例",
    excerpt: "示例摘要",
  };
  const result = {
    items: [item],
    rewritten_query: "连锁 案例",
    latency_ms: 42,
    space_errors: [{ space_id: "other", message: "检索超时" }],
  };
  const markup = render(LiveSearchResults, { result });
  assert.match(markup, /改写词.*连锁 案例.*other · 检索超时/);
  assert.match(
    markup,
    /href="https:\/\/alidocs.dingtalk.com\/i\/nodes\/example" target="_blank" rel="noopener noreferrer".*测试文档.*示例摘要/,
  );
  const blocked = render(LiveSearchResults, {
    result: { ...result, blocked_reason: "SENSITIVE_HR_TOPIC" },
  });
  assert.match(blocked, /role="alert".*敏感人事话题.*已拦截检索/);
  assert.doesNotMatch(blocked, /测试文档|示例摘要/);
});

test("知识源页显示本工作区授权和代回策略，不回显凭据", () => {
  const config = {
    ...ecConfig,
    allowed_mcp_servers: ["ec-oauth", "other"],
    max_calls_per_reply: 3,
    custom_guidance: "示例引导",
  };
  const hidden = randomUUID();
  for (const [key, label] of [
    ["disabled", "已停用"],
    ["not_configured", "未配置"],
    ["ready", "已就绪"],
    ["needs_reauth", "需重新授权"],
  ]) {
    const status = {
      ...ecStatus,
      status: key,
      active_agent_id: "agy",
      active_agent_protocol: "acp",
      ec_supported_by_active_agent: true,
      oauth: {
        ...ecStatus.oauth,
        state: key === "ready" ? "authorized" : "expired",
        has_token: true,
        expires_at: "2030-01-02T03:04:05+08:00",
        access_token: hidden,
        refresh_token: hidden,
        client_secret: hidden,
      },
    };
    const html = render(EnterpriseContextCard, {
      config: { ...config, enabled: key !== "disabled" },
      status,
    });
    assert.ok(html.includes(label) && !html.includes(hidden));
    assert.match(html, /2030-01-02 03:04:05.*重新授权.*清除授权.*刷新状态.*运行中/);
    assert.match(html, /context_graph_ask.*ec-oauth, other.*每次代回调用上限.*value="3"/);
    assert.match(html, /payload.query.*示例引导.*保存配置/);
    assert.doesNotMatch(html, legacyAuth);
    assert.match(html, /href="https:\/\/ec\.dingtalk\.com" target="_blank" rel="noopener noreferrer"/);
  }
});

test("模拟器可选多图，纯图片启用发送，空消息、超限和 SVG 受限", () => {
  const props = { busy: false, group: false, send: async () => true };
  const empty = render(ImageComposer, props);
  assert.match(empty, /type="file".*image\/png.*multiple=""[\s\S]*添加图片/);
  assert.match(empty, /button disabled="" class="primary"/);
  const file = { type: "image/png", size: 2048 };
  const preview = render(ImageComposer, { ...props, initialFiles: [file] });
  assert.match(preview, /image-preview.*2 KB.*移除图片 1/);
  assert.match(preview, /<button class="primary">/);
  assert.doesNotThrow(() => checkImages([file]));
  assert.throws(() => checkImages(Array(5).fill(file)), /最多/);
  assert.throws(() => checkImages([{ ...file, size: 6 * 1024 ** 2 }]), /5 MB/);
  assert.throws(() => checkImages([{ ...file, type: "image/svg+xml" }]), /请选择/);
});

test("模拟器仅在 MIME 为空时根据 HEIC 和 HEIF 扩展名补全上传类型", async () => {
  const previous = globalThis.FileReader;
  globalThis.FileReader = class {
    async readAsDataURL(blob) {
      const bytes = Buffer.from(await blob.arrayBuffer());
      this.result = `data:${blob.type};base64,${bytes.toString("base64")}`;
      this.onload();
    }
  };
  try {
    const bytes = Buffer.alloc(36);
    bytes.writeUInt32BE(16, 0);
    bytes.write("ftypheic", 4);
    bytes.writeUInt32BE(20, 16);
    bytes.write("ispe", 20);
    bytes.writeUInt32BE(1, 28);
    bytes.writeUInt32BE(1, 32);
    for (const ext of ["HEIC", "heif"]) {
      const file = new File([bytes], "sample." + ext);
      assert.doesNotThrow(() => checkImages([file]));
      const mime = "image/" + ext.toLowerCase();
      assert.deepEqual(await imageInput(file), {
        mime_type: mime,
        data_base64: `data:${mime};base64,${bytes.toString("base64")}`,
      });
    }
    assert.throws(() => checkImages([new File([bytes], "other.png")]), /请选择/);
    const wrong = new File([bytes], "other.heic", { type: "image/svg+xml" });
    assert.throws(() => checkImages([wrong]), /请选择/);
  } finally {
    if (previous === undefined) delete globalThis.FileReader;
    else globalThis.FileReader = previous;
  }
});

test("审计图片摘要只展示元信息与降级原因", () => {
  const html = render(MediaSummary, { json: JSON.stringify({
    items: [{ mime_type: "image/png", width: 8, height: 8, size_bytes: 500,
      status: "ready", data_base64: "private-data", media_ref: "private-ref" }],
  }) });
  assert.match(html, /1 张图片.*image\/png.*1 KB.*8×8.*已就绪/);
  assert.doesNotMatch(html, /base64|private-/);
  assert.equal(render(MediaSummary, { json: "invalid" }), "");
  assert.match(reasons.MEDIA_PARTIAL, /部分图片/);
  assert.match(reasons.MEDIA_DEGRADED, /图片未能读取/);
});


const defaultFilter = {
  filter_bots_and_digital_employees: true,
  filter_system_and_functional_messages: true,
  filter_assistant_accounts: true,
  assistant_keywords: ["助手", "bot"],
  ignored_sender_keywords: [],
  ignored_message_types: [],
  ignored_text_patterns: [],
  allowed_senders: [],
};

function ruleCardProps(policy) {
  return {
    connector: {
      id: "feishu",
      config: { enabled: true },
      capabilities: { supports_read_receipt_event: false, takeover_detection_note: "不支持已读回执，按本人回复接管" },
      binding: { agent_id: "agy", routable: true, agent_protocol:"acp" },
      active_pauses_count: 1,
      reply_policy: {
        message_filter: structuredClone(defaultFilter),
        default_message_filter: structuredClone(defaultFilter),
        silence_seconds: 15,
        pause_on_owner_takeover: true,
        takeover_pause_seconds: 300,
        takeover_detection_mode:"owner_read",
        reply_badge_enabled: true,
        reply_badge_text: "[AI分身代回]",
        default_badge_text: "[AI分身代回]",
        ...policy,
      }
    },
    agents: [{ id: "agy", linked:true, status:"running", display_name:"agy" }, {id:"mock", linked:true, status:"linked_stopped", display_name:"Mock"}],
    editor: {busy:false}, refresh() {},
  };
}

test("回复标签开关、文案、空值校验及消息预览", () => {
  const badge = (enabled, text) => render(ConnectorRuleCard, ruleCardProps({
    reply_badge_enabled: enabled,
    reply_badge_text: text,
  }));
  const shown = badge(true, "[AI分身代回]");
  assert.match(shown, /已显示.*aria-checked="true".*自定义标签文案.*\[AI分身代回\] 收到，我看完同步你。/);
  assert.match(shown, /保存规则.*恢复默认/);
  assert.match(shown, /飞书归属 Agent.*agy · 运行中.*Mock · 已停止.*解绑.*可路由.*解除暂停/);
  assert.match(shown, /静默时长.*15s.*本人接管后暂停回复.*暂停时长.*本人回复.*本人已读.*不支持已读回执/);
  assert.doesNotMatch(shown, /multiple=|orchestration/);
  assert.match(badge(true, "【合成示例】"), /【合成示例】 收到，我看完同步你。/);
  const hidden = badge(false, "【合成示例】");
  assert.match(hidden, /已隐藏.*aria-checked="false".*不拼接标签/);
  assert.doesNotMatch(hidden, /【合成示例】 收到/);
  assert.match(badge(true, "  "), /开启时文案不能为空/);
});

test("暂停时长清空重填或输入小数时保持已保存值对应的单位", () => {
  function controls({ props }) {
    return props ? [props, ...Children.toArray(props.children).flatMap(controls)] : [];
  }
  function edit(seconds, ...values) {
    const props = ruleCardProps({ takeover_pause_seconds: seconds });
    const states = [];
    // 在同一次服务端渲染中触发 onChange，让 React 保留每次输入后的草稿。
    render(function EditingCard() {
      const card = ConnectorRuleCard(props);
      const fields = controls(card);
      const input = fields.find((p) => p.id === "feishu-pause");
      const unit = fields.find((p) => p["aria-label"] === "暂停时长单位");
      states.push([input.value, unit.value]);
      if (values.length) input.onChange({ target: { value: values.shift() } });
      return card;
    });
    return states;
  }
  assert.deepEqual(edit(45, "", "10"), [[45, 1], ["", 1], [10, 1]]);
  assert.deepEqual(edit(300, "1.5"), [[5, 60], [1.5, 60]]);
  assert.deepEqual(edit(0, "1.5"), [["", 60], [1.5, 60]]);
});

function channel(id, overrides = {}) {
  const { connector } = ruleCardProps();
  const ding = id === "dingtalk";
  return {
    ...connector,
    id,
    available: ding,
    config: { enabled: true, mode: "cli", marker: "sample-mode" },
    binding: { ...connector.binding, agent_name: "agy", agent_status: "running" },
    takeover_runtime: {
      effective_mode: ding ? "owner_read_polling_fallback" : "owner_reply_degraded",
      note: connector.capabilities.takeover_detection_note,
    },
    cli: ["dingtalk", "feishu"].includes(id) ? {
      platform: id,
      binary: ding ? "dws" : "lark-cli",
      version: "1.2.3",
      installed: true,
      install_status: "installed",
      install_log_tail: [],
      auth_status: ding ? "authenticated" : "needs_auth",
      auth_command: ding ? "dws auth login" : "lark-cli auth login",
      auth_identities: ding ? [] : ["bot"],
      connection_status: ding ? "connected" : "disconnected",
      profiles: ding ? [{ profile: "demo", status: "active" }] : [],
      selected_profile: ding ? "demo" : null,
      events_received: 9,
      pid: 123,
    } : null,
    ...overrides,
  };
}

test("五款 IM 图标的本地矢量几何不同，未知渠道安全回退", () => {
  const paths = new Set();
  for (const connectorId of ["dingtalk", "feishu", "wecom", "simulator", "generic"]) {
    const html = render(ConnectorIcon, { connectorId });
    assert.ok(html.includes(`data-connector-icon="${connectorId}"`));
    assert.match(html, /aria-hidden="true".*<svg viewBox="0 0 40 40" focusable="false"/);
    assert.doesNotMatch(html, /https?:|\/\/|<img|<image|(?:href|src)=|url\((?!#)/i);
    const shape = [...html.matchAll(/<path [^>]*\bd="([^"]+)"/g)].map(([, d]) => d).join(" ");
    assert.ok(shape && !paths.has(shape), connectorId);
    paths.add(shape);
  }
  const fallback = render(ConnectorIcon, { connectorId: "generic" });
  for (const connectorId of ["", "__proto__", "constructor", "unknown"])
    assert.equal(render(ConnectorIcon, { connectorId }), fallback);
  assert.ok(!targets.includes("wecom"));
});

test("IM 卡片只呈现真实渠道和三行摘要，排序、路由与暂停数独立于模拟器", () => {
  const feishu = channel("feishu", {
    binding: { agent_id: null, routable: false },
    reply_policy: ruleCardProps({ reply_badge_enabled: false, pause_on_owner_takeover: false }).connector.reply_policy,
  });
  const html = render(ConnectorsPanel, {
    ...ruleCardProps(), rev: 0,
    connectors: [channel("simulator", { active_pauses_count: 12 }), feishu, channel("dingtalk")],
  });
  assert.match(html, /重新检测.*IM 渠道 \(2\).*1 个可路由.*2 个会话暂停中.*class="connector-grid"/);
  assert.doesNotMatch(html, /本地模拟器|simulator|下载并安装 CLI|一键连接并监听消息|静默时长（秒）|保存规则|<select|<input|role="button"/);
  const cards = [...html.matchAll(/<section class="card connector-card[^>]*>.*?<\/section>/g)].map(([card]) => card);
  assert.equal(cards.length, 2);
  for (const card of cards) {
    assert.equal(card.match(/<button/g).length, 1);
    assert.match(card, /connector-binding.*connector-rules-summary.*静默 \/ 标签.*15s.*接管暂停.*消息过滤.*机器人\/通知\/助手.*connector-footer.*配置<\/button>/);
    assert.equal(card.match(/<dt>/g).length, 3);
  }
  assert.match(cards[0], /data-connector-icon="dingtalk".*钉钉.*官方 CLI · dws · v1.2.3.*已连接监听/);
  assert.match(cards[0], /data-agent-icon="agy".*ACP.*可路由.*已接收 9 条事件.*15s · \[AI分身代回\].*5 分钟 · 已读辅助检测/);
  assert.match(cards[1], /data-connector-icon="feishu".*飞书.*官方 CLI · lark-cli.*需本机授权.*未绑定 Agent.*暂不自动代回/);
  assert.match(cards[1], /标签已关闭.*仅取消当前批次 · 按本人回复（已读不可用）/);
});

test("渠道状态按安装、监听、认证和可用性确定，Webhook 与通用 IM 有独立说明", () => {
  const connector = channel("dingtalk", { available: false });
  for (const [overrides, label, color, attention = true, connected = false] of [
    [{ install_status: "installing", installed: false }, "安装中", "purple", false],
    [{ installed: false }, "未安装 CLI", ""],
    [{ auth_status: "needs_auth" }, "需本机授权", "amber"],
    [{ auth_status: "expired" }, "需本机授权", "amber"],
    [{ auth_status: "authenticated" }, "已授权 · 未连接", "blue"],
    [{ auth_status: "error" }, "检测异常", "red"],
    [{ connection_status: "connected", auth_status: "expired" }, "已连接监听", "green", false, true],
    [{ connection_status: "connecting" }, "连接中", "purple", false],
    [{ connection_status: "reconnecting" }, "重连中", "orange"],
    [{ connection_status: "error", auth_status: "expired" }, "连接异常", "red"],
    [{ auth_status: "uninstalled" }, "未连接", ""],
  ]) {
    const cli = { ...connector.cli, connection_status: "disconnected", ...overrides };
    const result = getConnectorStatus({ ...connector, cli });
    assert.deepEqual([result.label, result.color, !!result.needsAttention, !!result.dot, !!result.connected],
      [label, color, attention, connected, connected], label);
  }
  const webhook = { ...connector, cli: { ...connector.cli, installed: false, connection_status: "disconnected" }, available: true, config: { mode: "webhook" } };
  assert.equal(channelTypeLabel(webhook), "Webhook / CLI · dws");
  assert.equal(getConnectorStatus(webhook).label, "已就绪");
  const generic = channel("wecom", { config: { enabled: true, mode: "WS" } });
  assert.equal(channelTypeLabel(generic), "WS");
  assert.equal(getConnectorStatus(generic).label, "待连接");
  assert.equal(getConnectorStatus({ ...generic, available: true }).label, "已就绪");
  assert.equal(getConnectorStatus({ ...generic, config: {} }).label, "未启用");
  assert.equal(channelTypeLabel({ ...generic, config: {} }), "IM 渠道");
  assert.match(render(ConnectorCard, { connector: generic }), /企业微信.*WS.*待连接/);
});

test("整卡与配置按钮各只打开一次，异常和未运行的绑定引导配置", () => {
  const opened = [];
  const connector = channel("dingtalk", {
    binding: { agent_id: "mock", agent_status: "error", routable: false },
  });
  const props = { connector, onOpen: (id) => opened.push(id) };
  const card = ConnectorCard(props);
  const event = (interactive) => ({
    target: { closest: () => interactive },
    currentTarget: { querySelector: () => null },
  });
  card.props.onClick(event(false));
  card.props.onClick(event(true));
  assert.deepEqual(opened, ["dingtalk"]);
  const footer = Children.toArray(card.props.children).at(-1);
  Children.toArray(footer.props.children).find((child) => child.type === "button").props.onClick();
  assert.deepEqual(opened, ["dingtalk", "dingtalk"]);
  assert.match(render(ConnectorCard, props), /Agent 异常.*已监听但未路由.*class="primary"/);
  connector.binding.agent_status = "linked_stopped";
  connector.cli.last_error = "示例连接错误";
  assert.match(render(ConnectorCard, props), /Agent 未启动.*已接收 9 条事件.*connector-card-error.*示例连接错误/);
});

test("IM 配置弹窗同时支持 CLI 与独立规则，高级配置唯一，同屏渐变互不覆盖", () => {
  for (const [id, name] of [["dingtalk", "钉钉"], ["feishu", "飞书"]]) {
    const connector = channel(id);
    const props = { ...ruleCardProps(), connector, onClose() {} };
    const dialog = render(ConnectorConfigModal, props);
    assert.match(dialog, /<dialog [^>]*aria-modal="true"/);
    assert.ok(dialog.includes(`aria-label="配置 · ${name}"`));
    assert.ok(dialog.includes(`data-connector-icon="${id}"`));
    assert.match(dialog, /modal-head.*官方 CLI 连接与认证.*重新检测/);
    assert.match(dialog, id === "dingtalk"
      ? /钉钉 Profile.*demo.*已接收 9 条事件.*PID 123.*断开连接/
      : /待授权.*bot.*复制授权命令.*刷新登录态.*一键连接并监听消息/);
    assert.ok(dialog.includes(`id="owner-${id}"`));
    assert.match(dialog, /归属 Agent（1:1 绑定）.*解绑.*解除暂停.*独立回复规则.*静默时长.*暂停时长单位.*接管判断方式.*本人已读/);
    assert.match(dialog, /AI 分身标签.*识别历史标签.*消息预览.*modal-sticky-actions.*保存规则.*恢复默认/s);
    assert.equal(dialog.match(/高级配置/g).length, 1);
    assert.equal(dialog.match(/sample-mode/g).length, 1);
    assert.doesNotMatch(dialog, /查看通道配置|class="card (cli-card|connector-rule-card)"/);
    const combined = renderToStaticMarkup(createElement("div", null,
      createElement(ConnectorCard, { connector }),
      createElement(ConnectorConfigModal, props),
    ));
    const paints = [...combined.matchAll(/<linearGradient id="([^"]+)"/g)].map(([, value]) => value);
    assert.ok(paints.length >= 2);
    assert.equal(new Set(paints).size, paints.length);
    assert.deepEqual([...combined.matchAll(/url\(#([^)]+)\)/g)].map(([, value]) => value), paints);
  }
});

test("模拟器配置弹窗独立绑定、保存和恢复规则，不展示 CLI", () => {
  const html = render(ConnectorConfigModal, { ...ruleCardProps(), connector: channel("simulator") });
  assert.match(html, /aria-label="规则配置 · 本地模拟器".*data-connector-icon="simulator"/);
  assert.match(html, /id="rules-simulator".*id="owner-simulator".*解除暂停.*独立回复规则.*simulator-pause.*AI 分身标签.*保存规则.*恢复默认/s);
  assert.doesNotMatch(html, /官方 CLI|cli-embedded|Webhook|安装日志|刷新登录态/);
});

test("独立模拟器首屏有规则摘要、对话和场景，按当前会话显示接管倒计时及追踪入口", () => {
  const simulator = channel("simulator", { active_pauses_count: 0 });
  const history = {
    items: [{ seq: 7, time: 1, role: "inbound", text: "合成消息", trace_id: "demo",
      decision_summary: { action: "no_reply", reason_code: "NO_REPLY_CONTEXT_CLOSED" } }],
    total: 42, now_ms: 10000, pending: null, takeover_pause: null,
  };
  const panel = () => render(SimulatorPanel, { ...ruleCardProps(), simulator, history });
  const html = panel();
  assert.match(html, /消息模拟器.*规则配置.*sim-status-bar.*归属 · agy · ACP · 运行中.*静默 15 秒.*接管暂停 5 分钟.*标签 · \[AI分身代回\]/);
  assert.match(html, /模拟会话.*单聊.*群聊 @.*清空会话.*加载更早消息.*合成消息.*查看追踪.*添加图片.*发送/);
  assert.match(html, /铺垫本人前文.*加入本人前文.*简短确认.*含新提问.*静默窗口.*调整模拟器规则.*模拟本人回复.*模拟本人已读.*撤回/);
  assert.doesNotMatch(html, /静默时长（秒）|保存规则|owner-simulator|高级配置|<dialog/);
  history.takeover_pause = { trigger_mode: "owner_read", pause_until_ms: 21500 };
  assert.match(panel(), /本人已读 · 暂停中（12s）.*takeover-pause-banner.*本人已读 · 接管暂停中.*剩余 12 秒.*解除暂停/);
  history.takeover_pause = null;
  simulator.binding.routable = false;
  simulator.active_pauses_count = 2;
  assert.match(panel(), /归属 · agy · 未启动.*href="#agents".*前往启动.*2 个会话暂停中/);
  simulator.binding.agent_id = null;
  simulator.reply_policy.reply_badge_enabled = false;
  assert.match(panel(), /未绑定 Agent · 暂停代回.*立即绑定.*AI 标签已关闭/);
});

test("沟通风格、来源说明和空态指引", () => {
  const habits = ["expression", "pace", "decision", "focus"].map((key, i) => ({
    key,
    title: ["表达风格", "工作节奏", "决策偏好", "关注焦点"][i],
    source_label: "配置的风格文件",
    text: "样例偏好",
    full_text: "完整的风格内容",
  }));
  const markup = render(HabitsPanel, { habits });
  assert.match(markup, /来自配置的风格文件.*表达风格.*完整的风格内容.*全文.*工作节奏.*决策偏好.*关注焦点/);
  assert.match(render(HabitsPanel, {
    habits: habits.map((c) => ({ ...c, is_empty: true })),
  }), /未配置风格来源.*尚未读取到沟通风格.*profile\/style.md.*中心人物页/);
});

test("事项分桶、无实体的只读条目、不可用提示与空态", () => {
  const ledger = { todo: [], watch: [], done: [], updated_at: "" };
  assert.match(render(LedgerPanel, { ledger }), /暂无工作事项.*复选框.*近期消息提炼/);
  ledger.todo.push({ id: "local", title: "合成待办", summary: "确认样本",
    entity_id: "", source_label: "近期消息 · 模拟器", clickable: false, updated_at: "2026-01-01" });
  const markup = render(LedgerPanel, { ledger, meta: { sources: [
    { source: "recent_messages", label: "近期消息", count: 1 },
    { source: "external_ledger", label: "外部台账", warning: "不可用" },
  ] } });
  assert.match(markup, /近期消息 1.*外部台账不可用.*我要处理的.*<span>1<\/span>.*合成待办.*近期消息 · 模拟器.*确认样本/);
});

test("中心人物和三个外部来源的只读配置", () => {
  const markup = graph({ status: "idle" });
  assert.match(markup, /中心人物与外部只读数据源.*仅本机只读.*指定中心人物/);
  assert.match(markup, /外部习惯文件.*外部风格偏好文件.*外部台账文件.*近期消息按规则提炼事项.*保存来源设置/);
});

test("个人图谱选择本地或千问办公 EC，控制台在隔离标签页打开", () => {
  const local = render(GraphHeading, { mode: "local" });
  assert.match(
    local,
    /aria-pressed="true">本地模式.*aria-pressed="false">千问办公 EC 模式/,
  );
  const ec = render(GraphHeading, {
    mode: "qwenwork_ec",
    children: createElement(ECPortal),
  });
  assert.match(
    ec,
    /aria-pressed="true">千问办公 EC 模式.*本地图谱目录与数据已保留/,
  );
  assert.match(
    ec,
    /href="https:\/\/ec\.dingtalk\.com" target="_blank" rel="noopener noreferrer"/,
  );
});

test("EC 表单、JSON 和 OAuth 状态与代回开关独立", () => {
  const hidden = randomUUID();
  for (const [state, label] of [
    ["not_configured", "未配置"],
    ["unauthorized", "未授权"],
    ["authorizing", "授权中"],
    ["expired", "已过期"],
    ["authorized", "已授权"],
  ]) {
    const status = {
      ...ecStatus,
      server_url_configured: state !== "not_configured",
      oauth: {
        state,
        scopes: ["user", "read"],
        authorization_server_host: "auth.example.com",
        has_token: state === "authorized",
        has_refresh_token: state === "authorized",
        needs_refresh: state === "authorized",
        expires_at: "2030-01-01T19:04:05Z",
        pending_expires_at: "2030-01-02T04:00:00+08:00",
        access_token: hidden, refresh_token: hidden, client_secret: hidden,
      },
    };
    const html = render(ECEditor, { config: ecConfig, status });
    assert.ok(html.includes(label) && !html.includes(hidden));
    assert.doesNotMatch(html, legacyAuth);
    if (state === "not_configured")
      assert.match(html, /<button[^>]*disabled=""[^>]*>发起 OAuth 授权/);
    if (state === "unauthorized") {
      assert.match(html, /<button class="primary">发起 OAuth 授权/);
      assert.doesNotMatch(html, /清除授权/);
      assert.match(render(ECHealth, { status, dirty: true }), /请先保存.*disabled=""[^>]*>发起 OAuth 授权/);
    }
    if (state === "authorizing")
      assert.match(html, /链接过期时间.*2030-01-02 04:00:00.*自动刷新.*重新授权.*清除授权/);
    if (state === "authorized")
      assert.match(html, /北京时间.*2030-01-02 03:04:05.*auth\.example\.com.*user、read.*支持自动刷新.*下次调用自动续期.*重新授权.*清除授权/);
    if (state === "expired") assert.match(html, /已过期.*重新授权/);
    assert.match(html, /OAuth 2\.0 授权.*刷新状态.*填写配置.*JSON 配置.*名称.*描述.*传输方式/);
    assert.match(html, /value="streamable_http" selected=""[^<]*Streamable HTTP.*SSE（兼容）.*请求地址/);
    assert.match(html, /API-Key 认证.*checked=""[^>]*value="oauth".*OAuth 认证/);
    assert.match(html, /请求头（Headers）.*添加一行.*连接器检测.*保存\/连接.*重新加载工具.*尚未加载工具/);
    assert.match(html, /服务白名单.*服务黑名单.*contextui.*工具白名单.*工具黑名单.*personal_context_search/);
  }
});

test("EC API-Key 模式显示连接状态，隐藏 OAuth 操作和服务地址", () => {
  for (const [state, label] of [["not_configured", "未配置"], ["configured", "已配置 · 待检测"], ["connected", "已连接"]]) {
    const status = {
      ...ecStatus, connection_state: state, auth_type: "api_key",
      oauth: null, resolved_server_url: "https://mcp.example.org/context",
    };
    const config = { ...ecConfig, auth_type: "api_key" };
    const html = render(ECEditor, { config, status });
    assert.match(html, /API-Key 连接.*刷新状态/);
    assert.ok(html.includes(label) && !html.includes(status.resolved_server_url));
    assert.doesNotMatch(html, /发起 OAuth 授权|重新授权|清除授权/);
    assert.doesNotMatch(render(ECConnectorForm, {draft:initDraft(config)}), legacyAuth);
  }
});

test("EC OAuth 发起、弹窗拦截、同源消息、轮询清理与断开", async (t) => {
  const requests = [];
  const authUrl = "https://auth.example.com/authorize";
  const origin = "http://localhost:5173";
  let popup = {}, refreshes = 0, timer, listener, result;
  const globals = {
    location: { origin },
    localStorage: { getItem: () => "demo" },
    window: {
      open(url, target, features) {
        assert.equal(url, authUrl);
        assert.equal(target, "twinforge-ec-oauth");
        assert.doesNotMatch(features, /noopener/);
        return popup;
      },
      setInterval(fn, ms) { assert.equal(ms, 2000); timer = fn; return 1; },
      clearInterval(id) { assert.equal(id, 1); timer = null; },
      addEventListener(key, fn) { assert.equal(key, "message"); listener = fn; },
      removeEventListener(key, fn) { if (fn === listener) listener = null; },
    },
    fetch: async (url, options) => {
      requests.push([url.pathname, url.search, options.method, JSON.parse(options.body)]);
      return { ok: true, json: async () => ({ authorization_url: authUrl, expires_at_ms: Date.now()+600000 }) };
    },
  };
  for (const [key, value] of Object.entries(globals)) {
    const old = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { value, configurable: true });
    t.after(() => old ? Object.defineProperty(globalThis, key, old) : delete globalThis[key]);
  }
  assert.equal((await openOAuth()).fallbackUrl,"");
  assert.deepEqual(requests[0], ["/api/context/ec/oauth/start", "?workspace=demo", "POST", {redirect_origin:origin}]);
  popup = null;
  const blocked = await openOAuth();
  assert.equal(blocked.fallbackUrl, authUrl);
  const watch = (expires) => watchOAuth("demo", expires, () => refreshes++, (ok) => { result = ok; });
  watch(blocked.expires);
  timer();
  assert.equal(refreshes,1);
  const data = { type: "twinforge:ec-oauth-callback", workspace:"demo", ok:true };
  listener({origin: "https://auth.example.com", data});
  listener({origin, data:{...data,workspace:"other"}});
  listener({origin, data:{...data,type:"unknown"}});
  assert.equal(result, undefined);
  listener({origin, data});
  assert.equal(result, true);
  assert.equal(listener, null);
  assert.equal(timer, null);
  watch(0);
  timer();
  assert.equal(result, false);
  assert.equal(timer,null);
  const unmount = watch(blocked.expires);
  unmount();
  assert.equal(listener,null);
  assert.equal(timer,null);
  await clearOAuth();
  assert.deepEqual(requests.at(-1), ["/api/context/ec/oauth/disconnect", "?workspace=demo", "POST", {}]);
});

test("EC API Key 与请求头回填仅显示已设置，空值提交保留配置", () => {
  const hidden = randomUUID();
  const config = {
    ...ecConfig,
    auth_type: "api_key",
    api_key_configured: true,
    api_key: hidden,
    headers: [{ name: "X-Tenant", value: hidden, configured: true }],
  };
  const draft = initDraft(config);
  const markup = render(ECConnectorForm, { draft });
  assert.ok(!markup.includes(hidden));
  assert.match(
    markup,
    /密钥请求头名.*type="password".*已设置，留空不修改.*清除密钥.*X-Tenant.*删除请求头/,
  );
  const body = payload(draft);
  assert.equal(body.api_key, "");
  assert.deepEqual(body.headers, [{ name: "X-Tenant", value: "" }]);
});

test("JSON 框只接收粘贴，隐藏后再次粘贴替换原文，按键不能回写提示语", () => {
  let raw = "";
  const replace = (text) => { raw = text; };
  const field = () => ECJsonInput({ received: !!raw, reading: false, replace });
  for (const value of [randomUUID(), randomUUID()]) {
    const text = JSON.stringify({ headers: { "X-Test": value } });
    let prevented = false;
    field().props.onPaste({
      preventDefault() { prevented = true; },
      clipboardData: { getData: (type) => type === "text" ? text : "" },
    });
    const input = field();
    assert.ok(prevented && input.props.readOnly);
    assert.equal(input.props.onChange, undefined);
    assert.match(input.props.value, /内容已隐藏.*重新粘贴/);
    assert.ok(!renderToStaticMarkup(input).includes(value));
    assert.equal(raw, text);
  }
  replace("");
  assert.equal(field().props.value, "");
});

test("多服务 JSON 回填仅在提交时使用选中服务的私有值", () => {
  const hidden = randomUUID();
  const url = "https://mcp.example.com/oauth/server/demo";
  const raw = JSON.stringify({
    mcpServers: {
      other: { url, headers: { Authorization: randomUUID() } },
      contextui: { serverUrl: url, headers: { Authorization: hidden } },
    },
  });
  const html = render(ECJsonForm, {});
  assert.match(html, /mcpServers.*ec-oauth.*导入.*导入并保存/s);
  const item = {
    ...ecConfig,
    name: "contextui",
    header_names: ["Authorization"],
    auth_type: "api_key",
  };
  const draft = { ...initDraft(ecConfig), ...importedFields(raw, item) };
  const markup = render(ECConnectorForm, { draft });
  assert.ok(!markup.includes(hidden) && !markup.includes(url));
  assert.match(markup, /已从 JSON 导入/);
  const body = payload(draft);
  assert.equal(body.server_name, "ec-oauth");
  assert.deepEqual(body.denied_mcp_servers, ["contextui"]);
  assert.equal(body.server_url, url);
  assert.equal(body.headers[0].value, hidden);
});

test("EC 工具显示简介、策略判定和快捷操作，不为写工具提供放行按钮", () => {
  const status = {
    ...ecStatus,
    last_probe: {
      ok: true,
      tools_source: "cache",
      message: "连接成功",
      latency_ms: 24,
      tools: [
        {
          name: "query_docs",
          description: "检索文档",
          read_only: true,
          policy_status: "allowed",
          policy_reason: "允许只读",
        },
        {
          name: "write_doc",
          description: "写入文档",
          read_only: false,
          policy_status: "not_read_only",
          policy_reason: "写操作或未确认只读",
        },
      ],
    },
  };
  const html = render(ECEditor, { config: ecConfig, status });
  assert.match(
    html,
    /上次缓存.*query_docs.*允许只读.*检索文档.*加入白名单.*加入黑名单.*设为首选.*write_doc.*写操作或未确认只读/,
  );
  assert.doesNotMatch(html.split("write_doc")[1], /加入白名单|设为首选/);
});

test("分页汇总、边界、跳转、页码省略与条数切换", () => {
  const pager = (page) =>
    render(Pagination, {
      total: 299,
      page,
      pageSize: 20,
      totalPages: 15,
      onPageSizeChange: () => {},
    });
  assert.match(pager(1), /disabled="">上一页/);
  assert.match(pager(15), /disabled="">下一页/);
  const html = pager(5);
  assert.match(
    html,
    /aria-label="分页导航".*共 299 条.*第 81–100 条.*第 5 \/ 15 页/,
  );
  assert.match(html, /….*aria-current="page">5.*….*下一页/);
  assert.match(html, /每页条数.*20 条\/页.*50 条\/页.*100 条\/页.*跳转页码/);
  assert.doesNotMatch(
    render(Pagination, { total: 0, page: 1, pageSize: 20, totalPages: 0 }),
    /跳至/,
  );
});

test("总览有累计和实时口径，日志先于运行信息，有历史时收起流程图", () => {
  const health = {
    counts: { events: 30, sent: 2, aborted: 1 },
    pending: 1,
    graph: { entities: 5 },
    managed_connectors: [
      { connector_id: "simulator", routable: true },
      { connector_id: "feishu", routable: false },
    ],
  };
  const props = {
    health,
    connectors: [
      { id: "feishu", config: { enabled: false }, available: false },
    ],
    rev: 0,
  };
  const html = render(Overview, props);
  assert.match(
    html,
    /累计接收.*当前等待.*累计代回.*累计取消.*1\/2 可路由.*实时事件.*托管 Agent.*未配置.*展开流程图/,
  );
  assert.equal(html.match(/href="#simulator"/g).length, 1);
  assert.doesNotMatch(html, /#connectors\?focus=simulator/);
  assert.doesNotMatch(html, /class="flow"/);
  health.counts.events = 0;
  assert.match(render(Overview, props), /class="flow"/);
});

test("四个页签用跨页元信息渲染可聚焦的行与双行卡片，详情独立加载", () => {
  const event = {
    trace_id: "a-unique-trace",
    id: 9,
    connector_id: "simulator",
    conv_type: "group",
    event_kind: "message_received",
    created_at_ms: 1,
    latest_outcome: "FAILED",
    latest_reason_code: "AGENT_FAILED",
    media_meta_json: JSON.stringify({
      items: [{ status: "failed", mime_type: "image/png" }],
    }),
  };
  for (const [tab, row, label] of [
    ["events", event, "处理失败"],
    [
      "decisions",
      { ...event, latest_outcome: null, outcome: "SKIPPED" },
      "已跳过",
    ],
    [
      "outbound",
      { ...event, latest_outcome: null, delivery_status: "SENT" },
      "已代回",
    ],
    [
      "feedback",
      {
        ...event,
        latest_outcome: null,
        rating: "thumbs_up",
        delivery_status: "SENT",
      },
      "有帮助",
    ],
  ]) {
    const html = render(AuditRows, { rows: [row], tab });
    assert.match(
      html,
      /tabindex="0".*aria-label="查看追踪".*audit-card-row.*audit-card-top.*图片 ×1.*audit-card-meta.*本地模拟器 · 群聊/i,
    );
    assert.equal(html.split(label).length, 3);
    assert.doesNotMatch(html, /image\/png|a-unique-trace/);
  }
  assert.match(
    render(TraceModal, { traceId: event.trace_id }),
    /<dialog.*事件追踪.*加载中/,
  );
});

test("图谱工作台首屏复用台账结果，并按桶显示实际总数和分页", () => {
  const entry = { id: "sample", title: "合成事项", updated_at: "2026-01-01" };
  const ledger = {
    todo: Array.from({ length: 10 }, (_, i) => ({ ...entry, id: String(i) })),
    watch: [],
    done: [],
    updated_at: "",
  };
  const meta = {
    sources: [],
    truncated: true,
    total_before_limit: 35,
    bucket_totals: { todo: 35, watch: 0, done: 0 },
  };
  const html = render(LedgerPanel, { ledger, meta });
  assert.match(
    html,
    /我要处理的.*<span>35<\/span>.*合成事项.*分页导航.*下一页/,
  );
});

test("图谱模式提示即存，EC 编辑页签与授权操作保持独立", () => {
  const html = render(GraphHeading, {
    mode: "local",
    children: createElement(ECPortal),
  });
  assert.match(html, /图谱模式.*切换即保存.*ec-portal-link/);
  assert.doesNotMatch(html, /primary/);
  const editor = render(ECEditor, {
    config: ecConfig,
    status: {
      ...ecStatus,
      server_url_configured: true,
      oauth: { ...ecStatus.oauth, state: "expired" },
    },
  });
  assert.match(
    editor,
    /needs-auth.*class="primary">重新授权.*class="view-tabs".*填写配置.*JSON 配置/,
  );
  assert.equal(editor.match(/class="primary"/g).length, 1);
});

test("知识源分区在本地源展示授权异常、启用数量和召回入口", () => {
  const html = render(KnowledgeTabs, {
    section: "local",
    local: 3,
    spaces: { items: [{ enabled: true }, { enabled: false }] },
    status: {
      ...ecStatus,
      status: "needs_reauth",
      oauth: { ...ecStatus.oauth, state: "expired" },
    },
  });
  assert.match(
    html,
    /知识源分区.*aria-selected="true".*本地源.*3.*实时知识库.*1\/2.*企业上下文.*需重新授权.*召回测试.*授权已过期/,
  );
  for (const name of ["local", "live", "ec", "recall"])
    assert.ok(html.includes("#knowledge?section=" + name));
});

const agentIds = [
  "agy", "codex", "claude-code", "opencode", "hermes",
  "dsh", "codebuddy", "qoder", "qwenwork-ma", "mock",
];

test("千问办公 MA 链接弹窗提供只写 Token 和折叠的后备环境变量", () => {
  const agent = {
    id: "qwenwork-ma",
    display_name: "千问办公 MA",
    supported_protocols: ["ma_openapi"],
    recommended_protocol: "ma_openapi",
    supported_cli_modes: [],
    ma_info: { default_token_env_var: "MA_WORKSPACE_TOKEN" },
    reply_model: "",
    graph_model: "",
    token_source: "none",
    token_configured: false,
  };
  const missing = render(LinkAgentModal, { agent });
  assert.match(missing, /配置链接 · 千问办公 MA.*Token 未配置/);
  assert.match(missing, /type="password"[^>]*autoComplete="new-password"/i);
  assert.match(missing, /aria-label="显示 Token"/);
  assert.match(missing, /<details><summary>.*高级选项.*token_env_var.*MA_WORKSPACE_TOKEN.*回退/);
  assert.doesNotMatch(missing, />清除<|>更换</);
  const env = render(LinkAgentModal, {
    agent: { ...agent, token_source: "env", token_configured: true },
  });
  assert.match(env, /来自环境变量.*type="password"/);
  const saved = render(LinkAgentModal, {
    agent: {
      ...agent,
      linked: true,
      token_source: "local_encrypted",
      token_configured: true,
      link_config: { protocol: "ma_openapi", token_env_var: "MA_TEST_TOKEN" },
    },
  });
  assert.match(saved, /已本地加密保存.*>更换<.*>清除<.*MA_TEST_TOKEN/);
  assert.doesNotMatch(saved, /type="password"|name="ma_token"/);
  const damaged = render(LinkAgentModal, {
    agent: { ...agent, reason: "无法读写本机 MA Token" },
  });
  assert.match(damaged, /role="alert">无法读写本机 MA Token.*>清除</);
  assert.doesNotMatch(damaged, /来自环境变量|已本地加密保存/);
});

test("AgentIcon 为十种底座和兜底绘制不同的本地 SVG", () => {
  const paths = new Set();
  for (const agentId of [...agentIds, "custom"]) {
    const html = render(AgentIcon, { agentId });
    assert.match(html, /aria-hidden="true"/);
    assert.match(html, /<svg [^>]*viewBox=/);
    assert.doesNotMatch(html, /https?:|\/\/|<img|<image|(?:href|src)=|url\((?!#)/i);
    // Compare geometry, ignoring badge colors, agent names and React IDs.
    const shape = [...html.matchAll(/<path [^>]*\bd="([^"]+)"/g)]
      .map(([, d]) => d)
      .join(" ");
    assert.ok(shape && !paths.has(shape), agentId);
    paths.add(shape);
  }
  const fallback = render(AgentIcon, { agentId: "custom" });
  for (const agentId of ["", "__proto__", "constructor", "other"])
    assert.equal(render(AgentIcon, { agentId }), fallback);
});

test("两组卡片按底座 ID 配图，启动后该图标只出现在横幅", () => {
  const items = agentIds.map((id) => ({
    id,
    display_name: "Agent " + id,
    status: ["agy", "codex", "mock", "qwenwork-ma"].includes(id)
      ? "detected"
      : "uninstalled",
    checked_locations: ["PATH"],
    supported_protocols: [],
    ma_info: {},
  }));
  const panel = (active_agent) =>
    render(AgentPanel, { data: { items, active_agent }, rev: 0 });
  const html = panel(null);
  const [ready, missing] = html.split('<details class="agent-uninstalled-group">');
  assert.ok(missing);
  for (const item of items) {
    const group = item.status === "uninstalled" ? missing : ready;
    const card = group.split("<section ").find((part) =>
      part.includes("<h2>" + item.display_name + "</h2>"),
    );
    assert.ok(card, item.id);
    assert.match(card, /agent-header"><span class="agent-icon"[^>]*><svg /);
    assert.doesNotMatch(card, /https?:\/\//i);
    assert.deepEqual(
      [...card.matchAll(/data-agent-icon="([^"]+)"/g)].map((m) => m[1]),
      [item.id],
    );
  }
  const running = panel({
    ...items[0],
    protocol: "acp",
    started_at_ms: Date.now(),
    bound_connectors: [],
  });
  assert.match(running, /host-banner.*data-agent-icon="agy".*停止运行/);
  assert.equal(running.match(/data-agent-icon="agy"/g)?.length, 1);
});

test("双模型弹窗保留无障碍标题，和卡片共用品牌但各自引用本地渐变", () => {
  const agent = { id: "agy", display_name: "agy" };
  const html = renderToStaticMarkup(
    createElement("div", null,
      createElement(AgentIcon, { agentId: agent.id }),
      createElement(DualModelModal, { agent }),
    ),
  );
  assert.match(html, /aria-label="配置双模型 · agy".*modal-head.*data-agent-icon="agy"/);
  const paints = [...html.matchAll(/<linearGradient id="([^"]+)"/g)]
    .map((m) => m[1]);
  assert.equal(new Set(paints).size, 2);
  assert.deepEqual([...html.matchAll(/url\(#([^)]+)\)/g)].map((m) => m[1]), paints);
});

test("运行实例仅在横幅管理，Codex 可见路径、协议、来源和登录状态", () => {
  const codex = {
    id: "codex",
    display_name: "Codex",
    path: "/example/bin/codex",
    version: "1.2.3",
    auth_status: "available",
    probe_source: "openbot_runtime",
    supported_protocols: ["app_server", "cli"],
    recommended_protocol: "app_server",
    recommended_cli_mode: "oneshot_exec",
    supported_cli_modes: ["oneshot_exec"],
    status: "running",
    protocol: "app_server",
    linked: true,
    ma_info: {},
    bound_connectors: [],
    started_at_ms: Date.now(),
  };
  const other = {
    id: "agy",
    display_name: "agy",
    status: "uninstalled",
    ma_info: {},
    supported_protocols: [],
    checked_locations: ["PATH"],
  };
  const html = render(AgentPanel, {
    data: { items: [codex, other], active_agent: codex },
    rev: 0,
  });
  for (const text of ["停止运行", "配置双模型", "管理连接器", "冒烟测试"])
    assert.equal(html.split(text).length, 2);
  assert.match(
    html,
    /App Server.*\/example\/bin\/codex.*v1.2.3.*OpenBot 运行时.*已登录/,
  );
  assert.match(
    html,
    /可用与已安装底座.*<details class="agent-uninstalled-group"><summary>未安装底座.*手动指定路径/,
  );
  assert.equal(protocolLabel("cli", "oneshot_exec"), "CLI · 单次");
});

test("模拟器新旧哈希进入同一独立页，保留其他路由和参数", () => {
  const sim = parseHash("#connectors?focus=simulator");
  assert.equal(sim.route, "simulator");
  assert.equal(sim.params.get("focus"), "simulator");
  assert.equal(parseHash("#simulator").route, "simulator");
  assert.equal(parseHash("#connectors").route, "connectors");
  assert.equal(parseHash("#connectors?focus=dingtalk").route, "connectors");
  assert.equal(parseHash("#connectors?view=test&focus=simulator").params.get("view"), "test");
  assert.equal(parseHash("#agents?focus=simulator").route, "agents");
  assert.equal(parseHash("#knowledge?section=ec").params.get("section"), "ec");
  for (const value of ["", "#", "#overview"])
    assert.equal(parseHash(value).route, "overview");
});

test("正文、连接器摘要、状态标签和操作文字配色均满足 WCAG 4.5 比 1", () => {
  const css = readFileSync(
    new URL("../src/style.css", import.meta.url),
    "utf-8",
  );
  const colors = Object.fromEntries(
    [...css.matchAll(/--([\w-]+):\s*#([a-fA-F0-9]{6});/g)].map(
      ([, name, value]) => [name, value],
    ),
  );
  function luminance(hex) {
    const [r, g, b] = hex.match(/../g).map((channel) => {
      const n = parseInt(channel, 16) / 255;
      return n <= 0.04045 ? n / 12.92 : ((n + 0.055) / 1.055) ** 2.4;
    });
    return r * 0.2126 + g * 0.7152 + b * 0.0722;
  }
  for (const [fg, bg] of [
    ["gray", "bg-canvas"],
    ["gray", "bg-table-head"],
    ["gray", "bg-subtle"],
    ["text-secondary", "bg-surface"],
    ["ink", "bg-subtle"],
    ["text-nav-group", "bg-surface"],
    ["primary", "bg-surface"],
    ["primary", "bg-hover"],
    ["primary", "tint"],
    ["primary", "status-orange-bg"],
    ...["green", "purple", "orange", "red", "blue", "teal", "neutral"].map((name) => [
      "status-" + name + "-fg",
      "status-" + name + "-bg",
    ]),
  ]) {
    const ratio =
      (luminance(colors[bg]) + 0.05) / (luminance(colors[fg]) + 0.05);
    assert.ok(ratio >= 4.5, fg + " / " + bg + " = " + ratio);
  }
});

test("多实例各自拥有一个运行管理入口，底座网格不重复", () => {
  const items = ["agy", "codex"].map((id, i) => ({
    id,
    display_name: i ? "Codex" : "agy",
    protocol: i ? "app_server" : "acp",
    pid: i ? null : 1234,
    checked_locations: ["PATH"],
    status: "running",
    linked: true,
    ma_info: {},
    bound_connectors: i ? ["simulator", "feishu"] : ["dingtalk"],
    started_at_ms: Date.now(),
  }));
  const data = { items, active_agent: items[0], running_agents: items, running_count: 2 };
  const html = render(AgentPanel, { data, rev: 0 });
  assert.match(html, /运行中 Agent \(2\).*3 个连接器可路由.*running-agent-grid.*PID 1234.*钉钉.*App Server.*本地模拟器/);
  assert.doesNotMatch(html, /只能运行一个|切换运行中的 Agent/);
  for (const id of ["agy", "codex"])
    assert.equal(html.split('data-agent-icon="' + id + '"').length, 2);
  for (const text of ["停止运行", "配置双模型", "管理连接器", "冒烟测试"])
    assert.equal(html.split(text).length, 3);
  const summary = render(Overview, {
    health: {
      ...data,
      counts: { events: 0, sent: 0, aborted: 0 },
      pending: 0,
      graph: { entities: 5 },
      managed_connectors: [{ connector_id: "feishu", agent_name: "Codex", routable: true }],
    },
    connectors: [{
      id: "feishu",
      config: { enabled: true },
      takeover_runtime: { effective_mode: "owner_reply_degraded" },
      reply_policy: { silence_seconds: 22, reply_badge_enabled: true, reply_badge_text: "【合成】" },
      active_pauses_count: 2,
    }],
  });
  assert.match(summary, /agy、Codex.*托管 Agent \(2\).*PID 1234.*App Server.*22 秒静默.*【合成】.*接管暂停中.*agy · ACP、Codex · App Server/);
});

test("追踪展示独立规则快照、处理模型与已读降级，旧记录正常显示", () => {
  const summary = {
    connector_id: "dingtalk",
    agent_id: "codex",
    model_used: "demo",
    applied_rule: {
      silence_seconds: 45,
      takeover_detection_mode: "owner_read",
      effective_takeover_mode: "owner_read_polling_fallback",
      degraded: true,
      pause_on_owner_takeover: true,
      takeover_pause_seconds: 300,
      reply_badge_enabled: true,
      reply_badge_text: "【合成】",
    },
  };
  assert.match(render(TraceRule, { summary }), /钉钉.*Codex.*demo.*45 秒.*本人已读.*降级.*300 秒.*【合成】/);
  for (const [bound, expected] of [["agy", /决策时归属.*agy/i], [null, /决策时归属.*未绑定/]]) {
    const moved = render(TraceRule, { summary: {
      ...summary, applied_rule: { ...summary.applied_rule, bound_agent_id: bound },
    } });
    assert.match(moved, /原路由 Agent.*Codex/);
    assert.match(moved, expected);
  }
  assert.doesNotMatch(render(TraceRule, { summary: { connector_id: "simulator" } }), /undefined|null/);
  for (const [reason, expected] of [
    ["OWNER_TAKEOVER_PAUSED", "本人接管暂停中"],
    ["READ_IGNORED_BY_POLICY", "已按回复规则忽略已读"],
  ]) {
    const html = render(AuditRows, {
      tab: "decisions",
      rows: [{ id: 1, connector_id: "feishu", agent_id: "codex", outcome: "SKIPPED", reason_code: reason }],
    });
    assert.ok(html.includes(expected + " · Codex"));
  }
});

test("EC 运行信息显示所有底座", () => {
  const html = render(ECHealth, { status: {
    active_agent_id: "agy", active_agent_protocol: "acp", running_agents_count: 2,
    running_agent_ids: ["agy","codex"], ec_supported_by_active_agent: true, warnings: [],
  } });
  assert.match(html, /当前底座.*2 个实例.*agy、codex.*运行中/);
});

const qualitySummary = {
  conversation_context: {
    source: "remote+local_cache",
    history_count: 1,
    current_batch_count: 1,
    time_span_sec: 180,
    has_recent_owner_message: true,
    last_owner_message_age_sec: 180,
    degraded: true,
    degrade_reason: "REMOTE_TIMEOUT",
    preview: [
      { role: "self", relative_time: "3分钟前", kind: "text", char_count: 18,
        text: "未公开的模拟原文", sender_name: "colleague_a", message_id: "raw_message_id" },
      { role: "other", relative_time: "刚刚", kind: "image", char_count: 0, is_current_batch: true },
    ],
  },
  graph_retrieval: {
    content_signals: {
      sender_matched: true, sender_match_method: "normalized", history_expanded: true,
      entity_count: 3, relation_count: 2, layer_counts: { sender_fact: 1, graph: 2 },
    },
    style_signals: {
      relation_tier: "familiar_peer", relation_label: "同事", scene: "内部单聊",
      tone_strategy: "自然简洁", owner_style_sources: ["profile", "owner"],
    },
  },
  context_decision: {
    action: "no_reply", reason_code: "CONTEXT_CLOSED_ACK", context_state: "closed_ack",
    reason: "未公开的模型说明", cliche_guard_triggered: true, no_reply_overridden: false,
  },
};

test("语境追踪区只展示脱敏时间线、双轨摘要和受控决策", () => {
  const summary = qualitySummary;
  const html = render(TraceContextSummary, { summary });
  for (const text of ["语境决策", "无需回复", "CONTEXT_CLOSED_ACK", "语境已闭环确认",
    "客服套话守卫已触发", "远端 + 缓存", "已降级", "历史查询超时", "历史 1 条",
    "含本人 3 分钟前消息", "本人 · 3分钟前 · 18 字", "对方 · 刚刚 · 0 字",
    "图谱双轨检索", "内容信号", "3 个实体", "2 条关系", "命中发送人", "去除备注",
    "已结合历史扩展", "联系人事实 1", "风格信号", "熟人同事", "内部单聊", "自然简洁",
    "图谱档案、中心人物页"]) assert.ok(html.includes(text), text);
  assert.doesNotMatch(html, /未公开|colleague_a|raw_message_id|undefined|null/);
  const sent = render(TraceContextSummary, { summary: {
    ...summary,
    context_decision: { action: "reply", reason_code: "AUTO_REPLY",
      must_reply_signals: ["question", "schedule_change"], no_reply_overridden: true },
  } });
  assert.match(sent, /发送回复.*防误跳过保护已触发.*明确提问、日程协调/);
  assert.doesNotMatch(sent, /客服套话守卫已触发|undefined|null/);
});

test("旧版追踪隐藏空摘要，全部无需回复原因都有中文说明", () => {
  assert.equal(render(TraceContextSummary, { summary: {} }), "");
  assert.equal(render(TraceContextSummary, { summary: {
    conversation_context: null, graph_retrieval: null, context_decision: null,
  } }), "");
  for (const code of ["CONTEXT_CLOSED_ACK", "CONTEXT_PLEASANTRY_CLOSING", "CONTEXT_OWNER_HANDLED",
    "CONTEXT_GROUP_NO_NEED", "CONTEXT_INFO_ONLY", "CONTEXT_NO_REPLY", "CLICHE_SUPPRESSED_NO_REPLY"])
    assert.match(reasons[code], /[\u4e00-\u9fff]/);
});

test("模拟器简短确认使用示例图谱中的阿青，提问预设保留新问题", () => {
  const messages = [];
  const scenarios = SimulatorScenarios({ disabled: false, send: (text) => messages.push(text) });
  const [ack, question] = Children.toArray(scenarios.props.children);
  assert.match(renderToStaticMarkup(ack), /简短确认.*预期无需回复/);
  assert.match(renderToStaticMarkup(question), /含新提问.*预期正常代回/);
  ack.props.onClick();
  question.props.onClick();
  assert.deepEqual(messages, ["可以，我和阿青在一块", "可以，明天几点在大堂碰面？"]);
});

test("模拟器区分闭环提示和正常代回角标，两者均可追踪", () => {
  const summary = {
    ...qualitySummary.context_decision, context_summary: qualitySummary.conversation_context,
    graph_summary: qualitySummary.graph_retrieval,
  };
  const skipped = render(SimulatorDecision, { summary });
  assert.match(skipped, /无需回复 · 语境已闭环确认 · 参考 1 条历史上下文.*查看追踪/);
  const sent = render(SimulatorDecision, {
    summary: { ...summary, action: "reply", reason_code: "AUTO_REPLY" },
  });
  assert.match(sent, /参考 1 条历史上下文 · 熟人同事口吻.*查看追踪/);
  assert.doesNotMatch(sent + skipped, /未公开|colleague_a|undefined|null/);
});

const { ExtensionsView } = await vite.ssrLoadModule("/src/agents/AgentExtensionsModal.tsx");
const { MCPServerModal } = await vite.ssrLoadModule("/src/agents/MCPServerModal.tsx");
const { MarketResults, marketPath, uninstallMessage } = await vite.ssrLoadModule("/src/agents/SkillsPanel.tsx");
const mcpFlow = await vite.ssrLoadModule("/src/mcp/useOAuthFlow.ts");
const extensionAgent = {
  id: "codex", display_name: "Codex", status: "detected", ma_info: {},
  supported_protocols: [], supported_cli_modes: [], checked_locations: [], bound_connectors: [],
};
const demoMcp = {
  id: "docs", scope: "workspace", enabled: true, description: "读取资料",
  display_name: "资料检索", transport: "streamable-http", url: "https://mcp.example.com/mcp",
  command: "", args: [], env_refs: {}, auth_type: "none", api_key_header: "X-API-Key",
  headers: [], secret_configured: false,
};
const demoSkills = {
  primary_dir: "~/.codex/skills", compat_dirs: ["~/.agents/skills"], supports_skills_install: true,
  items: ["installed", "downloaded", "external", "not_installed"].map((status, i) => ({
    skill_id: "skill-" + i, name: "示例 " + i, source: "demo/skills", status,
    source_type: "skills_sh", files_count: 1, in_compat_dir: i === 0,
    managed_by_twinforge: i === 0, in_library: i < 2, needs_update: i === 0,
    installed_path: i === 0 ? "~/.agents/skills/skill-0" : i === 2 ? "~/.codex/skills/skill-2" : null,
  })),
};

test("旧书签保留定位参数，Agent 底座卡片与运行横幅提供统一入口", () => {
  const main = readFileSync(new URL("../src/main.tsx", import.meta.url), "utf8");
  assert.doesNotMatch(main.split("function useEvents")[0], /registry|Registry|MCP 与技能|Blocks/);
  assert.match(main, /history\.replaceState\([\s\S]*?"#agents"/);
  const legacy = parseHash("#registry");
  assert.equal(legacy.route, "agents");
  assert.equal(legacy.params.get("from"), "registry");
  const { params } = parseHash("#registry?agent=codex&tab=skills");
  assert.equal(params.get("agent"), "codex");
  assert.equal(params.get("tab"), "skills");
  const active = { ...extensionAgent, protocol: "cli", started_at_ms: Date.now() };
  const info = { supports_mcp_sync: true, supports_skills_install: true,
    mcp_synced_count: 2, mcp_external_count: 1, skills_installed_count: 3 };
  const html = render(AgentPanel, {
    data: { items: [extensionAgent, { ...extensionAgent, id: "agy", display_name: "agy" }], active_agent: active },
    params: legacy.params, summary: { items: { codex: info, agy: info } },
  });
  assert.match(html, /MCP 与技能已整合.*关闭提示/);
  for (const section of html.split('<h2>可用与已安装底座')) {
    assert.match(section, /含 1 个本机外部 MCP.*MCP 已同步 2.*Skills 已装 3.*MCP 与技能/);
  }
});

test("MCP 和 Skills 使用紧凑列表，显示四态与外部、共享卸载警示", () => {
  const mcps = {
    twin_id: "demo", config_path: "~/.codex/config.toml", supports_mcp_sync: true,
    items: ["synced", "outdated", "external", "not_synced"].map((sync_status, i) => ({
      ...demoMcp, id: "docs-" + i, sync_status, auth_type: ["none","bearer","api_key","oauth"][i],
    })),
  };
  const props = { agent: extensionAgent, skills: demoSkills, mcps };
  const html = render(ExtensionsView, props);
  assert.match(html, /role="tablist".*MCP 服务 \(1\/4\).*Skills 技能 \(2\)/);
  assert.match(html, /ext-list-head.*ext-list-row.*查看配置投影预览/);
  for (const label of ["已同步", "配置有更新", "本机外部", "未同步", "OAuth 2.0", "Bearer", "API Key", "无鉴权"])
    assert.ok(html.includes(label));
  const skills = render(ExtensionsView, { ...props, initialTab: "skills" });
  assert.match(skills, /ext-list-head.*ext-list-row.*已安装到 Codex.*共享目录.*可更新.*已下载未装入.*本机已有（外部安装）.*未安装/);
  assert.match(uninstallMessage(demoSkills.items[0]), /共享目录.*影响共用该目录/);
  assert.match(uninstallMessage(demoSkills.items[2]), /外部安装.*确认卸载.*skill-2/);
});

test("MCP 表单保留三种传输、四种鉴权、写入式凭据和工具探测", () => {
  const secret = randomUUID();
  const item = { ...demoMcp, auth_type: "api_key", secret_configured: true,
    api_key: secret, headers: [{ name:"X-Private", configured:true, value:secret }],
    last_probe: { ok:true, message:"检测成功", latency_ms:37, tools:[{ name:"read",description:"读取示例" }] } };
  const props = { item, agent:extensionAgent, supportsSync:true };
  const form = render(MCPServerModal, props);
  assert.match(form, /填写配置.*JSON 配置.*streamable-http.*sse.*stdio/);
  assert.match(form, /无鉴权.*Bearer Token.*API Key Header.*OAuth 2.0 认证/);
  assert.match(form, /type="password".*已设置，留空不修改.*清除密钥/);
  assert.match(form, /工具清单.*读取示例.*保存后同步到 Codex.*同步鉴权头.*测试连接.*保存并同步/);
  assert.ok(!form.includes(secret));
  const local = render(MCPServerModal, { ...props, item:{ ...item, transport:"stdio" }, supportsSync:false });
  assert.match(local, /启动命令.*启动参数.*环境变量引用/);
  assert.doesNotMatch(local, /保存并同步|鉴权方式/);
});

test("市场加载热门和关键词结果，交叉标注本机状态与热度", () => {
  assert.equal(marketPath(" ", "codex"), "skills-hub/popular?agent_id=codex");
  assert.equal(marketPath("a", "codex"), "");
  assert.equal(marketPath(" pdf ", "codex"), "skills-hub/search?q=pdf&agent_id=codex");
  const props = { agent:extensionAgent, skills:demoSkills, data:{
    items:demoSkills.items.map((s) => ({...s, installs:12480, is_official:true})),
  }};
  assert.match(render(MarketResults,{...props,query:"a"}), /至少输入 2 个字符/);
  const result = render(MarketResults,{...props,query:""});
  assert.match(result,/ext-list-head.*官方.*已安装.*12,480 次安装.*重新同步.*装入本 Agent.*本机已有.*下载并安装/);
});

test("通用 MCP OAuth 区分服务、作用域与工作区，弹窗降级和超时清理", async (t) => {
  const target = {scope:"workspace",id:"docs"};
  const origin = "http://localhost:5173";
  const authUrl = "https://auth.example.com/login";
  const paths = [];
  let listener, timer, result, popup = {};
  const globals = {
    location:{origin}, localStorage:{getItem:()=>"demo"},
    window:{
      open(url,name){assert.equal(url,authUrl);assert.equal(name,"twinforge-mcp-oauth");return popup;},
      setInterval(fn,ms){assert.equal(ms,2000);timer=fn;return 2;},
      clearInterval(){timer=null;},
      addEventListener(key,fn){listener=fn;},
      removeEventListener(){listener=null;},
    },
    fetch:async (url)=>{paths.push(url.pathname);return {ok:true,json:async()=>({authorization_url:authUrl,expires_at_ms:Date.now()+60000})};},
  };
  for(const [key,value] of Object.entries(globals)){
    const old=Object.getOwnPropertyDescriptor(globalThis,key);
    Object.defineProperty(globalThis,key,{value,configurable:true});
    t.after(()=>old?Object.defineProperty(globalThis,key,old):delete globalThis[key]);
  }
  assert.equal((await mcpFlow.openOAuth(target)).fallbackUrl,"");
  popup=null;
  const blocked=await mcpFlow.openOAuth(target);
  assert.equal(blocked.fallbackUrl,authUrl);
  const watch=(expires)=>mcpFlow.watchOAuth("demo",expires,()=>{},ok=>{result=ok;},target);
  watch(blocked.expires);
  const data={...target,type:"twinforge:mcp-oauth-callback",workspace:"demo",ok:true};
  for(const change of [{id:"other"},{scope:"global"},{workspace:"other"},{type:"twinforge:ec-oauth-callback"}])
    listener({origin,data:{...data,...change}});
  listener({origin:authUrl,data});
  assert.equal(result,undefined);
  listener({origin,data});
  assert.equal(result,true);
  assert.equal(timer,null);
  watch(0);
  timer();
  assert.equal(result,false);
  assert.equal(listener,null);
  await mcpFlow.clearOAuth(target);
  assert.equal(paths[0],"/api/registry/mcp/workspace/docs/oauth/start");
  assert.equal(paths.at(-1),"/api/registry/mcp/workspace/docs/oauth/disconnect");
});

test("规则列表解析与嵌套 PATCH 只包含实际变更", () => {
  assert.deepEqual(splitFilterList("  Demo，demo,演示\nTEST ， Test,  "), ["Demo", "演示", "TEST"]);
  assert.deepEqual(filterPatch(defaultFilter, structuredClone(defaultFilter)), {});
  assert.deepEqual(filterPatch(defaultFilter, {
    assistant_keywords: "助手, bot，BOT",
    ignored_message_types: " Image，IMAGE, FILE",
    allowed_senders: "example-1\nExample-2",
    filter_assistant_accounts: true,
    filter_system_and_functional_messages: false,
  }), {
    ignored_message_types: ["image", "file"],
    allowed_senders: ["example-1", "Example-2"],
    filter_system_and_functional_messages: false,
  });
  assert.deepEqual(filterPatch(defaultFilter, { assistant_keywords: "" }), { assistant_keywords: [] });
});

test("三种连接器都有独立过滤开关、默认值、数量和自定义项", () => {
  for (const id of ["dingtalk", "feishu", "simulator"]) {
    const connector = channel(id);
    const html = render(ConnectorConfigModal, { ...ruleCardProps(), connector });
    const field = html.match(/<fieldset [^>]*aria-label="消息过滤规则".*?<\/fieldset>/s)[0];
    assert.ok(field.includes('id="message-filter-' + id + '"'));
    assert.equal(field.match(/role="switch"/g).length, 3);
    assert.equal(field.match(/aria-checked="true"/g).length, 3);
    assert.match(field, /恢复默认过滤.*机器人和数字员工.*系统、工作通知和功能消息.*助手类账号.*助手关键词.*2\/50.*助手，bot/s);
    assert.match(field, /<details><summary>自定义规则与白名单.*忽略发送者关键词.*忽略消息类型.*work_notice.*忽略内容关键词.*\^前缀.*白名单例外.*精确匹配.*工作区黑名单/s);
    connector.reply_policy.message_filter.allowed_senders = ["sample-id"];
    assert.match(render(ConnectorConfigModal, { ...ruleCardProps(), connector }), /<details open=""><summary>自定义规则与白名单.*1\/100.*sample-id/s);
  }
});

test("过滤草稿可以局部恢复与整卡恢复，列表超限禁止保存", () => {
  function controls({ props }) {
    return props ? [props, ...Children.toArray(props.children).flatMap(controls)] : [];
  }
  const props = ruleCardProps({
    message_filter: { ...defaultFilter, assistant_keywords: [], filter_assistant_accounts: false },
    default_message_filter: { ...defaultFilter, assistant_keywords: ["配置默认词"] },
  });
  let stage = 0;
  render(function RuleActions() {
    const card = ConnectorRuleCard(props);
    const fields = controls(card);
    const field = (label) => fields.find(p => p["aria-label"] === label);
    const button = (label) => fields.find(p => p.children === label);
    if (stage === 0) {
      assert.equal(button("保存规则").disabled, true);
      field("助手关键词").onChange({target: {value: "a".repeat(41)}});
    } else if (stage === 1) {
      assert.equal(field("助手关键词")["aria-invalid"], true);
      assert.equal(button("保存规则").disabled, true);
      button("恢复默认过滤").onClick();
    } else if (stage === 2) {
      assert.equal(field("助手关键词").value, "配置默认词");
      assert.equal(field("助手类账号")["aria-checked"], true);
      assert.equal(button("保存规则").disabled, false);
      field("助手类账号").onClick();
    } else if (stage === 3) {
      assert.equal(field("助手类账号")["aria-checked"], false);
      button("恢复默认").onClick();
    } else {
      assert.equal(field("助手类账号")["aria-checked"], true);
      assert.equal(field("助手关键词").value, "配置默认词");
    }
    stage++;
    return card;
  });
  assert.equal(stage, 5);
});

test("三行过滤摘要不包含白名单内容并能切换关闭状态", () => {
  const filter = { ...defaultFilter, filter_assistant_accounts: false,
    ignored_text_patterns: ["^合成"], ignored_sender_keywords: ["synthetic"], allowed_senders: ["sample-id"] };
  const connector = channel("dingtalk");
  connector.reply_policy.message_filter = filter;
  const card = render(ConnectorCard, { connector });
  assert.equal(card.match(/<dt>/g).length, 3);
  assert.match(card, /消息过滤.*白名单例外 1 条.*机器人\/通知 \+2自定义/);
  assert.doesNotMatch(card, /sample-id|synthetic/);
  assert.equal(filterSummary({ ...defaultFilter, filter_assistant_accounts: false,
    filter_system_and_functional_messages: false, filter_bots_and_digital_employees: false }).label, "已关闭");
});

test("过滤场景直接发送五种类型组合，气泡与追踪一致", () => {
  const pairs = [];
  const group = FilterScenarios({disabled: false, send: (text, types) => {
    assert.ok(text);
    pairs.push([types.sender_type, types.message_type]);
  }});
  for (const button of group.props.children[1].props.children) button.props.onClick();
  assert.deepEqual(pairs, [
    ["user", "text"], ["digital_employee", "text"], ["system", "work_notice"],
    ["user", "card"], ["assistant", "text"],
  ]);
  const reason = "FILTERED_SYSTEM_OR_FUNCTIONAL";
  const match = {reason_code: reason, matched_rule: "filter_system_and_functional_messages",
    matched_value: "work_notice", sender_type: "system", message_type: "work_notice"};
  const history = { items: [{seq: 1, role: "inbound", trace_id: "sample", ...match,
    takeover_result: {reason, ...match}}], total: 1, pending: null, now_ms: 1 };
  const html = render(SimulatorPanel, {...ruleCardProps(), simulator: channel("simulator"), history});
  assert.match(html, /场景预设.*普通联系人.*数字员工.*工作通知.*功能\/卡片消息.*助手账号.*sender_type.*message_type/s);
  assert.match(html, /已过滤拦截 · 系统、工作通知或功能消息（命中：work_notice）.*查看追踪/s);
  assert.equal(html.match(/查看追踪/g).length, 1);
  const trace = render(TraceRule, {summary: {connector_id: "simulator", applied_rule: {message_filter_match: match}}});
  assert.match(trace, /消息过滤拦截.*系统、工作通知或功能消息.*命中规则.*filter_system_and_functional_messages.*命中值.*work_notice.*system \/ work_notice/s);
  for (const code of ["BOT_OR_DIGITAL_EMPLOYEE", "SYSTEM_OR_FUNCTIONAL", "ASSISTANT_ACCOUNT",
    "CUSTOM_SENDER", "CUSTOM_MESSAGE_TYPE", "CUSTOM_TEXT"])
    assert.match(reasons["FILTERED_" + code], /[\u4e00-\u9fff]/);
});

const { PluginCard, DecisionLine, MaterialIndex, EmotionCard, ConnectorPlugins } =
  await vite.ssrLoadModule("/src/ReplyPlugins.tsx");

test("回复插件导航、通道开关与安全预设", () => {
  const main = readFileSync(new URL("../src/main.tsx", import.meta.url), "utf8");
  assert.match(main, /id: "reply-plugins",\s*name: "回复插件".*?group: "上下文与扩展"/s);
  assert.equal(parseHash("#reply-plugins").route, "reply-plugins");
  const scopes = {
    dingtalk: { enabled: true, internal_dm: "auto", internal_group: "review" },
    simulator: { enabled: true, internal_dm: "auto", internal_group: "review" },
  };
  const card = (id, options) => render(PluginCard, {
    id, config: { enabled: false, mode: "shadow", scopes, options }, save() {},
  });
  const material = card("material_forward", {
    history: { backfill_days: 30 }, auto_actions: ["doc_link", "forward_message"],
  });
  assert.match(material, /材料检索转发.*已关闭.*aria-checked="false".*value="shadow" selected/s);
  assert.match(material, /文档链接、转发原文件.*未核验一律禁止.*30 天.*仅存元数据/s);
  assert.match(material, /内部单聊.*内部群聊.*外部.*钉钉 dws.*value="review" selected.*本地模拟器.*飞书/s);
  const gif = card("gif_reply", {
    probability: 0.25, allow_gif_only: true, daily_cap: 3, cooldown_hours: 6, dedup_days: 7,
  });
  assert.match(gif, /熟人内部单聊.*25%.*关闭分身标签后才可仅发表情.*6 小时.*3 次.*7 天/s);
  assert.doesNotMatch(gif, /value="review"/);
  const rules = render(ConnectorPlugins, { connector: channel("feishu") });
  assert.match(rules, /回复插件.*普通文字代回.*材料检索转发.*GIF 表情回复/s);
  assert.equal(rules.match(/role="switch"/g).length, 2);
});

test("材料清理与表情审核状态不会输出平台标识", () => {
  const stats = { total: 4, account_bound: true, backfill_days: 30, enabled: true };
  assert.match(render(MaterialIndex, { stats }), /材料索引 · 4 条.*清空索引.*单次授权同步/s);
  const item = {
    name: "鼓掌", tags: ["认可"], scenes: ["celebration"], emotion: "开心",
    intensity: 2, weight: 1, reviewed: true, enabled: true, bound: true, media_id: "demo-private",
  };
  const card = render(EmotionCard, { item });
  assert.match(card, /鼓掌.*已启用.*强度 2.*权重 1.*庆祝.*认可.*编辑.*删除/s);
  assert.doesNotMatch(card, /demo-private/);
  assert.match(render(EmotionCard, { item: { ...item, reviewed: false } }), /待审核/);
});

test("模拟器展示插件命中、过滤和表情选择", () => {
  const item = { plugin_id: "material_forward", mode: "shadow", decision: "review",
    reason: "AMBIGUOUS", delivery_kind: "doc_link", candidate_count: 4, filtered_count: 2,
    eligible_count: 2, top_score: 90 };
  assert.match(render(DecisionLine, { item }), /影子模式.*待确认.*命中 4.*过滤 2.*可用 2.*90 分/s);
  assert.match(render(DecisionLine, { item: { ...item, plugin_id: "gif_reply", decision: "text_then_gif",
    delivery_kind: "emotion", reason: "SELECTED" } }), /文字后追加表情.*收藏表情.*已选中/s);
});

test("模拟器只为有效列表显示选项，区分同名版本并展示自选结果", () => {
  const choices = [
    { id: "first-choice", index: 1, title: "星河云仓科技方案", version: "v1" },
    { id: "second-choice", index: 2, title: "星河云仓科技方案", version: "v2" },
  ];
  const clicks = [];
  const buttons = MaterialChoices({ choices, disabled: false, choose: (...args) => clicks.push(args) });
  buttons.props.children[1].props.onClick();
  assert.deepEqual(clicks, [["2", "second-choice"]]);
  const item = {
    plugin_id: "material_forward", mode: "live", decision: "auto_send",
    reason: "CHOICE_OFFERED", delivery_kind: "", candidate_count: 2, filtered_count: 0,
    eligible_count: 2, top_score: 85,
  };
  const history = {
    items: [
      { seq: 1, role: "inbound", text: "星河云仓方案发我", plugin_decisions: [item] },
      { seq: 2, role: "assistant", text: "请回复序号选择", choices },
    ],
    active_choices: { "first-choice": 5000, "second-choice": 5000 },
    total: 2, now_ms: 1000, pending: null,
  };
  const panel = () => render(SimulatorPanel, { ...ruleCardProps(), simulator: channel("simulator"), history });
  const html = panel();
  assert.match(html, /请对方从列表中选择.*请回复序号选择.*aria-label="选择材料"/s);
  assert.match(html, /<button type="button" aria-label="选 1，星河云仓科技方案 v1">选 1<\/button>/);
  assert.match(html, /<button type="button" aria-label="选 2，星河云仓科技方案 v2">选 2<\/button>/);
  assert.doesNotMatch(html, /first-choice|second-choice/);
  history.active_choices = {};
  assert.doesNotMatch(panel(), /aria-label="选择材料"/);
  assert.match(render(DecisionLine, { item: { ...item, reason: "CHOICE_SELECTED" } }), /对方已选择/);
});
