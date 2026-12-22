import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { after, test } from "node:test";
import { createElement } from "react";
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
const { default: EnterpriseContextCard } = await vite.ssrLoadModule(
  "/src/EnterpriseContextCard.tsx",
);

const { ImageComposer, MediaSummary, checkImages, imageInput } = await vite.ssrLoadModule(
  "/src/ImageAttachments.tsx",
);
const { reasons } = await vite.ssrLoadModule("/src/Dashboard.tsx");

const { default: ReplyBadgeCard } = await vite.ssrLoadModule("/src/ReplyBadgeCard.tsx");
const { HabitsPanel, LedgerPanel } = await vite.ssrLoadModule("/src/Graph.tsx");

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
    dws_profile: null,
  };
  const data = {
    items: [
      space,
      {
        ...space,
        id: "another",
        name: "另一空间",
        enabled: false,
        dws_profile: "sample",
      },
    ],
    dws_installed: true,
    default_dws_profile: "demo",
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

test("企业上下文回显策略与 OAuth 目录元数据，隐藏凭据", () => {
  const config = {
    server_name: "ec-oauth",
    server_url: "",
    preferred_tool: "context_graph_ask",
    allowed_mcp_servers: ["ec-oauth", "other"],
    denied_mcp_servers: ["contextui"],
    max_calls_per_reply: 3,
    require_nested_payload_query: true,
    pass_server_in_acp_session: true,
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
      status: key,
      server_name: config.server_name,
      server_registered_in_agy: true,
      active_agent_id: "agy",
      active_agent_protocol: "acp",
      ec_supported_by_active_agent: true,
      warnings: [],
      denied_servers_present_locally: ["contextui"],
      reauth_hint: key === "needs_reauth" ? "请在本机终端重新授权" : "",
      token_stores: ["antigravity-cli", "antigravity-acp", "antigravity"].map(
        (store, i) => ({
          store,
          file_exists: i !== 1,
          token_status:
            i === 1 ? "missing" : key === "ready" ? "valid" : "expired",
          expires_at: i !== 1 ? "2030-01-02T03:04:05+08:00" : null,
          access_token: hidden,
          refresh_token: hidden,
        }),
      ),
    };
    const html = render(EnterpriseContextCard, {
      config: { ...config, enabled: key !== "disabled" },
      status,
    });
    assert.ok(html.includes(label) && !html.includes(hidden));
    assert.match(html, /刷新状态.*已注册.*ACP.*协议兼容/);
    assert.match(
      html,
      /antigravity-cli.*2030-01-02 03:04:05.*antigravity-acp.*无文件.*antigravity/,
    );
    assert.match(
      html,
      /已隔离本机黑名单服务 · contextui.*context_graph_ask.*ec-oauth, other.*每次代回调用上限.*value="3"/,
    );
    assert.match(
      html,
      /payload.query.*向 ACP 会话传入服务地址.*示例引导.*保存配置/,
    );
    if (key === "needs_reauth")
      assert.match(html, /已过期.*请在本机终端重新授权/);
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


test("回复标签开关、文案、空值校验及消息预览", () => {
  const badge = (enabled, text) => render(ReplyBadgeCard, {
    config: {
      reply_badge_enabled: enabled,
      reply_badge_text: text,
      default_badge_text: "[AI分身代回]",
    },
    refresh() {},
  });
  const shown = badge(true, "[AI分身代回]");
  assert.match(shown, /已显示.*aria-checked="true".*自定义标签文案.*\[AI分身代回\] 收到，我看完同步你。/);
  assert.match(shown, /保存设置.*恢复默认/);
  assert.match(badge(true, "【合成示例】"), /【合成示例】 收到，我看完同步你。/);
  const hidden = badge(false, "【合成示例】");
  assert.match(hidden, /已隐藏.*aria-checked="false".*不拼接标签/);
  assert.doesNotMatch(hidden, /【合成示例】 收到/);
  assert.match(badge(true, "  "), /开启时文案不能为空/);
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

const { GraphHeading } = await vite.ssrLoadModule("/src/Graph.tsx");
const { ECPortal } = await vite.ssrLoadModule("/src/EnterpriseContextCard.tsx");
const { ECEditor } = await vite.ssrLoadModule(
  "/src/graph/EnterpriseGraphPanel.tsx",
);
const { ECJsonForm, ECJsonInput, ECConnectorForm, importedFields, initDraft, payload } =
  await vite.ssrLoadModule("/src/graph/ECConnectorForm.tsx");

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
const ecStatus = {
  ...ecConfig,
  connection_state: "not_configured",
  token_stores: [],
  denied_servers_present_locally: [],
  warnings: [],
  oauth_guide: { agy_installed: true },
};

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

test("EC 表单默认 OAuth 和 Streamable HTTP，授权状态与代回开关独立", () => {
  for (const [state, label] of [
    ["not_configured", "未配置"],
    ["needs_reauth", "需重新授权"],
    ["connected", "已连接"],
  ]) {
    const status = {
      ...ecStatus,
      connection_state: state,
      token_expires_at:
        state === "not_configured" ? null : "2030-01-02T03:04:05+08:00",
    };
    const html = render(ECEditor, { config: ecConfig, status });
    assert.ok(html.includes(label));
    if (state !== "not_configured")
      assert.match(html, /北京时间.*2030-01-02 03:04:05/);
    assert.match(
      html,
      /OAuth 授权.*刷新状态.*填写配置.*JSON 配置.*名称.*描述.*传输方式/,
    );
    assert.match(
      html,
      /value="streamable_http" selected=""[^<]*Streamable HTTP.*SSE（兼容）.*请求地址/,
    );
    assert.match(
      html,
      /API-Key 认证.*checked=""[^>]*value="oauth".*OAuth 认证/,
    );
    assert.match(
      html,
      /请求头（Headers）.*添加一行.*连接器检测.*保存\/连接.*重新加载工具.*尚未加载工具/,
    );
    assert.match(
      html,
      /服务白名单.*服务黑名单.*contextui.*工具白名单.*工具黑名单.*personal_context_search/,
    );
  }
});

test("EC 未填直连地址时显示本机注册和授权来源，隐藏注册地址", () => {
  const status = {
    ...ecStatus,
    server_registered_in_agy: true,
    server_url_configured: false,
    resolved_server_configured: true,
    resolved_server_url: "https://mcp.example.org/context",
    denied_servers_present_locally: ["contextui"],
    connection_state: "connected",
  };
  const html = render(ECEditor, { config: ecConfig, status });
  assert.match(html, /已连接.*已注册.*未设置直连地址.*本机 agy 注册地址检查授权.*已隔离本机黑名单服务/);
  assert.ok(!html.includes(status.resolved_server_url));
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
