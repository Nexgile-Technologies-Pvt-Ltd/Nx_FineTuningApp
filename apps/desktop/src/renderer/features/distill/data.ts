/** The calls of this feature and the names of their data. */
import type { Schemas } from '@nexgile/api-client';
import { type Problem, toProblem } from '@nexgile/ui';
import { useCallback, useEffect, useRef, useState } from 'react';

export type Options = Schemas['DistilOptions'];
export type ModelOption = Schemas['DistilModelOption'];
export type PromptSet = Schemas['PromptSetView'];
export type Choices = Schemas['DistilChoices'];
export type Plan = Schemas['DistilPlan'];
export type Estimate = Schemas['DistilEstimate'];
export type Cost = Schemas['CostRange'];
export type Run = Schemas['DistilRunView'];
export type AnswersView = Schemas['DistilAnswers'];
export type AnswerItem = Schemas['DistilAnswer'];
export type LostPrompt = Schemas['DistilLostPrompt'];
export type Scoring = Schemas['DistilScoring'];
export type ReportView = Schemas['DistilReportView'];
export type Report = Schemas['DistilReport'];
export type ReportColumn = Schemas['DistilColumn'];
export type General = Schemas['DistilGeneral'];
export type RepairReport = Schemas['DistilRepairReport'];
export type RepairOffer = Schemas['DistilRepairOffer'];
export type RunTeacher = Run['teachers'][number];
/** What one of several teachers did, category by category. */
export type TeacherReport = Schemas['DistilTeacherReport'];
/** Why an answer was left out. */
export type Why = AnswersView['rejected'][number]['why'];

/** The part of an address that names the model line. The project is in it too, so that a link
 * works from another project. */
export function placeOf(projectId: string, lineId: string): string {
  return `project=${projectId}&line=${lineId}`;
}

/** Large whole numbers travel as text. Null stays null, never 0. */
export function big(value: string | null | undefined): number | null {
  return value === null || value === undefined ? null : Number(value);
}

export interface Action {
  busy: boolean;
  problem: Problem | null;
  run: (change: () => Promise<unknown>) => Promise<void>;
}

/** A button that changes something: busy while it runs, and what the engine said when it refused. */
export function useAction(): Action {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const running = useRef(false);
  const run = useCallback(async (change: () => Promise<unknown>) => {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    setProblem(null);
    try {
      await change();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      running.current = false;
      setBusy(false);
    }
  }, []);
  return { busy, problem, run };
}

/** Calls `reload` every five seconds while `active`. A training tells nobody about each step. */
export function useRefresh(active: boolean, reload: () => void): void {
  const latest = useRef(reload);
  latest.current = reload;
  useEffect(() => {
    if (!active) return undefined;
    const timer = setInterval(() => latest.current(), 5000);
    return () => clearInterval(timer);
  }, [active]);
}

/**
 * Calls `reload` when the run goes on to its next step or state. Do not make these a dependency of
 * the request: a new request takes the old answer off the screen, and with it an open panel and
 * what a person has typed there.
 */
export function useNextStep(run: Run, reload: () => void): void {
  const now = `${run.step} ${run.state}`;
  const seen = useRef(now);
  useEffect(() => {
    if (seen.current === now) return;
    seen.current = now;
    reload();
  }, [now, reload]);
}

/** A file as the engine takes it. */
export async function toBase64(file: Blob): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  const parts: string[] = [];
  // In pieces, because a call cannot take millions of arguments.
  for (let start = 0; start < bytes.length; start += 0x8000)
    parts.push(String.fromCharCode(...bytes.subarray(start, start + 0x8000)));
  return btoa(parts.join(''));
}
