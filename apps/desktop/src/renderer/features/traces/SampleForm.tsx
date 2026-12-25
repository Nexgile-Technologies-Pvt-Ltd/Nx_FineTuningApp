import { Form, NumberField, parseNumber, SelectField, TextField, useForm } from '@nexgile/ui';
import { type BalanceBy, type Filter, makeSample, type Sample } from './requests';

/** The most that one sample can have. The engine checks it too. */
const MOST = 5000;

export const BALANCE: Record<BalanceBy, string> = {
  agent: 'Agent',
  model: 'Model',
  version: 'Version of the model',
  outcome: 'State',
  task: 'Task',
};

function whole(text: string, from: number, to: number): string | null {
  const number = parseNumber(text);
  return number !== null && Number.isInteger(number) && number >= from && number <= to
    ? null
    : `Enter a whole number from ${from.toLocaleString()} to ${to.toLocaleString()}.`;
}

/** Chooses free conversations by chance from what the filter lets in. */
export function SampleForm(props: {
  projectId: string;
  filter: Filter;
  words: string;
  onMade: (sample: Sample) => void;
  onCancel: () => void;
}) {
  const { projectId, filter, words, onMade, onCancel } = props;
  const form = useForm({
    initial: { size: '100', by: '' as BalanceBy | '', seed: '' },
    validate: ({ size, seed }) => ({
      size: whole(size, 1, MOST),
      seed: seed.trim() ? whole(seed, 0, 2 ** 31 - 1) : null,
    }),
    onSubmit: async ({ size, by, seed }) => {
      onMade(
        await makeSample({
          project_id: projectId,
          filter: { ...filter, sides: [] },
          size: parseNumber(size) ?? 0,
          balance_by: by || null,
          seed: seed.trim() ? parseNumber(seed) : null,
        }),
      );
    },
  });
  return (
    <Form form={form} submitLabel="Take the sample" onCancel={onCancel}>
      <p>
        From: <strong>{words}</strong>
      </p>
      <p className="nx-hint">
        Only free conversations are chosen, and only one of those that are nearly the same.
      </p>
      <NumberField label="How many conversations" {...form.field('size')} />
      <SelectField<BalanceBy | ''>
        label="Which ones"
        hint="A balanced sample takes as many of each as it can, so that a busy agent does not fill it."
        {...form.field('by')}
        options={[
          { value: '', label: 'By chance' },
          ...(Object.keys(BALANCE) as BalanceBy[]).map((value) => ({
            value,
            label: `Balanced by ${BALANCE[value].toLowerCase()}`,
          })),
        ]}
      />
      <TextField
        label="Seed"
        optional
        inputMode="numeric"
        hint="The same number gives the same sample again, as long as the traces are the same. Left empty, the app chooses one and shows it."
        {...form.field('seed')}
      />
    </Form>
  );
}
