import { type Problem, toProblem } from '@nexgile/ui';
import { useState } from 'react';

/** Runs what one button does, once at a time, and keeps what went wrong for the screen. */
export function useAction<Input>(work: (input: Input) => Promise<void>) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  async function run(input: Input): Promise<void> {
    if (busy) return;
    setBusy(true);
    setProblem(null);
    try {
      await work(input);
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }
  return { busy, problem, run };
}
