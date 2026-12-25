/** The way to the file for support. Shown on the settings screen, in the app only. */
import { Button, Card, ErrorState, toProblem, type Problem } from '@nexgile/ui';
import { useState } from 'react';
import { partOf } from '../live';

export function DiagnosticsCard() {
  const [problem, setProblem] = useState<Problem | null>(null);
  const diagnostics = partOf('diagnostics');
  if (!diagnostics) return null;

  const open = async () => {
    setProblem(null);
    try {
      await diagnostics.open();
    } catch (error) {
      setProblem(toProblem(error));
    }
  };
  return (
    <Card title="Diagnostics file">
      <p>
        When something is wrong, support needs facts about the app and this computer. You read the
        whole file before you save it, and the app sends it to nobody. It holds no documents, no
        prompts, no names and no keys.
      </p>
      <Button onClick={() => void open()}>Create a diagnostics file</Button>
      {problem && <ErrorState problem={problem} compact />}
    </Card>
  );
}
