/** Runs one request at a time, and keeps what went wrong for the screen. */
import { type Problem, toProblem } from '@nexgile/ui';
import { useState } from 'react';

export function useWork(work: () => Promise<void>) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const run = async () => {
    setBusy(true);
    setProblem(null);
    try {
      await work();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  };
  return { busy, problem, run };
}
