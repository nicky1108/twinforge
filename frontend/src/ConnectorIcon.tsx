import { useId, type ReactNode } from "react";

type ConnectorMark = {
  background: string;
  gradient: [string, string];
  mark: ReactNode;
};

const icons: Record<string, ConnectorMark> = {
  dingtalk: {
    background: "linear-gradient(145deg, #1b9cff, #0076ff 68%, #005ae6)",
    gradient: ["#fff", "#fff"],
    mark: (
      <path d="M7 6.6 31.4 12c1.7.4 1.9 1.5 1 3l-6.8 10.2 2.8.4-10.1 8.2 2.4-7-4.3-.8 3.7-5-6.6-1.3c-2.1-.5-3.4-2.1-3.9-4.3l11.9 1.9-10.2-3.1C8.6 13.4 7.2 10.6 7 6.6Z" />
    ),
  },
  feishu: {
    background: "linear-gradient(145deg, #ebf9ff, #e2fbf4)",
    gradient: ["#3370ff", "#1456f0"],
    mark: (
      <>
        <path
          d="M5.7 13.1c3.2 1.8 7 2.6 10.7 2.2L26 14l-8.2 8.7c-2.1 2.2-5.3 1.8-7.3-.7-2.2-2.7-3.8-5.8-4.8-8.9Z"
          fill="#00d6b9"
        />
        <path d="M10.5 22c2.6 2.3 5 .9 7.3-1.6L28.6 8.8c1.3-1.4 2.9-1.2 4 .1l2.8 3.6-2.6.3-9.6 14.4c-2.2 3.3-6.4 3.4-9.1.1Z" />
        <path
          d="M11.5 28.9c3.9.5 7.4-1.1 10-4l4.5-5.2 6.3 2.9c-2.5.7-4.2 2.1-6 4.7-3.7 5.5-10 6.3-14.8 1.6Z"
          fill="#1456f0"
        />
      </>
    ),
  },
  wecom: {
    background: "linear-gradient(145deg, #edf5ff, #e6f8f1)",
    gradient: ["#2f7cf6", "#1456f0"],
    mark: (
      <>
        <path d="M9 23.4A9 9 0 0 1 5.5 16c0-5.4 5-9.3 11.3-9.3S28 10.8 28 16s-5 9.5-11.2 9.5l-3.2-.4-5.4 2.6Z" />
        <path
          d="M31.4 29.2 32 33l-4.7-2.1-2.7.3c-5.3 0-9.6-3.5-9.6-8s4.3-8.1 9.6-8.1 9.8 3.6 9.8 8.1a7.5 7.5 0 0 1-3 6Z"
          fill="#10b981"
          stroke="#edf5ff"
          strokeWidth="1.5"
        />
        <g fill="#fff">
          <circle cx="12.8" cy="14.2" r="1.4" />
          <circle cx="19.3" cy="14.2" r="1.4" />
          <circle cx="21.9" cy="22" r="1.3" />
          <circle cx="27.5" cy="22" r="1.3" />
        </g>
      </>
    ),
  },
  simulator: {
    background: "linear-gradient(145deg, #f3f1ff, #e7e5ff)",
    gradient: ["#5954ed", "#6140c8"],
    mark: (
      <>
        <path
          d="M16 14h13a5 5 0 0 1 5 5v6a5 5 0 0 1-3 4.6V34l-6-4h-9a5 5 0 0 1-5-5v-6a5 5 0 0 1 5-5Z"
          fill="#888af7"
        />
        <path d="M11 7h13a5 5 0 0 1 5 5v7a5 5 0 0 1-5 5h-8l-7 5v-5.4A5 5 0 0 1 6 19v-7a5 5 0 0 1 5-5Z" />
        <path
          d="M10 16h4l2-5 3 9 2-4h4"
          stroke="#fff"
          fill="none"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </>
    ),
  },
  generic: {
    background: "linear-gradient(145deg, #f4f6fb, #e7ecf7)",
    gradient: ["#4d5c7c", "#39455e"],
    mark: (
      <>
        <path d="M13 8h14a6 6 0 0 1 6 6v8a6 6 0 0 1-6 6h-8l-8 5v-5.3A6 6 0 0 1 7 22v-8a6 6 0 0 1 6-6Z" />
        {[14, 20, 26].map((x) => (
          <circle key={x} cx={x} cy="18" r="1.6" fill="#fff" />
        ))}
      </>
    ),
  },
};

export function ConnectorIcon({ connectorId }: { connectorId: string }) {
  const paintId = useId();
  const key = Object.hasOwn(icons, connectorId) ? connectorId : "generic";
  const { background, gradient, mark } = icons[key];
  return (
    <span
      className="connector-icon"
      data-connector-icon={key}
      aria-hidden="true"
      style={{ background }}
    >
      <svg viewBox="0 0 40 40" focusable="false" fill={`url(#${paintId})`}>
        <defs>
          <linearGradient id={paintId} x1=".15" y1=".15" x2=".85" y2=".85">
            <stop stopColor={gradient[0]} />
            <stop offset="1" stopColor={gradient[1]} />
          </linearGradient>
        </defs>
        {mark}
      </svg>
    </span>
  );
}
