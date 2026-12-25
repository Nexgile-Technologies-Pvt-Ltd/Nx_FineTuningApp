import { type Schemas, unwrap } from '@nexgile/api-client';
import { CheckboxField, Form, RadioField, TextField, useForm } from '@nexgile/ui';
import { engine } from '../../app/engine';
import { AudienceFields } from './AudienceFields';
import { Guide } from './Guide';
import { chosenLanguages, LanguageFields, languageValues } from './Languages';
import { firstValues, type RemoteKind, shownFields, toSave } from './remote';
import { changeSource } from './requests';
import { audienceProblems, audienceValues, toSharing } from './sharing';

type Source = Schemas['SourceInfo'];

const TYPED = 'remote.';

/** Connect a source on another computer, or change one. It names each address before it asks. */
export function RemoteForm(props: {
  kind: RemoteKind;
  projectId: string;
  source?: Source;
  onSaved: (saved: Source) => void;
  onCancel: () => void;
}) {
  const { kind, source } = props;
  const first = firstValues(kind, source);
  // SharePoint and some others say it for each document. For the rest, a person has to.
  const asksForAudience = !source && !kind.tellsAccess;
  const form = useForm<Record<string, string | boolean>>({
    initial: {
      name: source?.name ?? '',
      allow: source ? source.addresses.every((address) => address.is_allowed) : false,
      session_only: false,
      ...languageValues(source),
      ...audienceValues(),
      ...Object.fromEntries(Object.entries(first).map(([name, value]) => [TYPED + name, value])),
    },
    validate: (values) => {
      const typed = typedIn(values);
      const wrong = shownFields(kind, typed).map((field) => {
        // The secret that is already there stays when nothing is typed.
        if (field.type === 'secret' && source && !typed[field.name]) {
          return [TYPED + field.name, null];
        }
        return [TYPED + field.name, field.wrong?.(typed[field.name]?.trim() ?? '') ?? null];
      });
      return {
        name: String(values['name']).trim() ? null : 'Enter a name, for example “Claims 2026”.',
        allow: values['allow'] ? null : 'Without this, the app cannot reach the source.',
        ...(asksForAudience ? audienceProblems(audience(values)) : {}),
        ...Object.fromEntries(wrong),
      };
    },
    onSubmit: async (values) => {
      const { settings, secrets } = toSave(kind, typedIn(values));
      const both = {
        name: String(values['name']).trim(),
        settings,
        secrets,
        reading: { languages: chosenLanguages(languages(values)) },
        session_only: values['session_only'] === true,
        allow_addresses: kind.addresses(typedIn(values)),
      };
      const saved = source
        ? await changeSource(source.id, both)
        : await unwrap(
            engine.POST('/api/v1/sources/connections', {
              body: {
                ...both,
                project_id: props.projectId,
                kind: kind.kind,
                rules: { include: [], exclude: [], media_types: [] },
                ...(asksForAudience ? { sharing: toSharing(audience(values)) } : {}),
              },
            }),
          );
      props.onSaved(saved);
    },
  });
  const typed = typedIn(form.values);
  const shown = shownFields(kind, typed);
  const asksForSecret = shown.some((field) => field.type === 'secret');

  return (
    <Form form={form} submitLabel={source ? 'Save changes' : 'Connect'} onCancel={props.onCancel}>
      <p>{kind.intro}</p>
      <Guide kind={kind.kind} />
      {shown.map((field) => {
        const name = TYPED + field.name;
        const common = {
          label: field.label,
          error: form.errors[name],
          value: typed[field.name] ?? '',
          onChange: (value: string) => form.set(name, value),
        };
        if (field.type === 'choice') {
          return <RadioField key={name} {...common} options={field.options ?? []} />;
        }
        const secret = field.type === 'secret';
        return (
          <TextField
            key={name}
            {...common}
            name={name}
            hint={
              secret && source
                ? `${field.hint} Leave it empty to keep the one that is there.`
                : field.hint
            }
            optional={field.optional === true || (secret && source !== undefined)}
            type={secret ? 'password' : 'text'}
            autoComplete="off"
            spellCheck={false}
            dir="ltr"
          />
        );
      })}
      <TextField
        label="Name"
        hint="How this source is called in the app."
        name="name"
        value={String(form.values['name'])}
        error={form.errors['name']}
        onChange={(value) => form.set('name', value)}
        maxLength={200}
      />
      {asksForAudience && (
        <AudienceFields
          values={audience(form.values)}
          set={(name, value) => form.set(name, value)}
          errors={form.errors}
        />
      )}
      {kind.tellsAccess && !source && (
        <p>At each sync, the app also asks this source who may see each document.</p>
      )}
      <LanguageFields
        values={languages(form.values)}
        set={(name, value) => form.set(name, value)}
      />
      {asksForSecret && (
        <CheckboxField
          label="Keep the secret only until the app closes"
          hint="For a computer without a safe place for secrets. A schedule then stops with the app."
          checked={form.values['session_only'] === true}
          onChange={(value) => form.set('session_only', value)}
        />
      )}
      <CheckboxField
        label={`Let the app connect to ${kind.addresses(typed).join(', ')}`}
        hint="The app only reads there. It asks again before it connects to anything else for this source. You can take this back under Security."
        error={form.errors['allow']}
        checked={form.values['allow'] === true}
        onChange={(value) => form.set('allow', value)}
      />
    </Form>
  );
}

function typedIn(values: Record<string, string | boolean>): Record<string, string> {
  return Object.fromEntries(
    Object.entries(values)
      .filter(([name]) => name.startsWith(TYPED))
      .map(([name, value]) => [name.slice(TYPED.length), String(value)]),
  );
}

function languages(values: Record<string, string | boolean>) {
  return {
    first: String(values['first'] ?? ''),
    second: String(values['second'] ?? ''),
    third: String(values['third'] ?? ''),
  };
}

function audience(values: Record<string, string | boolean>) {
  return {
    audience: String(values['audience'] ?? ''),
    people: String(values['people'] ?? ''),
    groups: String(values['groups'] ?? ''),
  };
}
