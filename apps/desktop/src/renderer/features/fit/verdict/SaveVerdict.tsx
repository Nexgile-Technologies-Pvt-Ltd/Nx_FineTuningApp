/** Saves one answer as a web page file, for people who do not have the app. */
import { unwrap } from '@nexgile/api-client';
import { announce, Button, ErrorState, type Problem, toProblem } from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import { saveFile } from '../../../app/save-file';
import type { Line } from '../WithLine';
import type { Verdict } from './words';

export function SaveVerdict({ line, verdict }: { line: Line; verdict: Verdict }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const save = async () => {
    setBusy(true);
    setProblem(null);
    try {
      const page = await unwrap(
        engine.GET('/api/v1/fit/verdicts/{verdict_id}/page', {
          params: { path: { verdict_id: verdict.id } },
          parseAs: 'text',
        }),
      );
      const name = `Fit check ${plain(line.name)} ${verdict.decided_at.slice(0, 10)}.html`;
      const saved = await saveFile(name, new Blob([String(page)], { type: 'text/html' }));
      announce(saved ? `Saved ${name}.` : 'Nothing was saved.');
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <Button icon="download" busy={busy} onClick={() => void save()}>
        Save as a web page
      </Button>
      {problem && <ErrorState problem={problem} compact />}
    </>
  );
}

/** Without the signs that a file system does not allow in a name. */
const plain = (name: string): string => name.replace(/[\\/:*?"<>|]/g, ' ').trim();
