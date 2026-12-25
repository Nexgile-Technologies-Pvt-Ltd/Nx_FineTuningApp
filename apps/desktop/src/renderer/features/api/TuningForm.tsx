/** What a person says once for a model line, because a script for OpenAI cannot say it. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Form,
  type FormErrors,
  Load,
  Notice,
  RadioField,
  SelectField,
  TextAreaField,
  TextField,
  Toolbar,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { engine } from '../../app/engine';

type Settings = Schemas['TuningSettings'];
type Choices = Schemas['TuningChoices'];

interface Name {
  /** Stays the same while the row is edited. */
  key: number;
  name: string;
  modelId: string;
}

interface Values {
  names: readonly Name[];
  written_by: 'people' | 'model' | '';
  writer_model_id: string;
  licence: string;
  target_id: string;
}

const MOST_NAMES = 100;

const valuesOf = (settings: Settings): Values => ({
  names: Object.entries(settings.names ?? {}).map(([name, modelId], key) => ({
    key,
    name,
    modelId,
  })),
  written_by: settings.written_by ?? '',
  writer_model_id: settings.writer_model_id ?? '',
  licence: settings.licence ?? '',
  target_id: settings.target_id ?? 'local',
});

export function wrongIn(values: Values): FormErrors<Values> {
  const names = values.names.map((one) => one.name.trim());
  return {
    names: values.names.some((one) => !one.name.trim() || !one.modelId)
      ? 'Give each line a name and a model, or remove it.'
      : new Set(names).size < names.length
        ? 'The same name stands there twice.'
        : undefined,
    writer_model_id:
      values.written_by === 'model' && !values.writer_model_id
        ? 'Choose the model that wrote the answers.'
        : undefined,
  };
}

const wanted = (values: Values): Choices => ({
  names: Object.fromEntries(values.names.map((one) => [one.name.trim(), one.modelId])),
  written_by: values.written_by || null,
  writer_model_id: values.written_by === 'model' ? values.writer_model_id : null,
  licence: values.licence,
  target_id: values.target_id,
});

export function TuningForm(props: {
  projectId: string;
  settings: Settings;
  mayChange: boolean;
  onSaved: () => void;
}) {
  const { projectId, settings, mayChange, onSaved } = props;
  const { line_id } = settings;
  const lists = useRequest(
    async (signal) => {
      const [launch, writers] = await Promise.all([
        unwrap(
          engine.GET('/api/v1/training/options', {
            params: { query: { project_id: projectId, line_id } },
            signal,
          }),
        ),
        unwrap(
          engine.GET('/api/v1/catalogue/models', {
            params: { query: { project_id: projectId, use: ['chat'] } },
            signal,
          }),
        ),
      ]);
      return { ...launch, writers: writers.items };
    },
    [projectId, line_id],
  );
  const form = useForm<Values>({
    initial: valuesOf(settings),
    validate: wrongIn,
    onSubmit: async (values) => {
      const params = { path: { line_id } };
      await unwrap(
        engine.PUT('/api/v1/api/lines/{line_id}/tuning', { params, body: wanted(values) }),
      );
      onSaved();
    },
  });
  const { names, written_by } = form.values;
  const change = (key: number, part: Partial<Name>) =>
    form.set(
      'names',
      names.map((one) => (one.key === key ? { ...one, ...part } : one)),
    );
  const add = () => {
    const key = Math.max(-1, ...names.map((one) => one.key)) + 1;
    form.set('names', [...names, { key, name: '', modelId: '' }]);
  };

  return (
    <Load state={lists} loadingLabel="Loading models and computers">
      {({ models, targets, writers }) => (
        <Form
          form={form}
          submitLabel="Save"
          blockedReason={mayChange ? null : 'Only somebody who may build in this project can.'}
        >
          <fieldset className="nx-field nx-fieldset">
            <legend className="nx-label">Which model here a name stands for</legend>
            <div className="nx-hint">
              A script names a model of OpenAI, and none of them can be trained here. Choose the
              model that takes its place.
            </div>
            <div className="nx-stack">
              {names.map((one, index) => (
                <Toolbar key={one.key} label={`Name ${index + 1}`}>
                  <TextField
                    label="Name in the script"
                    spellCheck={false}
                    autoComplete="off"
                    maxLength={300}
                    value={one.name}
                    onChange={(name) => change(one.key, { name })}
                  />
                  <SelectField
                    label="Model that is trained"
                    placeholder="Choose a model"
                    value={one.modelId}
                    onChange={(modelId) => change(one.key, { modelId })}
                    options={withOld(models, one.modelId).map((it) => ({
                      value: it.id,
                      label: it.name,
                      blockedReason: it.blocked_reason ?? undefined,
                    }))}
                  />
                  <Button
                    aria-label={`Remove the name ${one.name || index + 1}`}
                    onClick={() =>
                      form.set(
                        'names',
                        names.filter((it) => it.key !== one.key),
                      )
                    }
                  >
                    Remove
                  </Button>
                </Toolbar>
              ))}
              {form.errors.names && <Notice tone="bad">{form.errors.names}</Notice>}
              <div>
                <Button
                  onClick={add}
                  blockedReason={
                    names.length < MOST_NAMES ? null : `There are ${MOST_NAMES} names already.`
                  }
                >
                  Add a name
                </Button>
              </div>
            </div>
          </fieldset>
          <RadioField<'people' | 'model' | ''>
            label="Who wrote the answers in the files?"
            hint="Many model providers forbid that their answers train another model. If you do not know it, ask the person who made the files."
            options={[
              { value: 'people', label: 'People' },
              { value: 'model', label: 'A model' },
            ]}
            {...form.field('written_by')}
          />
          {written_by === 'model' && (
            <SelectField
              label="Model that wrote the answers"
              hint="The licence gate asks the same as for a teacher in this app, each time a job starts."
              placeholder="Choose a model"
              options={withOld(writers, form.values.writer_model_id).map((it) => ({
                value: it.id,
                label: it.name,
              }))}
              {...form.field('writer_model_id')}
            />
          )}
          <TextAreaField
            label="What allows you to use the data"
            hint="For example a licence, a contract, or “Our own data”. It stays with each dataset that a job makes."
            rows={2}
            maxLength={500}
            {...form.field('licence')}
          />
          <SelectField
            label="Computer that trains"
            options={withOld(targets, form.values.target_id).map((it) => ({
              value: it.id,
              label: it.name,
            }))}
            {...form.field('target_id')}
          />
        </Form>
      )}
    </Load>
  );
}

/** What was chosen earlier stays visible, also when it is gone from the list. */
function withOld<T extends { id: string; name: string }>(
  list: readonly T[],
  chosen: string,
): ReadonlyArray<{ id: string; name: string; blocked_reason?: string | null }> {
  if (!chosen || list.some((it) => it.id === chosen)) return list;
  return [...list, { id: chosen, name: `${chosen} (not in the list any more)` }];
}
