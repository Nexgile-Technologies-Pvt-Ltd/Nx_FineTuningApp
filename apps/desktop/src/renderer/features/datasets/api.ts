/** The calls of this feature, and the names of their data. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { type Loadable, type Problem, toProblem, useRequest } from '@nexgile/ui';
import { useCallback, useEffect, useRef, useState } from 'react';
import { engine } from '../../app/engine';

export type Version = Schemas['DatasetVersionView'];
export type VersionDetails = Schemas['DatasetVersionDetails'];
export type Row = Schemas['DatasetRowView'];
export type RowDetails = Schemas['DatasetRowDetails'];
export type Message = Schemas['DatasetMessage'];
export type Overlap = Schemas['DatasetOverlap'];
export type SplitResult = Schemas['DatasetSplitResult'];
export type Comparison = Schemas['DatasetComparison'];
export type RowChange = Schemas['DatasetRowChange'];
export type Run = Schemas['DatasetRun'];
export type Preview = Schemas['DatasetPreview'];
export type PassageGroup = Schemas['DatasetPassageGroup'];
export type SupportStatus = Schemas['DatasetSupportStatus'];
export type SampleRow = Schemas['DatasetSampleRow'];
export type PairSettings = Schemas['PairSettings'];
export type QuestionKind = Schemas['QuestionKind'];
export type Mistake = Schemas['Mistake'];
export type WorseSettings = Schemas['WorseSettings'];
export type WorsePreview = Schemas['DatasetWorsePreview'];
export type PreferenceReport = Schemas['DatasetPreferenceReport'];
export type Mix = Schemas['DatasetMix'];
export type MixCategory = Schemas['DatasetCategory'];
export type MixSettings = Schemas['MixSettings'];
export type RefusalTopic = Schemas['RefusalTopic'];
export type RefusalPreview = Schemas['DatasetRefusalPreview'];
export type Copies = Schemas['DatasetCopies'];
export type RowGroup = Schemas['DatasetRowGroup'];
export type GroupAnswer = Schemas['DatasetGroupAnswer'];
export type Ruling = Schemas['DatasetRuling'];
export type StoredFile = Schemas['DatasetFile'];
export type FilePreview = Schemas['DatasetFilePreview'];
export type SampleRecord = Schemas['DatasetSampleRecord'];
export type ImportSettings = Schemas['ImportSettings'];
export type Import = Schemas['DatasetImport'];
export type ImportNote = Schemas['DatasetImportNote'];
export type ExportFormat = Schemas['ExportFormat'];
export type Review = Schemas['DatasetReview'];
export type ReviewItem = Schemas['DatasetReviewItem'];
export type ReviewHint = Schemas['DatasetReviewHint'];
export type ReviewMethod = Schemas['ReviewMethod'];
export type Decision = Schemas['ReviewDecision'];
export type Share = Schemas['DatasetShare'];
export type Party = Schemas['DatasetParty'];
export type Audience = Schemas['DatasetAudience'];
export type AudienceLimit = Schemas['DatasetAudienceLimit'];
export type AudienceGap = Schemas['DatasetAudienceGap'];
export type AudienceCheck = Schemas['DatasetAudienceCheck'];
export type Callers = Schemas['DatasetCallers'];
export type SharedPlanView = Schemas['DatasetSharedPlan'];
export type SharedPlan = Schemas['SharedPlan'];
export type SharedReview = Schemas['DatasetSharedReview'];
export type SharedCategory = Schemas['DatasetSharedCategory'];
export type SharedTask = Schemas['DatasetSharedTask'];
export type SharedRow = Schemas['DatasetSharedRow'];

export type TokenPreview = Schemas['DatasetTokenPreview'];
export type TokenSide = Schemas['DatasetTokenSide'];
export type TokenCount = Schemas['DatasetTokenCount'];
export type TokenTotals = Schemas['DatasetTokenTotals'];
export type Side = Row['split'];

/** One page of the engine, as the tables want it. */
export async function page<Item>(
  answer: Promise<{
    data?: { items: Item[]; next_cursor?: string | null };
    error?: unknown;
    response: Response;
  }>,
): Promise<{ items: Item[]; nextCursor: string | null }> {
  const { items, next_cursor } = await unwrap(answer);
  return { items, nextCursor: next_cursor ?? null };
}

export interface Action {
  busy: boolean;
  problem: Problem | null;
  /** Runs one change. Resolves to true when it worked. */
  run: (change: () => Promise<unknown>) => Promise<boolean>;
}

/** A button that changes something: busy while it runs, and what the engine said when it refused. */
export function useAction(): Action {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const running = useRef(false);
  const run = useCallback(async (change: () => Promise<unknown>) => {
    if (running.current) return false;
    running.current = true;
    setBusy(true);
    setProblem(null);
    try {
      await change();
      return true;
    } catch (error) {
      setProblem(toProblem(error));
      return false;
    } finally {
      running.current = false;
      setBusy(false);
    }
  }, []);
  return { busy, problem, run };
}

/** Asks again when `key` changes. What is on the screen stays there until the answer comes. */
export function useReloadOn(state: Loadable<unknown>, key: unknown): void {
  const old = useRef(key);
  const { reload } = state;
  useEffect(() => {
    if (Object.is(old.current, key)) return;
    old.current = key;
    reload();
  }, [key, reload]);
}

/** What a version should consist of, and what it has. */
export function useMix(version: Version): Loadable<Mix> {
  const mix = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/mix', {
          params: { path: { version_id: version.id } },
          signal,
        }),
      ),
    [version.id],
  );
  useReloadOn(mix, `${version.row_count} ${version.synthetic_count}`);
  return mix;
}

/** Saves what the user wants, for every draft of the same model line. */
export function saveMix(versionId: string, settings: MixSettings) {
  return unwrap(
    engine.PUT('/api/v1/datasets/versions/{version_id}/mix', {
      params: { path: { version_id: versionId } },
      body: settings,
    }),
  );
}

/** The lines of a text that say something. */
export const lines = (text: string) => text.split('\n').filter((line) => line.trim() !== '');
