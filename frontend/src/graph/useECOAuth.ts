import type { EnterpriseContextStatus } from "../ui";
import { useOAuthFlow } from "../mcp/useOAuthFlow";
export { openOAuth, watchOAuth, clearOAuth } from "../mcp/useOAuthFlow";

export function useECOAuth(
  status: EnterpriseContextStatus,
  refresh: () => void,
  onAuthorized?: () => void,
  onDisconnected?: () => void,
) {
  return useOAuthFlow(status, refresh, onAuthorized, onDisconnected);
}
