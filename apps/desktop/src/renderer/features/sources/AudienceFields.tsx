import { unwrap } from '@nexgile/api-client';
import { Form, RadioField, TextAreaField, useForm } from '@nexgile/ui';
import { engine } from '../../app/engine';
import {
  AUDIENCES,
  type AudienceValues,
  audienceProblems,
  audienceValues,
  type NewSharing,
  type SourceSharing,
  toSharing,
} from './sharing';

/** The question that a source without its own permissions needs an answer to before its use. */
export function AudienceFields(props: {
  values: AudienceValues;
  set: (name: keyof AudienceValues, value: string) => void;
  errors: Partial<Record<keyof AudienceValues, string | null | undefined>>;
}) {
  const { values, set, errors } = props;
  return (
    <>
      <RadioField
        label="Who may see these documents?"
        hint="A model can tell what it learned to everybody who may use it. So the app has to know this before it uses the documents."
        value={values.audience}
        error={errors.audience}
        onChange={(value) => set('audience', value)}
        options={AUDIENCES}
      />
      {values.audience === 'chosen' && (
        <>
          <TextAreaField
            label="Groups"
            hint="One in each line, with the name or the ID that your sign-in service uses."
            optional
            rows={3}
            value={values.groups}
            error={errors.groups}
            onChange={(value) => set('groups', value)}
          />
          <TextAreaField
            label="People"
            hint="Their email addresses, one in each line."
            optional
            rows={3}
            spellCheck={false}
            value={values.people}
            error={errors.people}
            onChange={(value) => set('people', value)}
          />
        </>
      )}
    </>
  );
}

export function enterSharing(sourceId: string, body: NewSharing): Promise<SourceSharing> {
  return unwrap(
    engine.PUT('/api/v1/sources/connections/{source_id}/access', {
      params: { path: { source_id: sourceId } },
      body,
    }),
  );
}

/** Enter it later, or change it. */
export function AudienceForm(props: {
  sourceId: string;
  sharing: SourceSharing;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const { sourceId, sharing } = props;
  const form = useForm<AudienceValues>({
    initial: audienceValues(sharing),
    validate: audienceProblems,
    onSubmit: async (values) => {
      await enterSharing(sourceId, toSharing(values));
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save" onCancel={props.onCancel}>
      {sharing.source_tells && (
        <p>It counts only for documents whose permissions this source does not tell the app.</p>
      )}
      <AudienceFields values={form.values} set={form.set} errors={form.errors} />
      <p>
        It counts at once, also for documents that come later. The activity log keeps who changed
        it.
      </p>
    </Form>
  );
}
