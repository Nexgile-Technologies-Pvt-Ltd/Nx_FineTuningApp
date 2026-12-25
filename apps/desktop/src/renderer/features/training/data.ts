/** The calls of this feature, the names of their data, and the live events of a run. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { type Problem, toProblem } from '@nexgile/ui';
import { useCallback, useEffect, useRef, useState } from 'react';
import { engine } from '../../app/engine';

// Names such as `RunState` exist in several modules, and then the client gives them longer ones.
// So the parts are named by the thing that they belong to.
export type Run = Schemas['RunView'];
export type RunState = Run['state'];
export type Launch = Schemas['LaunchView'];
export type LaunchDetail = Schemas['LaunchDetail'];
export type CandidateResult = Schemas['CandidateResult'];
export type Options = Schemas['LaunchOptions'];
export type ModelOption = Schemas['ModelOption'];
export type Plan = Schemas['LaunchPlan'];
export type CandidatePlan = Schemas['CandidatePlan'];
export type Choices = Schemas['LaunchChoices'];
export type Settings = NonNullable<Choices['stages'][number]['settings']>;
export type Recommendation = Schemas['Recommendation'];
export type SettingAdvice = Recommendation['settings'][number];
export type RunSettings = Schemas['RunSettings'];
export type Search = Schemas['SearchView'];
export type SearchDetail = Schemas['SearchDetail'];
export type Trial = SearchDetail['table'][number];
export type SearchPlan = Schemas['SearchPlan'];
export type SearchSetting = Schemas['SearchSetting'];
export type SearchChoices = Schemas['SearchChoices'];
export type ForkOptions = Schemas['ForkOptions'];
export type Difference = Schemas['Differences']['differences'][number];
export type Event = Schemas['EventList']['events'][number];
export type StepEvent = Extract<Event, { type: 'step' }>;
export type ValidationEvent = Extract<Event, { type: 'validation' }>;
export type RowsEvent = Extract<Event, { type: 'rows' }>;
export type StageEndEvent = Extract<Event, { type: 'stage_end' }>;
export type RewardEvent = Extract<Event, { type: 'reward' }>;
export type GraderCheckEvent = Extract<Event, { type: 'grader_check' }>;
export type RewardSample = Schemas['RewardSample'];

/** How often a screen asks for new values. #53 allows 5 seconds from the worker to the screen. */
export const LIVE_EVERY_MS = 2000;

export const ENDED: ReadonlySet<RunState> = new Set(['succeeded', 'failed', 'cancelled']);

/** The part of an address that names the model line. The project is in it too, so that a link
 * works from another project. */
export function placeOf(projectId: string, lineId: string): string {
  return `project=${projectId}&line=${lineId}`;
}

/** Large whole numbers travel as text. Null stays null, never 0. */
export function big(value: string | null | undefined): number | null {
  return value === null || value === undefined ? null : Number(value);
}

export interface LiveEvents {
  events: readonly Event[];
  /** Null until the first answer. */
  state: RunState | null;
  /** Why the last attempt failed. The events before it stay. */
  problem: Problem | null;
  /** When the last answer came, from `Date.now()`. */
  readAt: number | null;
  /** Look again now, for example after a resume. */
  follow: () => void;
}

/** Everything the worker of a run wrote, with what is new every two seconds until it ends. */
export function useRunEvents(runId: string): LiveEvents {
  const [live, setLive] = useState<Omit<LiveEvents, 'follow'>>({
    events: [],
    state: null,
    problem: null,
    readAt: null,
  });
  const [round, setRound] = useState(0);

  // biome-ignore lint/correctness/useExhaustiveDependencies: `round` starts the loop again.
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let seen: Event[] = [];
    let timer: ReturnType<typeof setTimeout> | undefined;

    const read = async () => {
      try {
        let part: Schemas['EventList'];
        let found = 0;
        do {
          part = await unwrap(
            engine.GET('/api/v1/training/runs/{run_id}/events', {
              params: { path: { run_id: runId }, query: { after: seen.at(-1)?.seq ?? 0 } },
              signal,
            }),
          );
          if (signal.aborted) return;
          found += part.events.length;
          if (part.events.length > 0) seen = [...seen, ...part.events];
        } while (part.more);
        setLive({ events: seen, state: part.state, problem: null, readAt: Date.now() });
        // The last lines can arrive after the state has changed, so look once more.
        if (ENDED.has(part.state) && found === 0) return;
      } catch (error) {
        if (signal.aborted) return;
        setLive((old) => ({ ...old, problem: toProblem(error) }));
      }
      timer = setTimeout(() => void read(), LIVE_EVERY_MS);
    };
    void read();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [runId, round]);

  const follow = useCallback(() => setRound((old) => old + 1), []);
  return { ...live, follow };
}

