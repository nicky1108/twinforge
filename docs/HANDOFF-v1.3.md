---
project: twinforge
stage: READY_FOR_REVIEW
updated_at: 2026-12-22 00:56 +08:00
updated_by: Linux / Codex
next_owner: agy
ttl_days: 7
---

# TwinForge v1.3 交接单

## 1. 当前进度

钉钉 dws 与飞书 lark-cli 已接入工作区、静默窗、独占绑定和审计。个人图谱可在线切换本地目录，支持 Agent 启动后自动梳理、手动梳理和只读建议。控制台、内嵌静态资源、使用说明及离线测试已更新。

## 2. 下一步

由 agy 复核以下验收点。

1. 在隔离工作区核对 CLI 卡片的安装、授权、账号选择、重连、绑定提示和事件计数。检查未绑定或 Agent 停止时的审计记录。
2. 使用虚构目录核对图谱切换、重建、切换模型、梳理前后的正文和已确认关系。核对总览的就绪数和实体数。
3. 在具备浏览器运行权限的环境复核桌面与窄屏交互。真实平台联调使用获授权的测试账号。

## 3. 已做决定

- CLI 只管理传输，账号凭据继续由本机 CLI 管理。断开或更换账号时取消该通道尚未外发的待处理批次。停服保留启用设置。
- 自动梳理默认开启，使用 graph_model，示例只读。为保留原有空目录注册行为，新建工作区时隐式启动的演示 Mock 不写入图谱。后续启动及手动梳理可以生成演示内容。
- 实体页按标记增量更新，推断关系只追加。文件通过同目录临时文件原子替换。已有同名洞察文件保留标记外内容，非本项目的同名 JSON 文件拒绝覆盖。

## 4. 验证结果

- 仓库根目录执行 `.venv/bin/pytest -q`，368 项全部通过。原有 249 项，新增 82 项。
- `.venv/bin/ruff check .`、`.venv/bin/ruff format --check .`、`.venv/bin/pip check`、`git diff --check` 通过。
- frontend 中 `npm test` 通过 3 项 React 渲染测试，`npm run build` 通过 TypeScript 检查和 Vite 生产构建。
- 隔离 HTTP 测试确认静态资源与入口一致。两个临时 CLI 进程共收到 2 条合成事件。启动 Mock 后生成 2 个实体、1 条关系及 2 个报告，重建无告警，重启恢复成功。示例目录未改动。

## 5. 分支和提交

仓库 twinforge，分支 main，基线 aa015d6。工作区未暂存、未提交。主要变更位于 backend/twinforge 的 connectors、context、agents、runtime、api、config、privacy、silence 及 web_static，另有 backend/tests、frontend 和 README。合并时请一并纳入新文件和旧散列资源的删除记录。

## 6. 阻塞项与风险

自动化验收已通过。沙箱禁止浏览器进程所需的套接字操作，未完成浏览器实操。CLI 使用离线脚本，未安装外部工具或连接真实账号。使用外部模型时，梳理请求会包含脱敏后的工作区材料。

## 7. 流程签核记录

- [x] 已按 v1.3 技术设计实施
- [x] Codex 本地自测与生产构建完成
- [ ] agy 验收与合并
