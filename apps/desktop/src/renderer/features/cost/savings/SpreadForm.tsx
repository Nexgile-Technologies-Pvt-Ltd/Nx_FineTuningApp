/** Over how many months the cost of making a model counts. */
import { unwrap } from '@nexgile/api-client';
import { Form, NumberField, useForm } from '@nexgile/ui';
import { engine } from '../../../app/engine';

const MOST = 60;

export function SpreadForm(props: { months: number; onSaved: () => void; onCancel: () => void }) {
  const form = useForm({
    initial: { months: String(props.months) },
    validate: ({ months }) => ({
      months:
        /^\d+$/.test(months.trim()) && Number(months) >= 1 && Number(months) <= MOST
          ? null
          : `Enter a whole number from 1 to ${MOST}.`,
    }),
    onSubmit: async ({ months }) => {
      await unwrap(engine.POST('/api/v1/cost/spread', { body: { months: Number(months) } }));
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save the number of months" onCancel={props.onCancel}>
      <p>
        Training, examples and evaluation are paid before the model saves anything. Each of these
        costs is divided into equal parts, from the month in which it was paid. This holds for every
        model line and every month, also for months that are over.
      </p>
      <NumberField
        label="Months"
        hint="With 1, all of it counts in the month in which it was paid."
        {...form.field('months')}
      />
    </Form>
  );
}
