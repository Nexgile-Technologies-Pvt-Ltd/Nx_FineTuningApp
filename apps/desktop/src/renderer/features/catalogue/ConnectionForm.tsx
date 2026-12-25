/** Add or change a connection to a model service. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  CheckboxField,
  Form,
  Notice,
  NumberField,
  parseNumber,
  plural,
  SelectField,
  TextField,
  useForm,
} from '@nexgile/ui';
import { engine } from '../../app/engine';
import type { Connection, ConnectionKind, ModelRow, NewConnection } from './words';

type Offered = { row: number; model_id: string; service_name: string };

const MOST_PARALLEL = 64;

export function ConnectionForm(props: {
  connection: Connection | null;
  kinds: ConnectionKind[];
  models: ModelRow[];
  onSaved: () => void;
  onCancel: () => void;
}) {
  const { connection, kinds, models, onSaved, onCancel } = props;
  const form = useForm({
    initial: {
      kind: connection?.kind ?? ('anthropic' as NewConnection['kind']),
      name: connection?.name ?? '',
      base_url: connection?.base_url ?? '',
      path: connection?.path ?? '',
      key: '',
      max_parallel: String(connection?.max_parallel ?? 8),
      offered: firstRows(connection),
      allow_address: connection?.address_allowed ?? false,
      internal: connection?.address_internal ?? false,
      session_only: false,
    },
    validate: (values) => {
      const parallel = parseNumber(values.max_parallel);
      const wrong = parallel === null || !Number.isInteger(parallel) || parallel < 1;
      const own = values.kind === 'compatible';
      const complete = values.offered.every((row) => row.model_id && row.service_name.trim());
      return {
        name: values.name.trim() ? null : 'Enter a name.',
        base_url:
          own && !/^https?:\/\/[^/\s]+/.test(values.base_url.trim())
            ? 'Enter the whole address, for example https://models.example.com/v1'
            : null,
        key: own || connection || values.key.trim() ? null : 'Enter the key of the service.',
        max_parallel:
          wrong || parallel > MOST_PARALLEL
            ? `Enter a whole number from 1 to ${MOST_PARALLEL}.`
            : null,
        offered: own && !complete ? 'Choose the model and enter its name in each row.' : null,
      };
    },
    onSubmit: async (values) => {
      const own = values.kind === 'compatible';
      const body: NewConnection = {
        name: values.name.trim(),
        kind: values.kind,
        base_url: own ? values.base_url.trim() : null,
        path: own ? values.path.trim() || null : null,
        max_parallel: parseNumber(values.max_parallel) ?? 8,
        models: own
          ? values.offered.map((row) => ({
              model_id: row.model_id,
              service_name: row.service_name.trim(),
            }))
          : null,
        key: values.key.trim() || null,
        session_only: values.session_only,
        allow_address: values.allow_address,
        internal: own && values.internal,
      };
      await unwrap(
        connection
          ? engine.PUT('/api/v1/llm/connections/{connection_id}', {
              params: { path: { connection_id: connection.id } },
              body,
            })
          : engine.POST('/api/v1/llm/connections', { body }),
      );
      onSaved();
    },
  });
  const { values } = form;
  const own = values.kind === 'compatible';
  const kind = kinds.find((one) => one.kind === values.kind);
  const known = models.filter((model) => model.provider === values.kind);

  return (
    <Form
      form={form}
      submitLabel={connection ? 'Save connection' : 'Add connection'}
      onCancel={onCancel}
    >
      <SelectField<NewConnection['kind']>
        label="Service"
        {...form.field('kind')}
        disabled={connection !== null}
        options={kinds.map((one) => ({ value: one.kind, label: one.title }))}
      />
      <TextField label="Name" maxLength={80} {...form.field('name')} />
      {own && (
        <TextField
          label="Address"
          hint="As in the documentation of the service. It often ends in /v1, for example https://models.example.com/v1"
          dir="ltr"
          {...form.field('base_url')}
        />
      )}
      <TextField
        label="Key"
        type="password"
        autoComplete="off"
        dir="ltr"
        optional={own || connection !== null}
        hint={
          connection?.has_key
            ? 'Leave it empty to keep the key that is there.'
            : 'It goes into the secret store of your operating system. No screen shows it again.'
        }
        {...form.field('key')}
      />
      {own ? (
        <ModelRows
          rows={values.offered}
          models={models}
          error={form.errors.offered}
          onChange={(rows) => form.set('offered', rows)}
        />
      ) : (
        <Notice
          tone="info"
          title={`It offers ${plural(known.length, 'model', 'models')} of the catalogue: ${known
            .map((model) => model.name)
            .join(', ')}.`}
        />
      )}
      {own && (
        <TextField
          label="Way of buying"
          optional
          hint="As in the price book, for example direct:provider-name. Without a price there, the cost of these calls stays unknown, and a budget stops them."
          dir="ltr"
          {...form.field('path')}
        />
      )}
      <NumberField
        label="Calls at the same time"
        hint="Lower it when the service often says that it is busy."
        {...form.field('max_parallel')}
      />
      <CheckboxField
        label={`Let the app send questions to ${hostOf(own ? values.base_url : kind?.base_url) || 'this address'}`}
        hint="The questions can hold text from your documents. Without this, the connection stays off."
        {...form.check('allow_address')}
      />
      {own && (
        <CheckboxField
          label="This address is inside our network or on this computer"
          {...form.check('internal')}
        />
      )}
      <CheckboxField
        label="Keep the key only until the app closes"
        hint="For a computer without a safe place for keys."
        {...form.check('session_only')}
      />
    </Form>
  );
}

function ModelRows(props: {
  rows: Offered[];
  models: ModelRow[];
  error: string | null | undefined;
  onChange: (rows: Offered[]) => void;
}) {
  const { rows, models, error, onChange } = props;
  const change = (row: number, more: Partial<Offered>) =>
    onChange(rows.map((one) => (one.row === row ? { ...one, ...more } : one)));
  return (
    <fieldset className="nx-stack">
      <legend className="nx-label">Models</legend>
      <div className="nx-hint">
        Choose the model that the service really runs. Its terms in the catalogue decide what the
        app may do with its answers.
      </div>
      {rows.map((row, index) => (
        <div className="nx-row" key={row.row}>
          <SelectField<string>
            label={`Model ${index + 1}`}
            placeholder="Choose one"
            value={row.model_id}
            onChange={(model_id) => change(row.row, { model_id })}
            options={models.map((model) => ({ value: model.id, label: model.name }))}
          />
          <TextField
            label={`Name of model ${index + 1} at the service`}
            dir="ltr"
            value={row.service_name}
            error={error && !(row.model_id && row.service_name.trim()) ? error : null}
            onChange={(service_name) => change(row.row, { service_name })}
          />
          <Button
            size="small"
            aria-label={`Remove model ${index + 1}`}
            blockedReason={rows.length === 1 ? 'A connection needs one model.' : undefined}
            onClick={() => onChange(rows.filter((one) => one.row !== row.row))}
          >
            Remove
          </Button>
        </div>
      ))}
      <div>
        <Button size="small" icon="add" onClick={() => onChange([...rows, newRow(rows)])}>
          Add another model
        </Button>
      </div>
    </fieldset>
  );
}

function firstRows(connection: Connection | null): Offered[] {
  if (connection?.kind !== 'compatible') return [newRow([])];
  return connection.models.map((model, row) => ({ row, ...model }));
}

function newRow(rows: Offered[]): Offered {
  return { row: Math.max(-1, ...rows.map((one) => one.row)) + 1, model_id: '', service_name: '' };
}

function hostOf(address: string | null | undefined): string {
  return URL.canParse(address ?? '') ? new URL(address ?? '').host : '';
}
