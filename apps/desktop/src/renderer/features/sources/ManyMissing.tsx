import type { Schemas } from '@nexgile/api-client';
import { Button, ConfirmDialog, formatNumber, Notice, plural } from '@nexgile/ui';
import { useState } from 'react';

/** So many files are gone that the source may be broken. The user says what happened. */
export function ManyMissing(props: {
  question: Schemas['ManyMissing'];
  busy: boolean;
  /** Without a number it only looks again. */
  onSync: (acceptGone?: number) => Promise<void>;
}) {
  const { question, busy, onSync } = props;
  const [asking, setAsking] = useState(false);
  const { gone, known, examples } = question;
  const documents = plural(gone, 'document', 'documents');
  return (
    <>
      <Notice
        tone="warn"
        title={`${formatNumber(gone)} of ${plural(known, 'document is', 'documents are')} missing at the source.`}
        action={
          <>
            <Button busy={busy} icon="refresh" onClick={() => void onSync()}>
              Check again
            </Button>
            <Button
              blockedReason={busy ? 'Wait until the sync has ended.' : null}
              onClick={() => setAsking(true)}
            >
              They were deleted
            </Button>
          </>
        }
      >
        <p>
          The app has not marked any of them as deleted, because the source may not be complete.
          Check for example that the drive is connected and that the folder still opens.
        </p>
        <p>Missing are for example:</p>
        <ul>
          {examples.map((path) => (
            <li key={path}>{path}</li>
          ))}
        </ul>
      </Notice>
      <ConfirmDialog
        open={asking}
        title={`Were these ${documents} deleted?`}
        confirmLabel={`Mark ${documents} as deleted`}
        danger
        onClose={() => setAsking(false)}
        onConfirm={() => onSync(gone)}
      >
        <p>
          The app marks them as gone from the source. Training pairs that were made from them are
          flagged, and none is removed. If a file comes back later, its document comes back too.
        </p>
      </ConfirmDialog>
    </>
  );
}
