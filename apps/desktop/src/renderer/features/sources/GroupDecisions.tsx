import { type Schemas, unwrap } from '@nexgile/api-client';
import { announce, Button, ConfirmDialog, Dialog, plural } from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { LeaveOutForm, ReadAgainForm } from './DecisionForms';

type Decision = Schemas['GroupDecision'];
type Kind = Decision['kind'];

const DONE: Record<Kind, string> = {
  accept: 'accepted',
  exclude: 'left out',
  read_again: 'read again now',
};

export const documentsWords = (count: number) => plural(count, 'document', 'documents');

/** "4,998 documents accepted. 2 documents still wait." For example, they changed meanwhile. */
export function resultWords(kind: Kind, { done, not_done }: Schemas['GroupResult']): string {
  const first = `${documentsWords(done)} ${DONE[kind]}.`;
  const left = `${documentsWords(not_done)} still ${not_done === 1 ? 'waits' : 'wait'}, because ${not_done === 1 ? 'it' : 'they'} changed or ${not_done === 1 ? 'has' : 'have'} no text.`;
  return not_done > 0 ? `${first} ${left}` : first;
}

/** Accept, read again or leave out for a whole group, or for the documents that were chosen. */
export function GroupDecisions(props: {
  projectId: string;
  /** What it is about: a group, or the documents that were chosen. */
  about: { code: string } | { document_ids: string[] };
  count: number;
  /** For a screen reader: "that were read with low confidence". */
  which: string;
  canAccept: boolean;
  asOf: string;
  onDone: (message: string) => void;
}) {
  const { projectId, about, count, which, canAccept, asOf, onDone } = props;
  const [open, setOpen] = useState<Kind | null>(null);
  const close = () => setOpen(null);
  const what = documentsWords(count);
  const name = (action: string) => `${action}: ${what} ${which}`;

  async function decide(decision: Pick<Decision, 'kind' | 'reason' | 'how'>) {
    const result = await unwrap(
      engine.POST('/api/v1/sources/review/decisions', {
        body: {
          project_id: projectId,
          as_of: asOf,
          document_ids: [],
          ...about,
          ...decision,
        },
      }),
    );
    close();
    const message = resultWords(decision.kind, result);
    announce(message);
    onDone(message);
  }

  return (
    <div className="nx-row">
      {canAccept && (
        <Button size="small" aria-label={name('Accept')} onClick={() => setOpen('accept')}>
          Accept
        </Button>
      )}
      <Button size="small" aria-label={name('Read again')} onClick={() => setOpen('read_again')}>
        Read again
      </Button>
      <Button size="small" aria-label={name('Leave out')} onClick={() => setOpen('exclude')}>
        Leave out
      </Button>
      <ConfirmDialog
        open={open === 'accept'}
        title={`Accept the text of ${what}?`}
        confirmLabel={`Accept ${what}`}
        onClose={close}
        onConfirm={() => decide({ kind: 'accept', reason: '' })}
      >
        <p>
          You say that the text is right as it is. Training pairs can be made from{' '}
          {count === 1 ? 'it' : 'them'} from now on. Look at some of them first.
        </p>
      </ConfirmDialog>
      <Dialog open={open === 'read_again'} title={`Read ${what} again`} onClose={close}>
        <ReadAgainForm
          submitLabel="Read again"
          onSubmit={(how) => decide({ kind: 'read_again', reason: '', how })}
          onCancel={close}
        />
      </Dialog>
      <Dialog open={open === 'exclude'} title={`Leave ${what} out`} onClose={close}>
        <LeaveOutForm
          submitLabel={`Leave ${what} out`}
          onSubmit={(reason) => decide({ kind: 'exclude', reason })}
          onCancel={close}
        />
      </Dialog>
    </div>
  );
}
