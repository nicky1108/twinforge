import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type PointerEvent,
} from "react";
import {
  Maximize2,
  Minimize2,
  Minus,
  Plus,
  Scan,
  type LucideIcon,
} from "lucide-react";
import { Select, trapFocus } from "../ui";

export type Point = { x: number; y: number };
export type Size = { width: number; height: number };
export type Legend = { label: string; color: string }[];
const home = { x: 0, y: 0, scale: 1 };

function zoom(view: typeof home, factor: number, at: Point = home) {
  const scale = Math.max(0.3, Math.min(4, view.scale * factor));
  const ratio = scale / view.scale;
  return {
    scale,
    x: at.x + (view.x - at.x) * ratio,
    y: at.y + (view.y - at.y) * ratio,
  };
}

export function Overlay({
  label,
  className,
  close,
  children,
}: {
  label: string;
  className: string;
  close: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return (
    <dialog
      ref={ref}
      className={"graph-overlay " + className}
      aria-label={label}
      onKeyDown={(e) => trapFocus(e.currentTarget, e)}
      onCancel={(e) => {
        e.preventDefault();
        e.stopPropagation();
        close();
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) close();
      }}
    >
      {children}
    </dialog>
  );
}

export function MapPanel({
  title,
  icon: Icon,
  count,
  children,
}: {
  title: string;
  icon: LucideIcon;
  count: string;
  children: ReactNode;
}) {
  const [full, expand] = useState(false);
  const content = (
    <>
      <header>
        <h2>
          <Icon />
          {title}
          <span>{count}</span>
        </h2>
        <button className="ghost map-expand" onClick={() => expand(!full)}>
          {full ? <Minimize2 /> : <Maximize2 />}
          {full ? "退出全屏" : "全屏"}
        </button>
      </header>
      {children}
    </>
  );
  return (
    <section className="graph-panel" aria-label={title}>
      {full ? (
        <Overlay className="map-full" label={title} close={() => expand(false)}>
          <div className="graph-panel">{content}</div>
        </Overlay>
      ) : (
        content
      )}
    </section>
  );
}

export function Quantity({
  label,
  values,
  limit,
  setLimit,
}: {
  label: string;
  values: number[];
  limit: number;
  setLimit: (n: number) => void;
}) {
  return (
    <label className="map-quantity">
      {label}
      <Select
        label={label}
        choices={{
          0: "全部",
          ...Object.fromEntries(values.map((n) => [n, String(n)])),
        }}
        value={String(limit)}
        onChange={(v) => setLimit(Number(v))}
      />
    </label>
  );
}

export function MapNode({
  at,
  name,
  action,
  children,
  onHighlight,
}: {
  at: Point;
  name: string;
  action?: () => void;
  children: ReactNode;
  onHighlight?: (active: boolean) => void;
}) {
  return (
    <g
      transform={`translate(${at.x} ${at.y})`}
      className="map-node"
      role={action ? "button" : "img"}
      tabIndex={action ? 0 : undefined}
      aria-label={name}
      onClick={action}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          action?.();
        }
      }}
      onPointerEnter={() => onHighlight?.(true)}
      onPointerLeave={() => onHighlight?.(false)}
      onFocus={() => onHighlight?.(true)}
      onBlur={() => onHighlight?.(false)}
    >
      <title>{name}</title>
      <g className="map-shape">{children}</g>
    </g>
  );
}

// The SVG uses CSS pixels and an origin at the center. Zoom keeps the point
// under the cursor fixed. Fit resets both zoom and pan to the measured layout.
export function Canvas({
  label,
  legend = [],
  children,
}: {
  label: string;
  legend?: Legend;
  children: (size: Size) => ReactNode;
}) {
  const ref = useRef<SVGSVGElement>(null);
  const drag = useRef<{ start: Point; origin: Point; pointer: number } | null>(
    null,
  );
  const moved = useRef(false);
  const [view, setView] = useState(home);
  const [size, resize] = useState<Size>({ width: 0, height: 0 });
  // Only the viewport transform changes during a drag or wheel gesture.
  const scene = useMemo(
    () => (size.width > 0 && size.height > 0 ? children(size) : null),
    [children, size],
  );
  useEffect(() => {
    const svg = ref.current!;
    const observer = new ResizeObserver(([{ contentRect }]) => {
      resize({ width: contentRect.width, height: contentRect.height });
      setView(home);
    });
    observer.observe(svg);
    function wheel(event: WheelEvent) {
      event.preventDefault();
      const rect = svg.getBoundingClientRect();
      const delta = event.deltaY * (event.deltaMode === 1 ? 16 : 1);
      setView((current) =>
        zoom(
          current,
          Math.exp(-Math.max(-200, Math.min(200, delta)) * 0.0018),
          {
            x: event.clientX - rect.left - rect.width / 2,
            y: event.clientY - rect.top - rect.height / 2,
          },
        ),
      );
    }
    svg.addEventListener("wheel", wheel, { passive: false });
    return () => {
      observer.disconnect();
      svg.removeEventListener("wheel", wheel);
    };
  }, []);
  function start(e: PointerEvent<SVGSVGElement>) {
    if (e.button !== 0 || !e.isPrimary) return;
    moved.current = false;
    drag.current = {
      start: { x: e.clientX, y: e.clientY },
      origin: view,
      pointer: e.pointerId,
    };
  }
  function move(e: PointerEvent<SVGSVGElement>) {
    const state = drag.current;
    if (!state || state.pointer !== e.pointerId) return;
    const dx = e.clientX - state.start.x,
      dy = e.clientY - state.start.y;
    if (!moved.current && Math.hypot(dx, dy) < 4) return;
    if (!moved.current) e.currentTarget.setPointerCapture(e.pointerId);
    moved.current = true;
    setView((v) => ({ ...v, x: state.origin.x + dx, y: state.origin.y + dy }));
  }
  function end() {
    drag.current = null;
  }
  return (
    <div className="network">
      <svg
        ref={ref}
        className="map-svg"
        aria-label={label}
        role="group"
        onPointerDown={start}
        onPointerMove={move}
        onPointerUp={end}
        onPointerLeave={end}
        onPointerCancel={end}
        onLostPointerCapture={end}
        onClickCapture={(e) => {
          if (moved.current) e.stopPropagation();
        }}
      >
        {scene && (
          <g
            transform={`translate(${size.width / 2 + view.x} ${size.height / 2 + view.y}) scale(${view.scale})`}
          >
            {scene}
          </g>
        )}
      </svg>
      <div className="map-footer">
        {legend.length > 0 && (
          <div className="map-legend">
            {legend.map(({ label, color }) => (
              <span key={label}>
                <i style={{ backgroundColor: color }} />
                {label}
              </span>
            ))}
          </div>
        )}
        <div className="map-zoom">
          <button
            className="icon ghost"
            aria-label="缩小"
            title="缩小"
            disabled={view.scale <= 0.3}
            onClick={() => setView((v) => zoom(v, 1 / 1.2))}
          >
            <Minus />
          </button>
          <output>{Math.round(view.scale * 100)}%</output>
          <button
            className="icon ghost"
            aria-label="放大"
            title="放大"
            disabled={view.scale >= 4}
            onClick={() => setView((v) => zoom(v, 1.2))}
          >
            <Plus />
          </button>
          <button
            className="icon ghost"
            aria-label="适应窗口"
            title="适应窗口"
            onClick={() => setView(home)}
          >
            <Scan />
          </button>
        </div>
      </div>
    </div>
  );
}
