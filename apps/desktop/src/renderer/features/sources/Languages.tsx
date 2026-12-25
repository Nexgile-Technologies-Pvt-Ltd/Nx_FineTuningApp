import type { Schemas } from '@nexgile/api-client';
import { unwrap } from '@nexgile/api-client';
import { Form, SelectField, useForm, useRequest } from '@nexgile/ui';
import { engine } from '../../app/engine';
import { changeSource } from './requests';

export interface LanguageValues {
  first: string;
  second: string;
  third: string;
}

export function languageValues(source?: Schemas['SourceInfo']): LanguageValues {
  const [first = 'en', second = '', third = ''] = source?.reading.languages ?? [];
  return { first, second, third };
}

export function chosenLanguages({ first, second, third }: LanguageValues): string[] {
  return [...new Set([first, second, third].filter(Boolean))];
}

/** The languages of scanned pages. Files with their own text need no choice. */
export function LanguageFields(props: {
  values: LanguageValues;
  set: (name: keyof LanguageValues, value: string) => void;
}) {
  const { values, set } = props;
  const state = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/sources/languages', { signal })),
    [],
  );
  const known = state.status === 'ready' ? state.data : [];
  // Without the list, for example when the engine restarts, the present choice stays.
  const listed = (value: string) =>
    known.some(({ code }) => code === value) || !value ? [] : [{ value, label: value }];
  const options = known.map(({ code, name }) => ({ value: code, label: name }));
  const none = { value: '', label: 'None' };
  return (
    <>
      <SelectField
        label="Language of scanned pages"
        hint="For pages that are pictures, such as scans and faxes. Other pages are read in every language."
        name="first"
        value={values.first}
        onChange={(value) => set('first', value)}
        options={[...listed(values.first), ...options]}
      />
      <SelectField
        label="Second language of scanned pages"
        optional
        name="second"
        value={values.second}
        onChange={(value) => set('second', value)}
        options={[none, ...listed(values.second), ...options]}
      />
      <SelectField
        label="Third language of scanned pages"
        optional
        name="third"
        value={values.third}
        onChange={(value) => set('third', value)}
        options={[none, ...listed(values.third), ...options]}
      />
    </>
  );
}

/** For files that were added by hand. Everything else about them is fixed. */
export function LanguagesForm(props: {
  source: Schemas['SourceInfo'];
  onSaved: () => void;
  onCancel: () => void;
}) {
  const form = useForm({
    initial: languageValues(props.source),
    onSubmit: async (values) => {
      await changeSource(props.source.id, { reading: { languages: chosenLanguages(values) } });
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save changes" onCancel={props.onCancel}>
      <p>The change counts for files that are read from now on.</p>
      <LanguageFields values={form.values} set={form.set} />
    </Form>
  );
}
