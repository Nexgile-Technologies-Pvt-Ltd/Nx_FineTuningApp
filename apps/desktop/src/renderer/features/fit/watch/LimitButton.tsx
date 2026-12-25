/** By how much a price or the volume has to move before the answer is worked out again. */
import { unwrap } from '@nexgile/api-client';
import { Button, Dialog, Form, NumberField, parseNumber, useForm } from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';

export function LimitButton(props: { projectId: string; percent: number; onDone: () => void }) {
  const { projectId, percent, onDone } = props;
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button onClick={() => setOpen(true)}>Change the limit</Button>
      {open && (
        <LimitDialog
          projectId={projectId}
          percent={percent}
          onClose={() => setOpen(false)}
          onDone={() => {
            setOpen(false);
            onDone();
          }}
        />
      )}
    </>
  );
}

const wholeFrom1To100 = (text: string): number | null => {
  const value = parseNumber(text);
  return value !== null && Number.isInteger(value) && value >= 1 && value <= 100 ? value : null;
};

function LimitDialog(props: {
  projectId: string;
  percent: number;
  onClose: () => void;
  onDone: () => void;
}) {
  const { projectId, percent, onClose, onDone } = props;
  const form = useForm({
    initial: { percent: String(percent) },
    validate: (values) => ({
      percent:
        wholeFrom1To100(values.percent) === null ? 'Enter a whole number from 1 to 100.' : null,
    }),
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/fit/watch/limit', {
          body: {
            project_id: projectId,
            change_percent: wholeFrom1To100(values.percent) ?? percent,
          },
        }),
      );
      onDone();
    },
  });
  return (
    <Dialog open title="Change the limit" onClose={onClose}>
      <Form form={form} submitLabel="Change the limit" onCancel={onClose}>
        <p>It counts for every model line of this project.</p>
        <NumberField
          label="New check after a change by more than"
          hint="In percent, for prices and for the volume."
          unit="%"
          {...form.field('percent')}
        />
      </Form>
    </Dialog>
  );
}
