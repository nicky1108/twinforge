import type { SourceStatus } from "../ui";

export interface Entity {
  id: string;
  name: string;
  type: string;
  aliases: string[];
  rel_path: string;
  body: string;
}

export interface Edge {
  subject_id: string;
  object_id: string;
  predicate: string;
  evidence: string;
}

export interface Detail extends Entity {
  summary: string;
  relations: (Edge & Pick<Entity, "id" | "name" | "type">)[];
}

export interface Participant {
  id: string;
  name: string;
  initial: string;
  role_group: "owner" | "superior" | "subordinate" | "customer" | "peer";
  role_label: string;
  color: string;
  title: string;
}

export type Person = Detail & Participant;
export type Bucket = "todo" | "watch" | "done";
export type Habit = "expression" | "pace" | "decision" | "focus";
export type Branch =
  "milestones" | "decisions" | "risks" | "tasks" | "participants";

export interface Entry {
  id: string;
  title: string;
  summary: string;
  tag: string;
  entity_id: string;
  entity_name: string;
  updated_at: string;
  source?: string;
  source_label?: string;
  clickable?: boolean;
}

export interface Project extends Detail {
  kind: "project" | "customer";
  status: string;
  participants: Participant[];
  milestones: Entry[];
  decisions: Entry[];
  risks: Entry[];
  tasks: Entry[];
}

export interface HabitCard {
  key: Habit;
  title: string;
  text: string;
  full_text?: string;
  source?: string;
  source_label?: string;
  is_empty?: boolean;
}

export interface Workbench {
  habits: HabitCard[];
  owner_resolution?: { owner_id: string; owner_name: string; method: string; hint: string };
  style_profile?: { summary: string; has_custom_style: boolean; sources: SourceStatus[]; updated_at: string };
  ledger_meta?: { bucket_totals?: Record<Bucket, number>; sources: SourceStatus[]; total_before_limit: number; truncated: boolean };
  people: { owner: Person; nodes: Person[]; edges: Edge[] };
  projects: { owner: Person; items: Project[]; customers: Project[] };
  ledger: { updated_at: string } & Record<Bucket, Entry[]>;
  entity_stats: Record<string, number>;
}

export const kinds: Record<string, string> = {
  person: "人物",
  people: "人物",
  owner: "本人",
  org: "客户组织",
  orgs: "客户组织",
  organization: "客户组织",
  customer: "客户组织",
  project: "项目",
  projects: "项目",
  knowledge: "知识",
  topic: "主题",
  source: "来源",
  task: "任务",
  item: "事项",
};
