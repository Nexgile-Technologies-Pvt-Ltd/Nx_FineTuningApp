/** The calls about what people think of answers, about better ones, and about their review. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import type { Page } from '@nexgile/ui';
import { engine } from '../../app/engine';

export type Opinions = Schemas['TraceOpinions'];
export type Opinion = Schemas['Opinion'];
export type BetterAnswer = Schemas['BetterAnswer'];
export type Decision = Schemas['BetterState'];
export type Review = Schemas['ReviewOverview'];
export type Sender = Schemas['FeedbackSender'];
export type ToReview = Schemas['TraceToReview'];
export type Rewrite = Schemas['AnswerRewrite'];
export type Outcome = Schemas['RewriteOutcome'];
export type RowKind = Schemas['RowKind'];
export type Added = Schemas['AnswersAdded'];
export type VersionWithout = Schemas['VersionWithoutDeleted'];
export type LicenceAnswer = Schemas['DecisionOut'];
export type Purpose = Schemas['CheckIn']['purpose'];

const inProject = (projectId: string) => ({ params: { query: { project_id: projectId } } });
const ofTrace = (traceId: string) => ({ params: { path: { trace_id: traceId } } });
const ofRewrite = (rewriteId: string) => ({ params: { path: { rewrite_id: rewriteId } } });

export function loadOpinions(traceId: string, signal: AbortSignal) {
  return unwrap(
    engine.GET('/api/v1/traces/items/{trace_id}/opinions', { ...ofTrace(traceId), signal }),
  );
}

/** Null gives the decision back to those who gave feedback. */
export function decideOpinion(traceId: string, isGood: boolean | null) {
  return unwrap(
    engine.PUT('/api/v1/traces/items/{trace_id}/opinion', {
      ...ofTrace(traceId),
      body: { is_good: isGood },
    }),
  );
}

export function writeAnswer(traceId: string, text: string, accept: boolean) {
  return unwrap(
    engine.POST('/api/v1/traces/items/{trace_id}/better-answers', {
      ...ofTrace(traceId),
      body: { text, accept },
    }),
  );
}

export function decideAnswer(answerId: string, state: Decision, reason: string | null = null) {
  return unwrap(
    engine.PUT('/api/v1/traces/better-answers/{better_id}/state', {
      params: { path: { better_id: answerId } },
      body: { state, reason },
    }),
  );
}

export function loadReview(projectId: string, signal: AbortSignal) {
  return unwrap(engine.GET('/api/v1/traces/review', { ...inProject(projectId), signal }));
}

type At = { cursor: string | null; limit: number; signal?: AbortSignal };

export async function loadToReview(projectId: string, at: At): Promise<Page<ToReview>> {
  const { items, next_cursor } = await unwrap(
    engine.GET('/api/v1/traces/review/items', {
      params: {
        query: {
          project_id: projectId,
          limit: at.limit,
          ...(at.cursor ? { cursor: at.cursor } : {}),
        },
      },
      ...(at.signal ? { signal: at.signal } : {}),
    }),
  );
  return { items, nextCursor: next_cursor ?? null };
}

export function decideSender(projectId: string, senderId: string, counts: boolean) {
  return unwrap(
    engine.PUT('/api/v1/traces/feedback/senders/{sender_id}', {
      params: { path: { sender_id: senderId } },
      body: { project_id: projectId, counts },
    }),
  );
}

export function settleDataset(projectId: string, versionId: string) {
  return unwrap(
    engine.DELETE('/api/v1/traces/review/datasets/{version_id}', {
      params: { path: { version_id: versionId }, query: { project_id: projectId } },
    }),
  );
}

/** Begin the next version of a dataset, without the rows of deleted traces. */
export function beginWithout(projectId: string, versionId: string) {
  return unwrap(
    engine.POST('/api/v1/traces/review/datasets/{version_id}/next', {
      params: { path: { version_id: versionId }, query: { project_id: projectId } },
    }),
  );
}

/** The drafts of the project that rows can go into. */
export async function loadDrafts(projectId: string, signal: AbortSignal) {
  const { items } = await unwrap(
    engine.GET('/api/v1/datasets/versions', {
      params: { query: { project_id: projectId, limit: 200 } },
      signal,
    }),
  );
  return items.filter((it) => it.state === 'draft');
}

export function addToDataset(body: Schemas['BetterAnswersForDataset']) {
  return unwrap(engine.POST('/api/v1/traces/better-answers/to-dataset', { body }));
}

export function startRewrite(body: Schemas['NewAnswerRewrite']) {
  return unwrap(engine.POST('/api/v1/traces/rewrites', { body }));
}

export function loadRewrites(projectId: string, signal: AbortSignal) {
  return unwrap(engine.GET('/api/v1/traces/rewrites', { ...inProject(projectId), signal }));
}

export function loadRewrite(rewriteId: string, signal: AbortSignal) {
  return unwrap(
    engine.GET('/api/v1/traces/rewrites/{rewrite_id}', { ...ofRewrite(rewriteId), signal }),
  );
}

export function stopRewrite(rewriteId: string) {
  return unwrap(engine.POST('/api/v1/traces/rewrites/{rewrite_id}/stop', ofRewrite(rewriteId)));
}

export async function loadModels(projectId: string, signal: AbortSignal) {
  const { items } = await unwrap(
    engine.GET('/api/v1/catalogue/models', {
      params: { query: { project_id: projectId, use: ['chat'] } },
      signal,
    }),
  );
  return items;
}

/** What the licence gate says. Nothing is noted, because nothing is used yet. */
export function checkLicence(
  modelId: string,
  purpose: Purpose,
  projectId: string,
  signal: AbortSignal,
) {
  return unwrap(
    engine.POST('/api/v1/catalogue/check', {
      body: { model_id: modelId, purpose, project_id: projectId, line_id: null },
      signal,
    }),
  );
}
