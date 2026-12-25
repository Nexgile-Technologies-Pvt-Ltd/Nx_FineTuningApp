/** A step that waits for a decision of a person. */
import { Notice, toProblem } from '@nexgile/ui';
import { type ReactNode, useState } from 'react';
import { Link } from 'react-router';

/**
 * In some projects a person has to say yes before requests go to another model (REG-4). That is
 * not an error, only a step more. `orWait` gives undefined then, and `notice` says what to do.
 */
export function useDecision(): {
  notice: ReactNode;
  orWait: <T>(step: Promise<T>) => Promise<T | undefined>;
} {
  const [missing, setMissing] = useState<string | null>(null);
  async function orWait<T>(step: Promise<T>): Promise<T | undefined> {
    setMissing(null);
    try {
      return await step;
    } catch (error) {
      const problem = toProblem(error);
      if (problem.code !== 'registry.gate_open') throw error;
      setMissing(problem.detail);
      return undefined;
    }
  }
  const notice = missing && (
    <Notice
      tone="info"
      title="Nothing has changed yet. A person has to decide first."
      action={<Link to="/registry/gates">Open “Decisions”</Link>}
    >
      {missing} When the answer is yes, do this step again in the same way.
    </Notice>
  );
  return { notice, orWait };
}
