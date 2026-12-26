/** The models that can get requests: tuned versions, and models outside of the app. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatDuration,
  Load,
  RadioField,
  StatusLabel,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useDecision } from './Decision';
import { errorWords } from './log';
import { projectOf, RouterFrame, useEvery } from './RouterFrame';
import { KINDS, type Model } from './words';

export function ModelsScreen(props: ScreenProps) {
  const [editing, setEditing] = useState<Model | 'new' | null>(null);
  const [removing, setRemoving] = useState<Model | null>(null);
  const models = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/targets', { signal })),
    [],
  );
  // A model can fail and come back at any time.
  useEvery(5, models.status === 'ready' ? models.reload : null);
  const add = (
    <Button variant="primary" icon="add" onClick={() => setEditing('new')}>
      Add a model
    </Button>
  );
  return (
    <RouterFrame active="/router/models" projectId={projectOf(props)} actions={add}>
      <Card title="Models">
        <Load
          state={models}
          loadingLabel="Loading the models"
          isEmpty={(list) => list.length === 0}
          whenEmpty={
            <EmptyState title="No model yet">
              Versions of your model lines appear here by themselves while they are served. Add the
              frontier model that your agents use today, and compare from there.
            </EmptyState>
          }
        >
          {(list) => (
            <DataTable
              label="Models"
              layout="fit"
              rows={list}
              rowId={(row) => row.target.id}
              columns={[
                { id: 'name', header: 'Name', cell: (row) => row.target.name, grow: 2 },
                { id: 'kind', header: 'Kind', cell: (row) => KINDS[row.target.kind] },
                {
                  id: 'region',
                  header: 'Region',
                  cell: (row) =>
                    row.target.region === 'local'
                      ? 'This computer'
                      : (row.target.region ?? 'Not known'),
                },
                {
                  id: 'state',
                  header: 'State',
                  cell: (row) => (
                    <>
                      <ModelState model={row} />
                      <Terms model={row} />
                    </>
                  ),
                  minWidth: 12,
                  grow: 3,
                },
                {
                  id: 'change',
                  header: 'Change',
                  cell: (row) =>
                    row.base_url === null ? (
                      <RunsIn model={row} />
                    ) : (
                      <span className="nx-card-actions">
                        <Button size="small" onClick={() => setEditing(row)}>
                          Change
                        </Button>
                        <Button size="small" onClick={() => setRemoving(row)}>
                          Remove
                        </Button>
                      </span>
                    ),
                  minWidth: 12,
                },
              ]}
            />
          )}
        </Load>
      </Card>
      <Dialog
        open={editing !== null}
        title={editing === 'new' || editing === null ? 'Add a model' : editing.target.name}
        onClose={() => setEditing(null)}
      >
        <ModelForm
          model={editing === 'new' ? null : editing}
          onCancel={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            models.reload();
          }}
        />
      </Dialog>
      <ConfirmDialog
        open={removing !== null}
        title={`Remove “${removing?.target.name ?? ''}”?`}
        confirmLabel="Remove the model"
        danger
        onClose={() => setRemoving(null)}
        onConfirm={async () => {
          if (!removing) return;
          const path = { params: { path: { target_id: removing.target.id } } };
          await unwrap(engine.DELETE('/api/v1/router/targets/{target_id}', path));
          setRemoving(null);
          models.reload();
        }}
      >
        The app also deletes the key of its service. Entries in the decision log stay.
      </ConfirmDialog>
    </RouterFrame>
  );
}

function ModelState({ model }: { model: Model }) {
  if (!model.target.ready) {
    return <StatusLabel tone="bad">{model.target.not_ready_reason}</StatusLabel>;
  }
  if (!model.pause) return <StatusLabel tone="good">Ready</StatusLabel>;
  const { error_code: code, errors_in_a_row: errors, next_trial_at: next } = model.pause;
  const seconds = Math.ceil((Date.parse(next) - Date.now()) / 1000);
  return (
    <>
      <StatusLabel tone="warn">Paused after {errors} errors in a row</StatusLabel>
      <p className="nx-hint">
        {errorWords(code)} Its requests go to the next model.{' '}
        {seconds > 0
          ? `One request tries it again in ${formatDuration(seconds)}.`
          : 'The next request tries it again.'}
      </p>
    </>
  );
}

/** `serving` starts and stops these: on this computer, or a copy at another place. */
function RunsIn({ model: { target } }: { model: Model }) {
  if (target.price_path === null) return 'Runs in the app';
  return <Link to="/serving/outside">See “Other places”</Link>;
}

