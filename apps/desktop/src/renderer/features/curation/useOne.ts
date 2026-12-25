import { announce, type Problem, toProblem } from '@nexgile/ui';
import { useState } from 'react';

/** Does one thing at a time. `busy` is the key of the one that runs, and `problem` what went wrong. */
export function useOne(onChanged: () => void) {
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  /** `words` say what is done now. A function gets the answer. */
  async function run<Answer>(
    key: string,
    work: () => Promise<Answer>,
    words: string | ((answer: Answer) => string),
  ): Promise<boolean> {
    setBusy(key);
    setProblem(null);
    try {
      const answer = await work();
      announce(typeof words === 'string' ? words : words(answer));
      onChanged();
      return true;
    } catch (error) {
      setProblem(toProblem(error));
      return false;
    } finally {
      setBusy(null);
    }
  }
  return { busy, problem, run };
}
