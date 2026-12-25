/** A task about style teaches no facts. Then a person sets this check aside, with the reason. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Dialog,
  ErrorState,
  Form,
  formatDateTime,
  Notice,
  TextAreaField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import { useWork } from '../watch/useWork';
import type { Line } from '../WithLine';
import type { Mark } from './words';

export function SetAside(props: { line: Line; mark: Mark | null; onChanged: () => void }) {
  const { line, mark, onChanged } = props;
  const [asking, setAsking] = useState(false);
  const again = useWork(async () => {
    await unwrap(
      engine.DELETE('/api/v1/fit/probe-mark', { params: { query: { line_id: line.id } } }),
    );
    onChanged();
  });
  const blocked = line.is_archived ? 'This model line is archived. Restore it first.' : null;
  if (mark)
    return (
      <Notice
        tone="info"
        title="New facts do not matter for this model line"
        action={
          <Button busy={again.busy} blockedReason={blocked} onClick={() => void again.run()}>
            Let it count again
          </Button>
        }
      >
        <p>{mark.reason}</p>
        <p>
          Set by {mark.by}, {formatDateTime(mark.at)}. The fit check does not warn about new facts.
        </p>
        {again.problem && <ErrorState problem={again.problem} />}
      </Notice>
    );
  return (
    <div className="nx-row">
      <span className="nx-hint">Is the task about style or format, and not about facts?</span>
      <Button blockedReason={blocked} onClick={() => setAsking(true)}>
        This does not matter here
      </Button>
      {asking && (
        <AskWhy
          lineId={line.id}
          onClose={() => setAsking(false)}
          onDone={() => {
            setAsking(false);
            onChanged();
          }}
        />
      )}
    </div>
  );
}

function AskWhy(props: { lineId: string; onClose: () => void; onDone: () => void }) {
  const { lineId, onClose, onDone } = props;
  const form = useForm<{ reason: string }>({
    initial: { reason: '' },
    validate: ({ reason }) => ({
      reason: reason.trim() ? null : 'Write why new facts do not matter.',
    }),
    onSubmit: async ({ reason }) => {
      await unwrap(
        engine.PUT('/api/v1/fit/probe-mark', { body: { line_id: lineId, reason: reason.trim() } }),
      );
      onDone();
    },
  });
  return (
    <Dialog open title="Set this check aside" onClose={onClose}>
      <Form form={form} submitLabel="Set aside" onCancel={onClose}>
        <TextAreaField
          label="Why new facts do not matter here"
          hint="For example: “The task is about the tone of our letters.” The reason stays on the record."
          maxLength={2000}
          {...form.field('reason')}
        />
      </Form>
    </Dialog>
  );
}
