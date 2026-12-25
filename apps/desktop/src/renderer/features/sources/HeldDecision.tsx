import { type Schemas, unwrap } from '@nexgile/api-client';
import { announce, Button, CheckboxField, Dialog, Form, TextAreaField, useForm } from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { documentsWords } from './GroupDecisions';

type Action = Schemas['HoldAction'];

const MOST = 300;

/** Release or reject a whole batch, or the documents that were chosen. */
export function HeldDecision(props: {
  projectId: string;
  syncId: string;
  /** Empty for the whole batch. */
  heldIds: string[];
  count: number;
  /** For a screen reader: "of “Claims”". */
  which: string;
  /** Some of them wait because of who changed them, or because of their type. */
  hasNewPeople: boolean;
  hasNewTypes: boolean;
  asOf: string;
  onDone: (message: string) => void;
}) {
  const { projectId, syncId, heldIds, count, which, asOf, onDone } = props;
  const [open, setOpen] = useState<Action | null>(null);
  const what = documentsWords(count);
  const isAll = heldIds.length === 0 && count > 1;
  const words = (action: string) =>
    isAll ? `${action} all ${documentsWords(count)}` : `${action} ${what}`;

  async function decide(action: Action, values: Values) {
    const { done, not_done } = await unwrap(
      engine.POST('/api/v1/sources/held/decisions', {
        body: {
          project_id: projectId,
          sync_id: syncId,
          action,
          reason: values.reason,
          as_of: asOf,
          held_ids: heldIds,
          approve_people: values.people,
          approve_types: values.types,
        },
      }),
    );
    setOpen(null);
    const verb = action === 'release' ? 'released' : 'rejected';
    const left =
      not_done > 0
        ? ` ${documentsWords(not_done)} changed after you had looked, so nothing was decided about ${not_done === 1 ? 'it' : 'them'}.`
        : '';
    const message = `${documentsWords(done)} ${verb}.${left}`;
    announce(message);
    onDone(message);
  }

  return (
    <div className="nx-row">
      <Button
        size="small"
        icon="check"
        aria-label={`${words('Release')} ${which}`}
        onClick={() => setOpen('release')}
      >
        {isAll ? 'Release all' : 'Release'}
      </Button>
      <Button
        size="small"
        aria-label={`${words('Reject')} ${which}`}
        onClick={() => setOpen('reject')}
      >
        {isAll ? 'Reject all' : 'Reject'}
      </Button>
      <Dialog
        open={open === 'release'}
        title={`${words('Release')}?`}
        onClose={() => setOpen(null)}
      >
        <DecisionForm
          submitLabel={words('Release')}
          askPeople={props.hasNewPeople}
          askTypes={props.hasNewTypes}
          onSubmit={(values) => decide('release', values)}
          onCancel={() => setOpen(null)}
        >
          The app reads {count === 1 ? 'it' : 'them'} now, and training pairs can be made from{' '}
          {count === 1 ? 'it' : 'them'} after that. An earlier version is replaced, and pairs that
          were made from it are flagged.
        </DecisionForm>
      </Dialog>
      <Dialog open={open === 'reject'} title={`${words('Reject')}?`} onClose={() => setOpen(null)}>
        <DecisionForm
          submitLabel={words('Reject')}
          onSubmit={(values) => decide('reject', values)}
          onCancel={() => setOpen(null)}
        >
          Nothing is made from {count === 1 ? 'it' : 'them'}. An earlier version stays in use. The
          files at the source stay as they are. You can still release {count === 1 ? 'it' : 'them'}{' '}
          later, under “Decided”.
        </DecisionForm>
      </Dialog>
    </div>
  );
}

interface Values {
  reason: string;
  people: boolean;
  types: boolean;
}

function DecisionForm(props: {
  children: React.ReactNode;
  submitLabel: string;
  askPeople?: boolean;
  askTypes?: boolean;
  onSubmit: (values: Values) => Promise<void>;
  onCancel: () => void;
}) {
  const form = useForm<Values>({
    initial: { reason: '', people: false, types: false },
    validate: ({ reason }) => ({
      reason: reason.trim() ? null : 'Write in a few words why you decide this.',
    }),
    onSubmit: props.onSubmit,
  });
  return (
    <Form form={form} submitLabel={props.submitLabel} onCancel={props.onCancel}>
      <p>{props.children}</p>
      <TextAreaField
        label="Reason"
        hint="Others see it with the documents and in the activity log. Leave out names and secrets."
        rows={3}
        maxLength={MOST}
        {...form.field('reason')}
      />
      {props.askPeople && (
        <CheckboxField
          label="Approve the people who changed these files"
          hint="Their next changes in this source are not held back for that reason."
          {...form.check('people')}
        />
      )}
      {props.askTypes && (
        <CheckboxField
          label="Approve these types of files"
          hint="Files of these types in this source are not held back for that reason any more."
          {...form.check('types')}
        />
      )}
    </Form>
  );
}
