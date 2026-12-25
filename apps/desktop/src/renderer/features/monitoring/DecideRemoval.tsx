/** The decision about the plan: for each model line, or the accepted risk for all (MON-9). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  Dialog,
  Form,
  Notice,
  plural,
  RadioField,
  TextAreaField,
  TextField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import {
  CHOICE,
  endOfDay,
  type LineChoice,
  type Removal,
  type RemovalLine,
  wrongDay,
} from './removals';

const CHOICES = Object.keys(CHOICE) as LineChoice[];

/** What can be chosen for this model line, with what each choice means. */
export const choicesFor = (line: RemovalLine) =>
  CHOICES.map((it) => ({
    value: it,
    ...CHOICE[it],
    ...(it === 'replace' && !line.can_replace
      ? { blockedReason: 'None of its affected versions is live, so there is nothing to replace.' }
      : {}),
  }));

interface Props {
  removal: Removal;
  mayDecide: boolean;
  onDone: () => void;
}

export function DecideRemoval({ removal, mayDecide, onDone }: Props) {
  const [accepting, setAccepting] = useState(false);
  const blocked = mayDecide ? null : 'Only somebody who may approve releases can decide this.';
  return (
    <Card
      title="Decide"
      actions={
        removal.items.some((it) => it.outcome === 'open') && (
          <Button blockedReason={blocked} onClick={() => setAccepting(true)}>
            Accept the risk instead
          </Button>
        )
      }
    >
      <DecideForm removal={removal} blockedReason={blocked} onDone={onDone} />
      {accepting && (
        <AcceptRiskDialog
          removalId={removal.about.id}
          onClose={() => setAccepting(false)}
          onSaved={onDone}
        />
      )}
    </Card>
  );
}

const choiceOf = (id: string) => `choice ${id}`;
const dayOf = (id: string) => `day ${id}`;

function DecideForm(props: { removal: Removal; blockedReason: string | null; onDone: () => void }) {
  const { removal, blockedReason, onDone } = props;
  const { lines } = removal;
  const initial: Record<string, string> = { reason: '' };
  for (const line of lines) {
    initial[choiceOf(line.line_id)] = '';
    initial[dayOf(line.line_id)] = '';
  }
  const form = useForm<Record<string, string>>({
    initial,
    validate: (values) => {
      const wrong: Record<string, string | null> = {
        reason: values.reason?.trim() ? null : 'Write a reason.',
      };
      for (const { line_id: id } of lines) {
        const choice = values[choiceOf(id)];
        wrong[choiceOf(id)] = choice ? null : 'Choose one.';
        if (choice === 'keep') wrong[dayOf(id)] = wrongDay(values[dayOf(id)] ?? '');
      }
      return wrong;
    },
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/monitoring/removals/{removal_id}/decide', {
          params: { path: { removal_id: removal.about.id } },
          body: {
            lines: lines.map(({ line_id: id }) => {
              const choice = values[choiceOf(id)] as LineChoice;
              const day = values[dayOf(id)] ?? '';
              return { line_id: id, choice, until: choice === 'keep' ? endOfDay(day) : null };
            }),
            searched_at: removal.searched_at ?? '',
            reason: values.reason?.trim() ?? '',
          },
        }),
      );
      onDone();
    },
  });
  return (
    <Form form={form} submitLabel="Begin the removal" blockedReason={blockedReason}>
      <Notice tone="warn" title="Nobody can take this back">
        <p>
          The app deletes the documents and the rows made from them, and takes the test cases out.
          Datasets without these rows are made first, so that people can go on with them.
        </p>
      </Notice>
      {lines.map((line) => (
        <div key={line.line_id} className="nx-stack">
          <RadioField
            label={`${line.line_name}: ${plural(line.versions, 'affected version', 'affected versions')}`}
            hint={
              line.in_service.length > 0
                ? `In service: ${line.in_service.join(', ')}`
                : 'None of them is in service.'
            }
            options={choicesFor(line)}
            {...form.field(choiceOf(line.line_id))}
          />
          {form.values[choiceOf(line.line_id)] === 'keep' && (
            <TextField label="Last day" type="date" {...form.field(dayOf(line.line_id))} />
          )}
        </div>
      ))}
      <TextAreaField
        label="Reason"
        hint="It is kept with your name in the report and in the activity log."
        maxLength={2000}
        {...form.field('reason')}
      />
    </Form>
  );
}

function AcceptRiskDialog(props: { removalId: string; onClose: () => void; onSaved: () => void }) {
  const { removalId, onClose, onSaved } = props;
  const form = useForm({
    initial: { day: '', reason: '' },
    validate: (values) => ({
      day: wrongDay(values.day),
      reason: values.reason.trim() ? null : 'Write a reason.',
    }),
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/monitoring/removals/{removal_id}/accept-risk', {
          params: { path: { removal_id: removalId } },
          body: { until: endOfDay(values.day), reason: values.reason.trim() },
        }),
      );
      onSaved();
    },
  });
  return (
    <Dialog open title="Accept the risk" onClose={onClose}>
      <Form form={form} submitLabel="Accept the risk" onCancel={onClose}>
        <p>
          Everything that is still there stays: documents, rows and models. After the last day you
          get an alert, and somebody has to decide again.
        </p>
        <TextField label="Last day" type="date" {...form.field('day')} />
        <TextAreaField
          label="Reason"
          hint="It is kept with your name in the report and in the activity log."
          maxLength={2000}
          {...form.field('reason')}
        />
      </Form>
    </Dialog>
  );
}
