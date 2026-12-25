import {
  Card,
  ErrorState,
  FileDrop,
  Notice,
  plural,
  type Problem,
  Progress,
  toProblem,
} from '@nexgile/ui';
import { useState } from 'react';
import { type FileToSend, type Sent, sendAll, systemChooser, toSend } from './upload';

/** Add documents by chooser or by drag and drop. */
export function AddFiles(props: { projectId: string; onSent: (sourceId: string) => void }) {
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const [result, setResult] = useState<Sent | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const choose = systemChooser();

  async function add(chosen: Promise<FileToSend[]>) {
    setProblem(null);
    setResult(null);
    try {
      const files = await chosen;
      if (files.length === 0) return;
      const sent = await sendAll(props.projectId, files, (done) =>
        setProgress({ done, total: files.length }),
      );
      setResult(sent);
      if (sent.sent > 0) props.onSent(sent.sourceId);
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setProgress(null);
    }
  }

  return (
    <Card title="Add files">
      <div className="nx-stack">
        <FileDrop
          label="Documents to add"
          onFiles={(files) => void add(toSend(files))}
          {...(choose ? { onChoose: () => void add(choose()) } : {})}
          blockedReason={progress ? 'Wait until the files are added.' : null}
        >
          <span className="nx-hint">
            PDF, Word, Excel, PowerPoint, HTML, pictures and archives. The app keeps a copy.
          </span>
        </FileDrop>
        {progress && (
          <Progress
            label="Adding files"
            value={progress.done / progress.total}
            detail={`${progress.done} of ${plural(progress.total, 'file', 'files')}`}
          />
        )}
        <div role="status">
          {result && result.sent > 0 && (
            <Notice tone="good" title={`${plural(result.sent, 'file has', 'files have')} arrived.`}>
              The app reads them now. The list below shows how many are ready.
            </Notice>
          )}
        </div>
        {result && result.refused.length > 0 && (
          <Notice
            tone="bad"
            title={`${plural(result.refused.length, 'file was', 'files were')} not added.`}
          >
            <ul>
              {result.refused.map((file, index) => (
                <li key={`${index}-${file.name}`}>
                  <strong>{file.name}</strong>: {file.reason}
                </li>
              ))}
            </ul>
          </Notice>
        )}
        {problem && <ErrorState problem={problem} compact />}
      </div>
    </Card>
  );
}
