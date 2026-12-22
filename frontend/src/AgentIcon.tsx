import { useId, type ReactNode } from "react";

type AgentMark = {
  background: string;
  gradient?: string[];
  mark: ReactNode;
};

const icons: Record<string, AgentMark> = {
  agy: {
    background: "linear-gradient(145deg, #f3faff, #eeebff)",
    gradient: ["#15bbf4", "#3877ff", "#8845ed", "#df75d9"],
    mark: (
      <path d="M19.2 5.9a.82.82 0 0 1 1.6 0C22.2 13.3 26.7 17.8 34.1 19.2a.82.82 0 0 1 0 1.6C26.7 22.2 22.2 26.7 20.8 34.1a.82.82 0 0 1-1.6 0C17.8 26.7 13.3 22.2 5.9 20.8a.82.82 0 0 1 0-1.6C13.3 17.8 17.8 13.3 19.2 5.9Z" />
    ),
  },
  codex: {
    background: "linear-gradient(145deg, #292e38, #0c0f15)",
    mark: (
      <g fill="none" stroke="#fff" strokeWidth="1.8" strokeLinejoin="round">
        {[0, 60, 120, 180, 240, 300].map((angle) => (
          <path
            key={angle}
            transform={`rotate(${angle} 20 20)`}
            d="M16.1 22.25v-9l5.4-3.12a5.82 5.82 0 0 1 8.49 6.69"
          />
        ))}
      </g>
    ),
  },
  "claude-code": {
    background: "linear-gradient(145deg, #fff8f1, #ffede4)",
    mark: (
      <path
        fill="#D97757"
        d="M19.7 16 21 6.4a1.3 1.3 0 0 1 2.6.4L22 15.5l5.8-6.8c1.9-2.2 4.4.1 2.7 2.2l-6.2 7.3 9-1.4a1.1 1.1 0 1 1 .4 2.2l-9.4 2 9.2.4a1.4 1.4 0 1 1-.4 2.8L24 22.3l6.9 6.1a.9.9 0 1 1-1.2 1.3l-6.2-5.3 4.1 7a1.2 1.2 0 1 1-2.1 1.1L21 24.6l-.8 9a1.3 1.3 0 0 1-2.6-.3l1.5-9.4-6.2 8.4a1.2 1.2 0 1 1-1.9-1.5l6.7-8-8.5 5.7a1.2 1.2 0 1 1-1.3-2l8.7-5.4-10.5-.4a1.1 1.1 0 0 1 .1-2.2l10.4.6-8.3-6.4c-1.8-1.5.1-3.8 2-2.5l7 6.3-5.2-9.6c-1-2.1 2.1-3.3 3.1-1.2Z"
      />
    ),
  },
  opencode: {
    background: "linear-gradient(145deg, #fafafa, #eeeff2)",
    mark: (
      <>
        <path
          fill="#1d1c21"
          fillRule="evenodd"
          d="M10 8h20v24H10ZM15 13v14h10V13Z"
        />
        <path fill="#a6a6ae" d="M15 18h10v9H15Z" />
      </>
    ),
  },
  hermes: {
    background: "linear-gradient(145deg, #edfaff, #e8edff)",
    gradient: ["#0cb5d2", "#365ad5", "#332b93"],
    mark: (
      <>
        {[1, -1].map((side) => (
          <path
            key={side}
            transform={`translate(20 0) scale(${side} 1)`}
            d="M2.2 16.5C4 12.8 9.2 12 16.9 8.3c-.4 3.8-2.6 5.6-6.7 7.1L3 18.3ZM3.6 20l10-4c-1 3.3-3.1 4.8-8.4 6.3ZM6 23.9l5-2c-1.4 3.6-4.3 5.7-8.8 6.4Z"
          />
        ))}
        <path fill="#3846ae" d="m20 17 3.5 7-3.5 8.5-3.5-8.5Z" />
        <path fill="#df9f31" d="m20 7 3 4-3 4-3-4Z" />
      </>
    ),
  },
  dsh: {
    background: "linear-gradient(145deg, #26afff, #0877f6 65%, #125ada)",
    mark: (
      <>
        <path fill="#fff" d="M7 10.5 21.8 19l-11 10.5-2.7-2.8 7.1-7-5-3Z" />
        <path fill="#d5f6ff" d="M20.5 26H32l-1.5 3.5H19Z" />
      </>
    ),
  },
  codebuddy: {
    background: "linear-gradient(145deg, #e8faff, #eaf2ff)",
    gradient: ["#493bff", "#0960ec", "#00c8d5"],
    mark: (
      <path d="M16 6.7v5.6l-7.2 4.2v7l7.2 4.2v5.6L5.6 27.2A3.2 3.2 0 0 1 4 24.4v-8.8a3.2 3.2 0 0 1 1.6-2.8Zm8 0 10.4 6.1a3.2 3.2 0 0 1 1.6 2.8v8.8a3.2 3.2 0 0 1-1.6 2.8L24 33.3v-5.6l7.2-4.2v-7L24 12.3ZM17.8 12l7.7 5.4q2.7 1.8-.1 3.5l-4.6 2.5 1.4 4.6-7.7-5.4q-2.7-1.8.1-3.5l4.6-2.5Z" />
    ),
  },
  qoder: {
    background: "linear-gradient(140deg, #392c6b, #171831 78%)",
    mark: (
      <>
        <path
          fill="#f8f6ff"
          fillRule="evenodd"
          d="M16.6 7.7a7 7 0 0 1 6.8 0l6.2 3.5a6 6 0 0 1 3 5.2V30a2.8 2.8 0 0 1-4.2 2.4l-2.9-1.7-2.1 1.2a7 7 0 0 1-6.8 0l-6.2-3.5a6 6 0 0 1-3-5.2v-6.8a6 6 0 0 1 3-5.2ZM12.5 19.7a7.5 7.5 0 1 0 15 0 7.5 7.5 0 1 0-15 0Z"
        />
        <path
          fill="#47ead4"
          d="M20 27.2a7.5 7.5 0 0 0 5.5-2.4l7.1 4V30a2.8 2.8 0 0 1-4.2 2.4l-2.9-1.7-2.1 1.2Q21.8 32.8 20 32.8Z"
        />
        <path
          fill="#74f4e3"
          d="M20 13.8q.8 5.1 5.7 5.9Q20.8 20.5 20 25.6q-.8-5.1-5.7-5.9 4.9-.8 5.7-5.9Z"
        />
      </>
    ),
  },
  "qwenwork-ma": {
    background: "linear-gradient(145deg, #f5f2ff, #eae7ff)",
    mark: (
      <>
        <path fill="#6446ef" d="M13.4 16.2h13.2L20 27.6Z" />
        {["#6840ed", "#4d55ec", "#7953fb"].map((color, index) => (
          <path
            key={color}
            transform={`rotate(${index * 120} 20 20)`}
            fill={color}
            fillRule="evenodd"
            d="M12 13.07 16 6.14h4l2 3.47h8l2 3.46-2 3.47H14Zm.7 0L16 7.35l1.65 2.86-1.65 2.86h15.3l-1.65 2.86H14.35Z"
          />
        ))}
      </>
    ),
  },
  mock: {
    background: "linear-gradient(145deg, #f4f8ff, #e3eaf6)",
    mark: (
      <>
        <path
          d="M15 7h10m-8 0v9L9 28a3 3 0 0 0 2.6 4.5h16.8A3 3 0 0 0 31 28l-8-12V7"
          fill="#fff"
          stroke="#435778"
          strokeWidth="2.6"
          strokeLinejoin="round"
          strokeLinecap="round"
        />
        <path fill="#6787b4" d="M16.4 22.3c3.2-1.9 4 1.5 8.3 1.3l4 6H11.5Z" />
        <circle cx="19" cy="26.5" r="1.25" fill="#fff" />
        <circle cx="21" cy="19.5" r="1.4" fill="#6787b4" />
      </>
    ),
  },
  generic: {
    background: "linear-gradient(145deg, #f5f4ff, #e9eaff)",
    mark: (
      <g fill="#5954ce">
        <circle cx="20" cy="8.5" r="2.5" />
        <path d="M18.8 10h2.4v5h-2.4ZM6 19h28v7H6Z" />
        <rect x="9" y="13" width="22" height="18" rx="6" />
        <path
          stroke="white"
          strokeWidth="3"
          strokeLinecap="round"
          d="M16 20.5v3m8-3v3"
        />
      </g>
    ),
  },
};

export function AgentIcon({ agentId }: { agentId: string }) {
  // A card and its open dialog may paint the same gradient at the same time.
  const paintId = useId();
  const key = Object.hasOwn(icons, agentId) ? agentId : "generic";
  const { background, gradient, mark } = icons[key];
  return (
    <span
      className="agent-icon"
      data-agent-icon={key}
      aria-hidden="true"
      style={{ background }}
    >
      <svg
        viewBox="0 0 40 40"
        focusable="false"
        fill={gradient && `url(#${paintId})`}
      >
        {gradient && (
          <defs>
            <linearGradient id={paintId} x1=".15" y1=".15" x2=".85" y2=".85">
              {gradient.map((color, index) => (
                <stop
                  key={color}
                  offset={index / (gradient.length - 1)}
                  stopColor={color}
                />
              ))}
            </linearGradient>
          </defs>
        )}
        {mark}
      </svg>
    </span>
  );
}
