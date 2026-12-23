import { useEffect, useRef, useState } from "react";
import {
  api,
  notify,
  type ECOAuthStartResult,
  type ECOAuthStatus,
} from "../ui";

type Target = { scope: string; id: string };
const path = (target?: Target) =>
  target
    ? "registry/mcp/" + target.scope + "/" + target.id + "/oauth/"
    : "context/ec/oauth/";
type Status = { oauth?: ECOAuthStatus | null; twin_id: string };

export async function openOAuth(target?: Target) {
  const result = await api<ECOAuthStartResult>(path(target) + "start", "POST", {
    redirect_origin: location.origin,
  });
  const popup = window.open(
    result.authorization_url,
    target ? "twinforge-mcp-oauth" : "twinforge-ec-oauth",
    "width=640,height=760,resizable=yes,scrollbars=yes",
  );
  return {
    expires: result.expires_at_ms,
    fallbackUrl: popup ? "" : result.authorization_url,
  };
}

export function clearOAuth(target?: Target) {
  return api(path(target) + "disconnect", "POST", {});
}

export function watchOAuth(
  workspace: string,
  expires: number,
  refresh: () => void,
  finish: (ok: boolean, message?: string) => void,
  target?: Target,
) {
  function stop() {
    window.clearInterval(timer);
    window.removeEventListener("message", receive);
  }
  function receive(event: MessageEvent) {
    const data = event.data;
    if (
      event.origin !== location.origin ||
      data?.type !==
        (target
          ? "twinforge:mcp-oauth-callback"
          : "twinforge:ec-oauth-callback") ||
      (target &&
        (data.scope !== target.scope ||
          data.id !== target.id ||
          data.workspace !== workspace)) ||
      typeof data.ok !== "boolean" ||
      (workspace && data.workspace && data.workspace !== workspace)
    )
      return;
    stop();
    finish(
      data.ok,
      typeof data.message === "string" ? data.message : undefined,
    );
  }
  const timer = window.setInterval(() => {
    if (Date.now() >= expires) {
      stop();
      finish(false, "授权链接已过期，请重新发起授权");
    } else refresh();
  }, 2000);
  window.addEventListener("message", receive);
  return stop;
}

export function useOAuthFlow(
  status: Status,
  refresh: () => void,
  onAuthorized?: () => void,
  onDisconnected?: () => void,
  target?: Target,
) {
  const [pending, setPending] =
    useState<Awaited<ReturnType<typeof openOAuth>>>();
  const [busy, setBusy] = useState(false);
  const waiting = useRef(false);
  const previous = useRef(status.oauth);
  const auth = status.oauth;
  const expires = pending?.expires ?? auth?.pending_expires_at_ms;
  const handlers = useRef({ finish, refresh });

  function finish(ok: boolean, message?: string) {
    if (!waiting.current) return;
    waiting.current = false;
    setPending(undefined);
    refresh();
    if (ok) {
      notify("OAuth 授权成功");
      onAuthorized?.();
    } else {
      notify(new Error(message || "OAuth 授权未完成"));
    }
  }

  useEffect(() => {
    handlers.current = { finish, refresh };
    if (auth?.state === "authorizing") {
      if (previous.current !== auth || pending) waiting.current = true;
    } else if (waiting.current && previous.current !== auth) {
      if (auth?.state === "authorized" && !auth.last_error) finish(true);
      else if (auth?.last_error) finish(false, auth.last_error);
      else {
        waiting.current = false;
        setPending(undefined);
      }
    }
    previous.current = auth;
  });

  useEffect(() => {
    if (!expires || expires <= Date.now()) return;
    waiting.current = true;
    return watchOAuth(
      status.twin_id,
      expires,
      () => handlers.current.refresh(),
      (ok, message) => handlers.current.finish(ok, message),
      target,
    );
  }, [status.twin_id, expires, target?.scope, target?.id]);

  async function startOAuth() {
    setBusy(true);
    try {
      const next = await openOAuth(target);
      waiting.current = true;
      setPending(next);
      refresh();
    } catch (error) {
      notify(error);
    } finally {
      setBusy(false);
    }
  }

  async function disconnectOAuth() {
    setBusy(true);
    try {
      await clearOAuth(target);
      waiting.current = false;
      setPending(undefined);
      onDisconnected?.();
      notify("已清除本机 OAuth 授权");
      refresh();
    } catch (error) {
      notify(error);
    } finally {
      setBusy(false);
    }
  }

  return {
    startOAuth,
    disconnectOAuth,
    busy,
    fallbackUrl: pending?.fallbackUrl,
  };
}

export function useMcpOAuth(
  scope: string,
  id: string,
  status: Status,
  refresh: () => void,
  onAuthorized: () => void,
  onDisconnected: () => void,
) {
  return useOAuthFlow(status, refresh, onAuthorized, onDisconnected, {
    scope,
    id,
  });
}
