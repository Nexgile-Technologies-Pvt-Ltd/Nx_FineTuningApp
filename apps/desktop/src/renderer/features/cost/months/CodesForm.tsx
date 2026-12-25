/** What the finance system of the customer calls each business unit, cost centre and kind of work. */
import { unwrap } from '@nexgile/api-client';
import { Form, Load, TextField, useForm, useRequest } from '@nexgile/ui';
import { engine } from '../../../app/engine';
import { CODE_KINDS, type Code, codeLabel } from './words';

interface Props {
  onSaved: () => void;
  onCancel: () => void;
}

export function CodesForm(props: Props) {
  const codes = useRequest((signal) => unwrap(engine.GET('/api/v1/cost/codes', { signal })), []);
  return (
    <Load state={codes} loadingLabel="Loading the codes">
      {({ items }) => <Fields items={items} {...props} />}
    </Load>
  );
}

const keyOf = (code: Code): string => `${code.kind}:${code.value}`;

function Fields({ items, onSaved, onCancel }: Props & { items: Code[] }) {
  const form = useForm<Record<string, string>>({
    initial: Object.fromEntries(items.map((it) => [keyOf(it), it.code])),
    onSubmit: async (values) => {
      for (const it of items) {
        const code = (values[keyOf(it)] ?? '').trim();
        if (code !== it.code) {
          await unwrap(engine.POST('/api/v1/cost/codes', { body: { ...it, code } }));
        }
      }
      onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save the codes" onCancel={onCancel}>
      <p>
        The files have a column for each code, beside the name in the app. Leave a field empty when
        there is no code. Closed months keep the codes that they were closed with.
      </p>
      {(Object.keys(CODE_KINDS) as Array<Code['kind']>).map((kind) => (
        <fieldset key={kind} className="nx-field nx-fieldset nx-stack">
          <legend className="nx-label">{CODE_KINDS[kind]}</legend>
          {items
            .filter((it) => it.kind === kind)
            .map((it) => (
              <TextField
                key={keyOf(it)}
                label={codeLabel(it)}
                maxLength={100}
                optional
                {...form.field(keyOf(it))}
              />
            ))}
        </fieldset>
      ))}
    </Form>
  );
}
