import { announce, Button, type Problem, toProblem } from '@nexgile/ui';
import { type ReactNode, useState } from 'react';
import { assignCases } from './requests';
import { assignedInWords } from './words';

type Which = { case_ids: string[] } | { sample_id: string };

/** The two buttons that say what conversations are for, and what came of it. */
export function useAssign(projectId: string, which: () => Which, onDone: () => void) {
  const [busy, setBusy] = useState<'training' | 'testing' | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [said, setSaid] = useState<string | null>(null);

  async function assign(side: 'training' | 'testing') {
    setBusy(side);
    setProblem(null);
    setSaid(null);
    try {
      const done = await assignCases({ project_id: projectId, side, ...which() });
      const words = assignedInWords(done, side);
      setSaid(words);
      announce(words);
      onDone();
    } catch (error) {
      setProblem(toProblem(error));
    }
    setBusy(null);
  }

  const buttons = (size: 'medium' | 'small' = 'medium'): ReactNode => (
    <>
      <Button size={size} busy={busy === 'training'} onClick={() => void assign('training')}>
        Use for training
      </Button>
      <Button size={size} busy={busy === 'testing'} onClick={() => void assign('testing')}>
        Use for testing
      </Button>
    </>
  );
  return { buttons, problem, said };
}
