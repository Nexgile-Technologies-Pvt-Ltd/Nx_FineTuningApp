/** The three answers to a change: check again, use another model, or go on as before. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Dialog,
  Form,
  Notice,
  RadioField,
  SelectField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { engine } from '../../app/engine';
import type { ChangeItem } from './words';

type Answer = 'check' | 'replace' | 'accept';

const BUTTONS: Record<Answer, string> = {
  check: 'Check again',
  replace: 'Save the decision',
  accept: 'Accept the change',
};

export function DecideDialog(props: {
  item: ChangeItem;
  isDate: boolean;
  onClose: () => void;
  onDecided: () => void;
}) {
  const { item, isDate, onClose, onDecided } = props;
  const isDataset = item.kind === 'dataset';
  const form = useForm({
    initial: { answer: 'check' as Answer, replacement: '', reason: '', judge: '' },
    validate: ({ answer, reason, judge }) =>
      answer === 'accept'
        ? {
            reason: reason.trim() ? null : 'Write one sentence that says why.',
            judge: isDataset && !judge.trim() ? 'Enter the name of the person who decided.' : null,
          }
        : {},
    onSubmit: async ({ answer, replacement, reason, judge }) => {
      const params = { path: { item_id: item.id } };
      if (answer === 'check') {
        await unwrap(engine.POST('/api/v1/catalogue/updates/items/{item_id}/check', { params }));
        announce(`“${item.subject_name}” was checked again. It is allowed.`);
      } else if (answer === 'replace') {
        await unwrap(
          engine.POST('/api/v1/catalogue/updates/items/{item_id}/replace', {
            params,
            body: { replacement_id: replacement || null, reason },
          }),
        );
        announce(`The decision about “${item.subject_name}” was saved.`);
      } else {
        await unwrap(
          engine.POST('/api/v1/catalogue/updates/items/{item_id}/accept', {
            params,
            body: { reason, decided_by: judge },
          }),
        );
        announce(`The change was accepted for “${item.subject_name}”.`);
      }
      onDecided();
    },
  });
  const { answer } = form.values;
  return (
    <Dialog open title={`Decide about “${item.subject_name}”`} onClose={onClose}>
      <Form form={form} submitLabel={BUTTONS[answer]} onCancel={onClose}>
        <RadioField<Answer>
          label="What do you want to do?"
          {...form.field('answer')}
          options={[
            {
              value: 'check',
              label: 'Check it again',
              hint: isDate
                ? 'Looks at the day once more. This closes only when the model stays for more than 90 days.'
                : 'Asks with the terms, rules and approvals of today. This closes only when they allow this use.',
            },
            ...(isDataset
              ? []
              : [
                  {
                    value: 'replace' as const,
                    label: 'Use another model',
                    hint: 'Notes your decision. The app changes no line and no route by itself.',
                  },
                ]),
            {
              value: 'accept',
              label: 'Go on as before',
              hint: isDataset
                ? 'Your counsel decides whether these rows may still be used.'
                : 'Nothing changes. Your reason is kept in the activity log.',
            },
          ]}
        />
        {answer === 'replace' && (
          <>
            <Replacement
              item={item}
              value={form.values.replacement}
              onChange={(id) => form.set('replacement', id)}
            />
            <TextField label="Reason" optional maxLength={300} {...form.field('reason')} />
          </>
        )}
        {answer === 'accept' && (
          <>
            <TextField label="Reason" maxLength={300} {...form.field('reason')} />
            {isDataset && (
              <TextField
                label="Decided by"
                hint="For example the name of your counsel."
                maxLength={200}
                {...form.field('judge')}
              />
            )}
          </>
        )}
      </Form>
    </Dialog>
  );
}

function Replacement(props: {
  item: ChangeItem;
  value: string;
  onChange: (modelId: string) => void;
}) {
  const { item, value, onChange } = props;
  const models = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/catalogue/models', {
          signal,
          params: { query: item.project_id ? { project_id: item.project_id } : {} },
        }),
      ),
    [item.project_id],
  );
  if (models.status === 'error') {
    return (
      <Notice tone="warn" title="The models could not be loaded">
        You can save the decision without the name of the other model.
      </Notice>
    );
  }
  const rows = models.status === 'ready' ? models.data.items : [];
  return (
    <SelectField<string>
      label="Other model"
      hint={
        models.status === 'ready'
          ? 'The app checks that its terms allow this use.'
          : 'Loading models'
      }
      value={value}
      onChange={onChange}
      options={[
        { value: '', label: 'Not decided yet' },
        ...rows
          .filter((row) => row.id !== item.model_id)
          .map((row) => ({ value: row.id, label: row.name }))
          .sort((a, b) => a.label.localeCompare(b.label)),
      ]}
    />
  );
}
