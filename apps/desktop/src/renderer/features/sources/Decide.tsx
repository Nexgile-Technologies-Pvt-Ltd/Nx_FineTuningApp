import { unwrap } from '@nexgile/api-client';
import { announce, Button, Dialog, ErrorState, Notice, type Problem, toProblem } from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { LeaveOutForm, ReadAgainForm } from './DecisionForms';
import type { Document, How, Review } from './review';

/** What a person can do with a document: accept, correct, read again, leave out or take back. */
export function Decide(props: {
  document: Document;
  review: Review;
  /** While a person types, the buttons for saving are the only ones. */
  isEditing: boolean;
  onEdit: () => void;
  /** After a decision. It goes on to the next document when this one came from the queue. */
  onDecided: () => Promise<void>;
}) {
  const { document, review, isEditing, onEdit, onDecided } = props;
  const [open, setOpen] = useState<'read_again' | 'exclude' | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const can = (kind: Review['can'][number]) => review.can.includes(kind);
  const path = { params: { path: { document_id: document.id } } };

  async function run(call: () => Promise<unknown>, done: string) {
    setBusy(true);
    setProblem(null);
    try {
      await call();
      announce(done);
      await onDecided();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  const accept = () =>
    run(
      () =>
        unwrap(
          engine.POST('/api/v1/sources/documents/{document_id}/accept', {
            ...path,
            body: { text_id: review.text_id ?? '' },
          }),
        ),
      `“${document.name}” is accepted.`,
    );
  const include = () =>
    run(
      () => unwrap(engine.POST('/api/v1/sources/documents/{document_id}/include', path)),
      `“${document.name}” is back.`,
    );
  async function readAgain(how: How) {
    await unwrap(
      engine.POST('/api/v1/sources/documents/{document_id}/read-again', { ...path, body: how }),
    );
    setOpen(null);
    announce(`“${document.name}” is read again.`);
    await onDecided();
  }
  async function leaveOut(reason: string) {
    await unwrap(
      engine.POST('/api/v1/sources/documents/{document_id}/exclude', {
        ...path,
        body: { reason },
      }),
    );
    setOpen(null);
    announce(`“${document.name}” is left out.`);
    await onDecided();
  }

  const buttons = !isEditing && (
    <div className="nx-row">
      {can('accept') && (
        <Button variant="primary" icon="check" busy={busy} onClick={() => void accept()}>
          Accept the text
        </Button>
      )}
      {can('correct') && (
        <Button icon="edit" onClick={onEdit}>
          Correct the text
        </Button>
      )}
      {can('read_again') && (
        <Button icon="refresh" onClick={() => setOpen('read_again')}>
          Read again
        </Button>
      )}
      {can('exclude') && <Button onClick={() => setOpen('exclude')}>Leave out</Button>}
      {can('include') && (
        <Button variant="primary" busy={busy} onClick={() => void include()}>
          Take it back
        </Button>
      )}
    </div>
  );
  return (
    <>
      {document.state_reason ? (
        <Notice tone="warn" title={document.state_reason}>
          <div className="nx-stack">
            <p>{document.state_next_step}</p>
            {buttons}
          </div>
        </Notice>
      ) : (
        !review.is_reading && buttons
      )}
      {review.is_reading && (
        <Notice tone="info" title="This document is being read now.">
          This page shows the new text when it is there.
        </Notice>
      )}
      {problem && <ErrorState problem={problem} compact />}
      <Dialog
        open={open === 'read_again'}
        title={`Read “${document.name}” again`}
        onClose={() => setOpen(null)}
      >
        <ReadAgainForm
          how={review.how}
          submitLabel="Read again"
          onSubmit={readAgain}
          onCancel={() => setOpen(null)}
        />
      </Dialog>
      <Dialog
        open={open === 'exclude'}
        title={`Leave “${document.name}” out`}
        onClose={() => setOpen(null)}
      >
        <LeaveOutForm submitLabel="Leave out" onSubmit={leaveOut} onCancel={() => setOpen(null)} />
      </Dialog>
    </>
  );
}
