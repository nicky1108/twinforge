import type { ECOAuthStatus } from "../ui";

export type ExtensionSummaryMap = {
  twin_id: string;
  items: Record<
    string,
    {
      supports_mcp_sync: boolean;
      supports_skills_install: boolean;
      mcp_synced_count: number;
      mcp_external_count: number;
      skills_installed_count: number;
      skills_error?: boolean;
      mcp_error?: boolean;
    }
  >;
};
export type Scope = "global" | "workspace";
export const scopes = { workspace: "工作区", global: "全局" };
export const transports = {
  "streamable-http": "Streamable HTTP",
  sse: "SSE",
  stdio: "stdio",
};
export const authTypes = {
  none: "无鉴权",
  bearer: "Bearer Token",
  api_key: "API Key Header",
  oauth: "OAuth 2.0 认证",
};
export type Probe = {
  ok: boolean;
  message: string;
  latency_ms: number;
  tools: { name: string; description: string }[];
  oauth_discovery?: {
    authorization_servers: string[];
    scopes_supported: string[];
  };
};
export type Entry = {
  id: string;
  display_name: string;
  scope: Scope;
  description: string;
  enabled: boolean;
};
export type Mcp = Entry & {
  transport: keyof typeof transports;
  url: string;
  command: string;
  args: string[];
  env_refs: Record<string, string>;
  auth_type: keyof typeof authTypes;
  api_key_header: string;
  secret_configured: boolean;
  headers: { name: string; configured?: boolean }[];
  oauth?: ECOAuthStatus;
  last_probe?: Probe;
};
export type McpRow = Mcp & {
  sync_status: "synced" | "outdated" | "external" | "not_synced";
  unregistered?: boolean;
  config_path?: string;
};
export type Mcps = {
  twin_id: string;
  supports_mcp_sync: boolean;
  config_path: string;
  items: McpRow[];
};
export type CustomSkill = Entry & { kind: "skill"; instructions: string };
export type SkillStatus =
  "installed" | "external" | "downloaded" | "not_installed";
export type Skill = {
  skill_id: string;
  name: string;
  description: string;
  source: string;
  source_type: "registry" | "skills_sh" | "external";
  status: SkillStatus;
  installed_path?: string;
  files_count: number;
  is_shared_dir: boolean;
  in_compat_dir: boolean;
  managed_by_twinforge: boolean;
  needs_update: boolean;
  registry_entry?: CustomSkill;
  in_library: boolean;
};
export type Skills = {
  primary_dir: string;
  compat_dirs: string[];
  supports_skills_install: boolean;
  items: Skill[];
};
export type HubItem = {
  skill_id: string;
  source: string;
  name: string;
  installs: number;
  is_official: boolean;
  agent_status?: SkillStatus;
};
export function registryPath(e: Entry) {
  return "registry/" + e.scope + "/" + e.id;
}
