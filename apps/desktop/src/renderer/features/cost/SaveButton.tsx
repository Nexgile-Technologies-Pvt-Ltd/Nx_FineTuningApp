/** Gets a file from the engine and lets the user choose where it goes. */
import { announce, Button, ErrorState, type Problem, toProblem } from '@nexgile/ui';
import { useState } from 'react';
import { saveFile } from '../../app/save-file';

export function SaveButton(props: {
  name: string;
  type?: string;
  load: () => Promise<unknown>;
  children: string;
}) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const save = async () => {
    setBusy(true);
    setProblem(null);
    try {
      const file = new Blob([String(await props.load())], { type: props.type ?? 'text/csv' });
      const saved = await saveFile(props.name, file);
      announce(saved ? `Saved ${props.name}.` : 'Nothing was saved.');
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <Button icon="download" busy={busy} onClick={() => void save()}>
        {props.children}
      </Button>
      {problem && <ErrorState problem={problem} compact />}
    </>
  );
}
