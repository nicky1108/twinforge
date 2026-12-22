import { useEffect, useRef, useState } from "react";
import {
  api,
  notify,
  type ECOAuthStartResult,
  type EnterpriseContextStatus,
} from "../ui";

const path = "context/ec/oauth/";

export async function openOAuth() {
  const result = await api<ECOAuthStartResult>(path + "start", "POST", {
    redirect_origin: location.origin,
  });
  const popup = window.open(
    result.authorization_url,
    "twinforge-ec-oauth",
    "width=640,height=760,resizable=yes,scrollbars=yes",
  );
  return {
    expires: result.expires_at_ms,
    fallbackUrl: popup ? "" : result.authorization_url,
  };
}

export function clearOAuth() {
  return api(path + "disconnect", "POST", {});
}

export function watchOAuth(
  workspace: string,
  expires: number,
  refresh: () => void,
  finish: (ok: boolean, message?: string) => void,
) {
  function stop() {
    window.clearInterval(timer);
    window.removeEventListener("message", receive);
  }
  function receive(event: MessageEvent) {
    const data = event.data;
    if (
      event.origin !== location.origin ||
      data?.type !== "twinforge:ec-oauth-callback" ||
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

export function useECOAuth(
  status: EnterpriseContextStatus,
  refresh: () => void,
  onAuthorized?: () => void,
  onDisconnected?: () => void,
) {
  const [pending, setPending] =
    useState<Awaited<ReturnType<typeof openOAuth>>>();
  const [busy, setBusy] = useState(false);
  const waiting = useRef(false);
  const previous = useRef(status);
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
      if (previous.current !== status || pending) waiting.current = true;
    } else if (waiting.current && previous.current !== status) {
      if (auth?.state === "authorized" && !auth.last_error) finish(true);
      else if (auth?.last_error) finish(false, auth.last_error);
      else {
        waiting.current = false;
        setPending(undefined);
      }
    }
    previous.current = status;
  });

  useEffect(() => {
    if (!expires || expires <= Date.now()) return;
    waiting.current = true;
    return watchOAuth(
      status.twin_id,
      expires,
      () => handlers.current.refresh(),
      (ok, message) => handlers.current.finish(ok, message),
    );
  }, [status.twin_id, expires]);

  async function startOAuth() {
    setBusy(true);
    try {
      const next = await openOAuth();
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
      await clearOAuth();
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
