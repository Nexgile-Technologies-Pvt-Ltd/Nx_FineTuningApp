/** The calls about what goes wrong: failures, their themes, and graders that are wrong. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import type { Page } from '@nexgile/ui';
import { engine } from '../../app/engine';
import type { Filter } from './requests';

export type Failure = Schemas['FailedRequest'];
export type Reason = Schemas['FailureReason'];
export type FailureOverview = Schemas['FailureOverview'];
export type Grouping = Schemas['FailureGrouping'];
export type Themes = Schemas['FailureThemes'];
export type Theme = Schemas['FailureTheme'];
export type Plan = Schemas['ThemePlan'];
export type Trend = Schemas['ThemeTrend'];
export type FollowUp = Schemas['FollowUpWork'];
export type Doubt = Schemas['GraderDoubt'];
export type Doubted = Schemas['DoubtedAnswer'];
export type Grader = Schemas['DoubtedGrader'];

type At = { cursor: string | null; limit: number; signal: AbortSignal };

const pageOf = <Row>(found: { items: Row[]; next_cursor?: string | null }): Page<Row> => ({
  items: found.items,
  nextCursor: found.next_cursor ?? null,
});
const pageAt = (at: At) => ({ limit: at.limit, ...(at.cursor ? { cursor: at.cursor } : {}) });
const ofGrouping = (id: string) => ({ params: { path: { grouping_id: id } } });
const ofTheme = (id: string) => ({ params: { path: { theme_id: id } } });

/** What the list of failures can be filtered by. Which answers are failures is fixed. */
function given(filter: Filter) {
  const { agent_id, since, until, model, version_id, line_id, task } = filter;
  const all = { agent_id, since, until, model, version_id, line_id, task };
  return Object.fromEntries(Object.entries(all).filter(([, value]) => value));
}

export function loadFailureOverview(projectId: string, filter: Filter, signal: AbortSignal) {
  return unwrap(
    engine.GET('/api/v1/traces/failures/overview', {
      params: { query: { project_id: projectId, ...given(filter) } },
      signal,
    }),
  );
}

export async function loadFailures(
  projectId: string,
  filter: Filter,
  reason: Reason | null,
  at: At,
): Promise<Page<Failure>> {
  const found = await unwrap(
    engine.GET('/api/v1/traces/failures', {
      params: {
        query: {
          project_id: projectId,
          ...given(filter),
          ...(reason ? { reason } : {}),
          ...pageAt(at),
        },
      },
      signal: at.signal,
    }),
  );
  return pageOf(found);
}

export function startGrouping(projectId: string, filter: Filter) {
  return unwrap(
    engine.POST('/api/v1/traces/groupings', {
      body: { project_id: projectId, filter: given(filter) },
    }),
  );
}

export function loadGroupings(projectId: string, signal: AbortSignal) {
  return unwrap(
    engine.GET('/api/v1/traces/groupings', {
      params: { query: { project_id: projectId } },
      signal,
    }),
  );
}

export function loadThemes(groupingId: string, signal: AbortSignal) {
  return unwrap(
    engine.GET('/api/v1/traces/groupings/{grouping_id}', { ...ofGrouping(groupingId), signal }),
  );
}

export function stopGrouping(groupingId: string) {
  return unwrap(engine.POST('/api/v1/traces/groupings/{grouping_id}/stop', ofGrouping(groupingId)));
}

/** Counts every theme again in the requests that came since then. */
export function countAgain(groupingId: string) {
  return unwrap(
    engine.POST('/api/v1/traces/groupings/{grouping_id}/follow-up', ofGrouping(groupingId)),
  );
}

export function loadTheme(themeId: string, signal: AbortSignal) {
  return unwrap(engine.GET('/api/v1/traces/themes/{theme_id}', { ...ofTheme(themeId), signal }));
}

export async function loadThemeCases(themeId: string, at: At): Promise<Page<Failure>> {
  const found = await unwrap(
    engine.GET('/api/v1/traces/themes/{theme_id}/cases', {
      params: { path: { theme_id: themeId }, query: pageAt(at) },
      signal: at.signal,
    }),
  );
  return pageOf(found);
}

/** An empty name brings the one of the app back. */
export function renameTheme(themeId: string, name: string) {
  return unwrap(
    engine.PUT('/api/v1/traces/themes/{theme_id}/name', { ...ofTheme(themeId), body: { name } }),
  );
}

export function planTheme(themeId: string, plan: Plan | null, note: string) {
  return unwrap(
    engine.PUT('/api/v1/traces/themes/{theme_id}/plan', {
      ...ofTheme(themeId),
      body: { plan, note },
    }),
  );
}

export function splitTheme(themeId: string) {
  return unwrap(engine.POST('/api/v1/traces/themes/{theme_id}/parts', ofTheme(themeId)));
}

export function joinTheme(themeId: string) {
  return unwrap(engine.DELETE('/api/v1/traces/themes/{theme_id}/parts', ofTheme(themeId)));
}

export type ToDoubt = { trace_ids: string[] } | { theme_id: string };

/** Tells the people who write the tests that the grader is wrong, and not the model. */
export function doubtGrader(projectId: string, which: ToDoubt, note: string) {
  return unwrap(
    engine.POST('/api/v1/traces/grader-doubts', {
      body: { project_id: projectId, note, ...which },
    }),
  );
}

export async function loadDoubts(projectId: string, state: Doubt, at: At): Promise<Page<Doubted>> {
  const found = await unwrap(
    engine.GET('/api/v1/traces/grader-doubts', {
      params: { query: { project_id: projectId, state, ...pageAt(at) } },
      signal: at.signal,
    }),
  );
  return pageOf(found);
}

export function loadGraders(projectId: string, signal: AbortSignal) {
  return unwrap(
    engine.GET('/api/v1/traces/grader-doubts/graders', {
      params: { query: { project_id: projectId } },
      signal,
    }),
  );
}

export function decideDoubts(projectId: string, traceIds: string[], isWrong: boolean) {
  return unwrap(
    engine.POST('/api/v1/traces/grader-doubts/decisions', {
      body: { project_id: projectId, trace_ids: traceIds, is_wrong: isWrong },
    }),
  );
}
