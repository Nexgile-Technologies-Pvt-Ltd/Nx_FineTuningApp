/** Notes that end up beside the result of a scenario. */
import type { TestInfo } from './playwright.mjs';

export const STAND_IN = 'stand-in';
export const NOTE = 'note';

export interface Evidence {
  /** Something was not the real thing: `standIn('SharePoint', 'no site was available')`. */
  standIn(what: string, why: string): void;
  /** A fact for the reader, such as a number that was measured. Never a customer's text. */
  note(text: string): void;
  /**
   * Stop here, because something is missing on this computer. The result says "not run", and
   * never "passed": `evidence.notRun('needs an NVIDIA or Apple GPU', !hasGpu)`.
   */
  notRun(why: string, when?: boolean): void;
}

export function evidenceFor(info: TestInfo): Evidence {
  const add = (type: string, description: string) => {
    if (!info.annotations.some((a) => a.type === type && a.description === description)) {
      info.annotations.push({ type, description });
    }
  };
  return {
    standIn: (what, why) => add(STAND_IN, `${what}: ${why}`),
    note: (text) => add(NOTE, text),
    notRun: (why, when = true) => info.skip(when, why),
  };
}
