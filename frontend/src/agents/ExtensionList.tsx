import { Children, type ReactNode } from "react";
import { Empty } from "../ui";

export type Operation = () => Promise<string>;
export type Actions = {
  busy: boolean;
  run: (operation: Operation) => void;
  confirm: (title: string, message: string, operation: Operation) => void;
};

export function ExtensionList({
  kind,
  headings,
  children,
}: {
  kind: string;
  headings: string[];
  children: ReactNode;
}) {
  return (
    <div className={"ext-list ext-" + kind}>
      <div className="ext-list-head">
        {headings.map((label) => (
          <span key={label}>{label}</span>
        ))}
      </div>
      {Children.count(children) ? children : <Empty>暂无匹配结果</Empty>}
    </div>
  );
}
