/** The routing policy as the engine gives it, and small changes to it. */
import type { Schemas } from '@nexgile/api-client';

export type Overview = Schemas['PolicyOverview'];
export type VersionView = Schemas['PolicyVersionView'];
export type DraftView = Schemas['PolicyDraftView'];
export type Review = Schemas['DraftReview'];
export type Comparison = Schemas['PolicyComparison'];
export type Words = Schemas['PolicyWords'];
export type Policy = Schemas['RoutingPolicy'];
export type Task = Policy['tasks'][number];
export type Limit = Policy['limits'][number];
export type Sign = Policy['task_rules'][number];
export type Rule = Policy['rules'][number];
export type HardCase = Policy['hard_cases'][number];
export type AnswerCheck = HardCase['checks'][number];
export type Match = Rule['when'];

/** An empty list means every value. */
export const EVERY_REQUEST: Match = {
  agents: [],
  tasks: [],
  data_classes: [],
  regions: [],
  user_groups: [],
};

export const EMPTY_POLICY: Policy = {
  schema: 'nx.policy/v1',
  tasks: [],
  data_classes: [],
  regions: [],
  user_groups: [],
  limits: [],
  task_rules: [],
  rules: [],
  fallback: { repeats: 1, start_seconds: 300, total_seconds: 1800 },
  conversation_minutes: 60,
  hard_cases: [],
};

export const newId = (part: string) => `${part}-${crypto.randomUUID()}`;

/** Put `part` in the place of the one with its ID, or at the end. */
export function withPart<T extends { id: string }>(list: readonly T[], part: T): T[] {
  return list.some((old) => old.id === part.id)
    ? list.map((old) => (old.id === part.id ? part : old))
    : [...list, part];
}

export function moved<T>(list: readonly T[], index: number, by: -1 | 1): T[] {
  const next = [...list];
  const [part] = next.splice(index, 1);
  if (part !== undefined) next.splice(index + by, 0, part);
  return next;
}
