import { useState, type RefObject } from "react";
import { ChevronDown, Eye, EyeOff } from "lucide-react";
import { TokenStatus, type TokenSource } from "../ui";

export function MATokenFields({
  source,
  input,
  envName,
  tokenError,
  onCancelChange,
  onClear,
}: {
  source: TokenSource;
  input: RefObject<HTMLInputElement | null>;
  envName: string;
  tokenError: string;
  onCancelChange: () => void;
  onClear: () => void;
}) {
  const [replacing, setReplacing] = useState(false);
  const [visible, setVisible] = useState(false);
  const [env, setEnv] = useState(envName);
  const saved = source === "local_encrypted";
  const damaged = source === "none" && !!tokenError;
  const editing = !damaged && (!saved || replacing);
  return (
    <div className="ma-token">
      <div className="row wrap kb-between">
        <div className="row wrap">
          <b>Token</b>
          {damaged ? (
            <small role="alert">{tokenError}</small>
          ) : !saved && (env || "MA_WORKSPACE_TOKEN") !== envName ? (
            <small>变量名已变化，请测试连接以确认来源</small>
          ) : (
            <TokenStatus source={source} />
          )}
        </div>
        {(saved || damaged) && (
          <div className="row">
            {saved && (
              <button
                type="button"
                className="link"
                onClick={() => {
                  if (replacing) onCancelChange();
                  setVisible(false);
                  setReplacing(!replacing);
                }}
              >
                {replacing ? "取消更换" : "更换"}
              </button>
            )}
            {!replacing && (
              <button
                type="button"
                className="link credential-note"
                onClick={onClear}
              >
                清除
              </button>
            )}
          </div>
        )}
      </div>
      {editing && (
        <>
          <div className="ma-token-input">
            <input
              ref={input}
              name="ma_token"
              aria-label="Workspace Token"
              type={visible ? "text" : "password"}
              maxLength={4096}
              autoComplete="new-password"
              autoCapitalize="none"
              spellCheck={false}
              autoFocus={replacing}
              placeholder={
                saved ? "输入新 Token，留空不修改" : "输入 Workspace Token"
              }
            />
            <button
              type="button"
              className="ghost icon"
              aria-label={visible ? "隐藏 Token" : "显示 Token"}
              onClick={() => setVisible(!visible)}
            >
              {visible ? <EyeOff /> : <Eye />}
            </button>
          </div>
          <small>测试连接不会保存 Token。保存链接后在本机加密存储，不回显。</small>
        </>
      )}
      <details>
        <summary>
          <ChevronDown size={15} />
          高级选项 · 环境变量
        </summary>
        <label>
          Token 环境变量名（token_env_var）
          <input
            name="env"
            value={env}
            placeholder="MA_WORKSPACE_TOKEN"
            pattern="[A-Z_][A-Z0-9_]*"
            maxLength={64}
            spellCheck={false}
            onChange={(e) => setEnv(e.target.value)}
          />
          <small>
            未保存本地 Token 时回退到服务端环境变量，默认 MA_WORKSPACE_TOKEN。
            此处只填写变量名。
          </small>
        </label>
      </details>
    </div>
  );
}