/** Calls `reload` every two seconds while `active`. */
export function useRefresh(active: boolean, reload: () => void): void {
  const latest = useRef(reload);
  latest.current = reload;
  useEffect(() => {
    if (!active) return undefined;
    const timer = setInterval(() => latest.current(), LIVE_EVERY_MS);
    return () => clearInterval(timer);
  }, [active]);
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

/** The values of one stage, ready to show. */
export interface StageValues {
  stage: number;
  steps: readonly StepEvent[];
  checks: readonly ValidationEvent[];
  rows: RowsEvent | null;
  /** The check of the checkpoint that is the result of this stage, or is it so far. */
  best: ValidationEvent | null;
  /** How the stage ended. None while it runs, and for runs of older versions of the app. */
  end: StageEndEvent | null;
  /** Reinforcement tuning: what the answers of each step got. */
  rewards: readonly RewardEvent[];
  /** Reinforcement tuning: the test score on validation questions, in place of `checks`. */
  graderChecks: readonly GraderCheckEvent[];
}

/**
 * Puts the events in order of steps. After a crash some steps come twice, and then the later
 * one counts.
 *
 * The worker says which checkpoint is the result. It is the one with the lowest validation loss,
 * unless that one is damaged. `kept_check` in the engine has the same rule.
 */
export function stagesOf(events: readonly Event[]): StageValues[] {
  const stages = new Map<
    number,
    {
      steps: Map<number, StepEvent>;
      checks: Map<number, ValidationEvent>;
      rows: RowsEvent | null;
      best: number | null;
      end: StageEndEvent | null;
      rewards: Map<number, RewardEvent>;
      graderChecks: Map<number, GraderCheckEvent>;
    }
  >();
  const at = (stage: number) => {
    const found = stages.get(stage) ?? {
      steps: new Map(),
      checks: new Map(),
      rows: null,
      best: null,
      end: null,
      rewards: new Map(),
      graderChecks: new Map(),
    };
    stages.set(stage, found);
    return found;
  };
  for (const event of events) {
    if (event.type === 'step') at(event.stage).steps.set(event.step, event);
    else if (event.type === 'validation') {
      const found = at(event.stage);
      found.checks.set(event.step, event);
      if (event.best) found.best = event.step;
    } else if (event.type === 'reward') at(event.stage).rewards.set(event.step, event);
    else if (event.type === 'grader_check') at(event.stage).graderChecks.set(event.step, event);
    else if (event.type === 'rows') at(event.stage).rows = event;
    else if (event.type === 'stage_end') {
      const found = at(event.stage);
      found.end = event;
      found.best = event.best_step ?? null;
    }
  }
  const inOrder = <Item extends { step: number }>(items: Map<number, Item>) =>
    [...items.values()].sort((a, b) => a.step - b.step);
  return [...stages.entries()]
    .sort(([a], [b]) => a - b)
    .map(([stage, values]) => ({
      stage,
      steps: inOrder(values.steps),
      checks: inOrder(values.checks),
      rows: values.rows,
      best: (values.best !== null && values.checks.get(values.best)) || null,
      end: values.end,
      rewards: inOrder(values.rewards),
      graderChecks: inOrder(values.graderChecks),
    }));
}

/** The last event of a type. */
export function lastOf<Type extends Event['type']>(
  events: readonly Event[],
  type: Type,
): Extract<Event, { type: Type }> | null {
  return (events.findLast((event) => event.type === type) ?? null) as Extract<
    Event,
    { type: Type }
  > | null;
}
