/** The two limits that a project may set by itself, with a reason (docs/decisions/E06.5.md). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  Dialog,
  Form,
  formatNumber,
  KeyValueList,
  Load,
  TextAreaField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import type { Limits } from './words';

export function LimitsCard(props: { projectId: string; onChanged: () => void }) {
  const { projectId, onChanged } = props;
  const [open, setOpen] = useState(false);
  const limits = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/fit/limits', { params: { query: { project_id: projectId } }, signal }),
      ),
    [projectId],
  );
  return (
    <Card
      title="Limits of this project"
      actions={
        limits.status === 'ready' && (
          <Button onClick={() => setOpen(true)}>Change the limits</Button>
        )
      }
    >
      <Load state={limits} loadingLabel="Loading the limits">
        {(found) => (
          <>
            <KeyValueList
              items={[
                {
                  label: 'Usable examples',
                  value: `at least ${formatNumber(found.usable_examples)}`,
                },
                {
                  label: 'Cases in the test set',
                  value: `at least ${formatNumber(found.test_cases)}`,
                },
              ]}
            />
            {open && (
              <LimitsDialog
                projectId={projectId}
                limits={found}
                onClose={() => setOpen(false)}
                onDone={() => {
                  setOpen(false);
                  limits.reload();
                  onChanged();
                }}
              />
            )}
          </>
        )}
      </Load>
    </Card>
  );
}

const MOST = 1_000_000;
const wrong = (text: string): string | null =>
  /^\d+$/.test(text) && Number(text) >= 1 && Number(text) <= MOST
    ? null
    : `Enter a whole number from 1 to ${formatNumber(MOST)}.`;

function LimitsDialog(props: {
  projectId: string;
  limits: Limits;
  onClose: () => void;
  onDone: () => void;
}) {
  const { projectId, limits, onClose, onDone } = props;
  const form = useForm({
    initial: {
      usable_examples: String(limits.usable_examples),
      test_cases: String(limits.test_cases),
      reason: '',
    },
    validate: (values) => ({
      usable_examples: wrong(values.usable_examples),
      test_cases: wrong(values.test_cases),
      reason: values.reason.trim() ? null : 'Write why this project needs other limits.',
    }),
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/fit/limits', {
          body: {
            project_id: projectId,
            limits: {
              usable_examples: Number(values.usable_examples),
              test_cases: Number(values.test_cases),
            },
            reason: values.reason,
          },
        }),
      );
      onDone();
    },
  });
  return (
    <Dialog open title="Change the limits" onClose={onClose}>
      <Form form={form} submitLabel="Change the limits" onCancel={onClose}>
        <p>
          They count for every model line of this project from the next check on. Answers from
          before stay as they are.
        </p>
        <TextField
          label="Fewest usable examples"
          hint="Fewer give “not yet”."
          inputMode="numeric"
          {...form.field('usable_examples')}
        />
        <TextField
          label="Fewest cases in the test set"
          hint="A smaller test set proves nothing."
          inputMode="numeric"
          {...form.field('test_cases')}
        />
        <TextAreaField
          label="Why"
          hint="It is kept in the activity log."
          {...form.field('reason')}
          rows={2}
          maxLength={2000}
        />
      </Form>
    </Dialog>
  );
}
