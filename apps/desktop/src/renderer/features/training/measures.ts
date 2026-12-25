/** What the events of a run say about time, memory and money. No pictures here. */
import type { Schemas } from '@nexgile/api-client';
import { big, type Event, type Run, type StepEvent } from './data';

export type MemoryEvent = Extract<Event, { type: 'memory' }>;

/** A time in which the run stood still. It costs nothing, and the charts leave it out. */
export interface Pause {
  stage: number;
  /** The last step before it. */
  step: number;
  /** Seconds of work before it. */
  after: number;
  /** How long it lasted, in seconds. */
  seconds: number;
  /** False when the worker or the app stopped by itself. */
  wanted: boolean;
}

/** Each worker process begins with a `start` event. What lies before the second one is a gap. */
export function pausesOf(events: readonly Event[]): Pause[] {
  const found: Pause[] = [];
  let last: { stage: number; step: number } = { stage: 0, step: 0 };
  events.forEach((event, at) => {
    const before = events[at - 1];
    if (event.type === 'start' && before) {
      found.push({
        ...last,
        after: before.elapsed_s,
        seconds: Math.max(0, (Date.parse(event.at) - Date.parse(before.at)) / 1000),
        wanted: before.type === 'end' && before.state === 'paused',
      });
    }
    if (event.type === 'step') last = { stage: event.stage, step: event.step };
  });
  return found;
}

/**
 * All steps in the order of the work. Steps that were done twice after a crash stay, because
 * both times were worked and paid. `elapsed_s` never counts a pause.
 */
export function workedSteps(events: readonly Event[]): StepEvent[] {
  return events.filter((event): event is StepEvent => event.type === 'step');
}

/** The fullest moment of each GPU. */
export function peakMemory(events: readonly Event[]): MemoryEvent[] {
  const peaks = new Map<number, MemoryEvent>();
  for (const event of events) {
    if (event.type !== 'memory') continue;
    const peak = peaks.get(event.device);
    if (!peak || Number(event.total_bytes) > Number(peak.total_bytes)) {
      peaks.set(event.device, event);
    }
  }
  return [...peaks.values()].sort((a, b) => a.device - b.device);
}

/** What was expected before the start, and what the cost ledger charges. Null when unknown. */
export interface Planned {
  memory: readonly Schemas['MemoryPart'][];
  memoryBytes: number | null;
  memoryLimitBytes: number | null;
  lowSeconds: number | null;
  highSeconds: number | null;
  /** In the unit of `currency`, not in micros. */
  highCost: number | null;
  pricePerHour: number | null;
  currency: string | null;
}

/** The fields that #14 will add to `RunView`. Until then they are missing, and nothing is planned. */
interface WithPlan {
  estimate?: {
    memory: readonly Schemas['MemoryPart'][];
    memory_bytes: string | null;
    memory_limit_bytes: string | null;
    low_seconds: number | null;
    high_seconds: number | null;
    cost_high_micros: string | null;
    currency: string | null;
  } | null;
  price_per_hour_micros?: string | null;
  price_currency?: string | null;
}

export function plannedFor(run: Run & WithPlan): Planned {
  const { estimate } = run;
  const money = (micros: string | null | undefined) => {
    const value = big(micros);
    return value === null ? null : value / 1_000_000;
  };
  const currency = run.price_currency ?? estimate?.currency ?? null;
  return {
    memory: estimate?.memory ?? [],
    memoryBytes: big(estimate?.memory_bytes),
    memoryLimitBytes: big(estimate?.memory_limit_bytes),
    lowSeconds: estimate?.low_seconds ?? null,
    highSeconds: estimate?.high_seconds ?? null,
    // Two currencies cannot stand on one axis.
    highCost: estimate?.currency === currency ? money(estimate?.cost_high_micros) : null,
    pricePerHour: money(run.price_per_hour_micros),
    currency,
  };
}
