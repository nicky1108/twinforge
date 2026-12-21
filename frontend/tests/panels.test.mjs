import assert from "node:assert/strict";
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
