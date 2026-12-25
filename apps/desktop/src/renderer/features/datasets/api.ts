/** The calls of this feature, and the names of their data. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { type Problem, toProblem } from '@nexgile/ui';
import { useCallback, useRef, useState } from 'react';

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