/** It may be used, but its terms say something that a person should know. */
function Terms({ model }: { model: Model }) {
  const { warnings, target } = model;
  if (warnings.length === 0) return null;
  return (
    <>
      <StatusLabel tone="warn">Look at its terms</StatusLabel>
      {warnings.map((warning) => (
        <p key={warning} className="nx-hint">
          {warning}
        </p>
      ))}
      {target.model_id && (
        <Link to={`/catalogue/models/${encodeURIComponent(target.model_id)}`}>
          Open “{target.name}” in the catalogue
        </Link>
      )}
    </>
  );
}

type OutsideKind = 'open' | 'frontier';

function ModelForm(props: { model: Model | null; onSaved: () => void; onCancel: () => void }) {
  const { model } = props;
  const { notice, orWait } = useDecision();
  const form = useForm({
    initial: {
      name: model?.target.name ?? '',
      kind: (model?.target.kind ?? 'frontier') as OutsideKind,
      model_id: model?.target.model_id ?? '',
      base_url: model?.base_url ?? '',
      upstream_model: model?.upstream_model ?? '',
      region: model?.target.region ?? '',
      price_path: model?.target.price_path ?? '',
      api_key: '',
      session_only: false,
    },
    validate: (values) => ({
      name: values.name.trim() ? null : 'Enter a name.',
      model_id: values.model_id.trim() ? null : 'Enter the ID of the model in the catalogue.',
      base_url: /^https?:\/\/./.test(values.base_url.trim())
        ? null
        : 'Enter an address that starts with https://.',
      upstream_model: values.upstream_model.trim() ? null : 'Enter the name of the model.',
    }),
    onSubmit: async (values) => {
      const body = {
        name: values.name.trim(),
        kind: values.kind,
        model_id: values.model_id.trim(),
        base_url: values.base_url.trim(),
        upstream_model: values.upstream_model.trim(),
        region: values.region.trim() || null,
        price_path: values.price_path.trim() || null,
        api_key: values.api_key.trim() || null,
        session_only: values.session_only,
      };
      const step = unwrap(
        model
          ? engine.PUT('/api/v1/router/targets/{target_id}', {
              params: { path: { target_id: model.target.id } },
              body,
            })
          : engine.POST('/api/v1/router/targets', { body }),
      );
      if (await orWait(step)) props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel={model ? 'Save' : 'Add the model'} onCancel={props.onCancel}>
      {notice}
      <TextField label="Name" maxLength={200} {...form.field('name')} />
      <RadioField<OutsideKind>
        label="Kind"
        inline
        options={[
          { value: 'frontier', label: KINDS.frontier },
          { value: 'open', label: KINDS.open },
        ]}
        {...form.field('kind')}
      />
      <TextField
        label="Model in the catalogue"
        hint="The app checks its licence before it sends a request."
        {...form.field('model_id')}
      />
      <TextField
        label="Address of the service"
        hint="OpenAI-compatible, up to and with /v1. Allow this address on the screen “Outgoing connections” too."
        {...form.field('base_url')}
      />
      <TextField
        label="Name of the model at this service"
        hint="What the service expects in the field “model”."
        {...form.field('upstream_model')}
      />
      <TextField
        label="Region"
        optional
        hint="Where the service processes the data. Without it, requests with a limit on the region never go there."
        {...form.field('region')}
      />
      <TextField
        label="Way of buying"
        optional
        hint="As in the price book, for example direct:provider. Without it, the cost is not known."
        {...form.field('price_path')}
      />
      <TextField
        label="Key of the service"
        type="password"
        autoComplete="off"
        optional
        hint={
          model?.has_key
            ? 'A key is stored. Leave this empty to keep it.'
            : 'It goes into the password store of your operating system.'
        }
        {...form.field('api_key')}
      />
      <CheckboxField
        label="Keep the key only until the app closes"
        hint="For a computer without a password store."
        {...form.check('session_only')}
      />
    </Form>
  );
}
