import { CheckboxField, Form, SelectField, TextAreaField, useForm } from '@nexgile/ui';
import { chosenLanguages, LanguageFields, languageValues } from './Languages';
import { type How, type HowValues, TIMES } from './review';

/** How a document is read the next time. */
export function ReadAgainForm(props: {
  how?: How;
  submitLabel: string;
  onSubmit: (how: How) => Promise<void>;
  onCancel: () => void;
}) {
  const { how } = props;
  const [first = 'en', second = '', third = ''] = how?.languages ?? [];
  const form = useForm<HowValues>({
    initial: {
      ...languageValues(),
      first,
      second,
      third,
      asPictures: how?.force_ocr ?? false,
      seconds: String(how?.seconds ?? 600),
    },
    onSubmit: (values) =>
      props.onSubmit({
        languages: chosenLanguages(values),
        force_ocr: values.asPictures,
        seconds: Number(values.seconds),
      }),
  });
  const known = TIMES.some(({ value }) => value === form.values.seconds);
  return (
    <Form form={form} submitLabel={props.submitLabel} onCancel={props.onCancel}>
      <LanguageFields values={form.values} set={form.set} />
      <CheckboxField
        label="Read every page as a picture"
        hint="Helps when a PDF has its own text, but the letters in it are wrong."
        {...form.check('asPictures')}
      />
      <SelectField
        label="Longest time for one document"
        {...form.field('seconds')}
        options={[
          ...(known
            ? []
            : [{ value: form.values.seconds, label: `${form.values.seconds} seconds` }]),
          ...TIMES,
        ]}
      />
      <p>
        Corrections that a person made stay, where the new text has the same words. The next
        versions of the file are read in the same way.
      </p>
    </Form>
  );
}

const MOST = 300;

/** Why a document is left out. */
export function LeaveOutForm(props: {
  submitLabel: string;
  onSubmit: (reason: string) => Promise<void>;
  onCancel: () => void;
}) {
  const form = useForm({
    initial: { reason: '' },
    validate: ({ reason }) => ({
      reason: reason.trim() ? null : 'Write in a few words why it is left out.',
    }),
    onSubmit: ({ reason }) => props.onSubmit(reason),
  });
  return (
    <Form form={form} submitLabel={props.submitLabel} onCancel={props.onCancel}>
      <p>
        Nothing new is made from it. Training pairs that were made from it are flagged, and stay
        until somebody removes them. You can take it back later.
      </p>
      <TextAreaField
        label="Reason"
        hint="Others see it with the document and in the activity log. Leave out names and secrets."
        rows={3}
        maxLength={MOST}
        {...form.field('reason')}
      />
    </Form>
  );
}
