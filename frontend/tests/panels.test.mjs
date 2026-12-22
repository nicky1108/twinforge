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
