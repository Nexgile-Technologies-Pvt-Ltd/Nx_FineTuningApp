import { CheckboxField, Form, SelectField, TextAreaField, useForm, useRequest } from '@nexgile/ui';
import { chosenLanguages, LanguageFields, languageValues } from './Languages';
import { loadReaders, READER_WORDS, type ReaderKind } from './readers';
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
      reader: '',
      seconds: String(how?.seconds ?? 600),
    },
    onSubmit: (values) =>
      props.onSubmit({
        languages: chosenLanguages(values),
        force_ocr: values.asPictures,
        seconds: Number(values.seconds),
        reader: values.asPictures ? 'documents' : ((values.reader || null) as ReaderKind | null),
      }),
  });
  const readers = useRequest(loadReaders, []);
  const ready = readers.status === 'ready' ? readers.data.readers : [];
  const known = TIMES.some(({ value }) => value === form.values.seconds);
  return (
    <Form form={form} submitLabel={props.submitLabel} onCancel={props.onCancel}>
      <SelectField
        label="Reader"
        hint={
          form.values.asPictures
            ? 'Only the document reader can read every page as a picture.'
            : how?.reader
              ? `It was read with this one: ${READER_WORDS[how.reader]}.`
              : 'A reader that does not read a type of file leaves it as it is.'
        }
        name="reader"
        value={form.values.asPictures ? 'documents' : form.values.reader}
        disabled={form.values.asPictures}
        onChange={(value) => form.set('reader', value)}
        options={[
          { value: '', label: 'The one that the source uses' },
          ...ready
            .filter(({ is_ready, kind }) => is_ready || kind === 'documents')
            .map(({ kind, label }) => ({ value: kind, label })),
        ]}
      />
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
