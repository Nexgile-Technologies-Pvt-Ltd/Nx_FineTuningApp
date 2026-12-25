/** GPUs that are paid by the hour: what a person says about them, and what follows from it. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ConfirmDialog,
  DataTable,
  Dialog,
  Form,
  formatNumber,
  Load,
  Notice,
  NumberField,
  parseNumber,
  SelectField,
  StatusLabel,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { assumptionWords, money, type OwnGpus, howBusy } from './prices';

const nameOf = (gpus: OwnGpus) => gpus.name ?? 'This computer';

export function OwnGpusCard({ onChanged }: { onChanged: () => void }) {
  const [version, setVersion] = useState(0);
  const [editing, setEditing] = useState<OwnGpus | null>(null);
  const [removing, setRemoving] = useState<OwnGpus | null>(null);
  const list = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/own-gpus', { signal })),
    [version],
  );
  function changed() {
    setEditing(null);
    setRemoving(null);
    setVersion((old) => old + 1);
    onChanged();
  }
  return (
    <Card title="GPUs that you pay by the hour">
      <div className="nx-stack">
        <p className="nx-hint">
          Such a GPU costs the same whether it works or waits. So the app spreads its paid hours
          over the tokens that it really processed in the last 7 full days.
        </p>
        <Load state={list} loadingLabel="Loading the GPUs">
          {(rows) => (
            <DataTable
              label="GPUs that you pay by the hour"
              layout="fit"
              rows={rows}
              rowId={(row) => row.id}
              columns={[
                { id: 'name', header: 'GPUs of', grow: 2, cell: nameOf },
                { id: 'gpu', header: 'GPU', grow: 2, cell: (row) => gpuWords(row) },
                {
                  id: 'assumes',
                  header: 'Assumes',
                  grow: 4,
                  cell: (row) => <Assumes gpus={row} />,
                },
                {
                  id: 'price',
                  header: 'For 1M tokens',
                  cell: (row) => money(row.price?.per_million),
                },
                {
                  id: 'change',
                  header: 'Change',
                  minWidth: 12,
                  cell: (row) => (
                    <span className="nx-card-actions">
                      <Button size="small" onClick={() => setEditing(row)}>
                        {row.price ? 'Change' : 'Enter the hours'}
                      </Button>
                      {row.price && (
                        <Button size="small" onClick={() => setRemoving(row)}>
                          Remove
                        </Button>
                      )}
                    </span>
                  ),
                },
              ]}
            />
          )}
        </Load>
      </div>
      <Dialog
        open={editing !== null}
        title={`Paid hours of “${editing ? nameOf(editing) : ''}”`}
        onClose={() => setEditing(null)}
      >
        {editing && (
          <HoursForm gpus={editing} onCancel={() => setEditing(null)} onSaved={changed} />
        )}
      </Dialog>
      <ConfirmDialog
        open={removing !== null}
        title={`Forget the paid hours of “${removing ? nameOf(removing) : ''}”?`}
        confirmLabel="Forget them"
        danger
        onClose={() => setRemoving(null)}
        onConfirm={async () => {
          if (!removing) return;
          const params = { path: { plan_id: removing.id } };
          await unwrap(engine.DELETE('/api/v1/router/own-gpus/{plan_id}', { params }));
          changed();
        }}
      >
        {removing?.id === 'local'
          ? 'Models on this computer cost nothing extra then, so a rule for the cheapest model takes them first.'
          : 'The price of this model is not known then, so a rule for the cheapest model takes it last.'}
      </ConfirmDialog>
    </Card>
  );
}

function gpuWords({ price }: OwnGpus): string {
  if (!price) return 'Not entered';
  const { gpu, gpu_count: count } = price.plan;
  const hourly = price.hourly ? `, ${money(price.hourly)} an hour` : '';
  return `${formatNumber(count)} × ${gpu}${hourly}`;
}

function Assumes({ gpus }: { gpus: OwnGpus }) {
  const { price } = gpus;
  if (!price) {
    return gpus.id === 'local'
      ? 'Models on this computer cost nothing extra for each request.'
      : 'The price for tokens is not known.';
  }
  if (price.problem) {
    return (
      <>
        <StatusLabel tone="warn">No price</StatusLabel>
        <p className="nx-hint">
          {price.problem} The price book needs it with the way of buying <code>{gpus.path}</code>.{' '}
          <Link to="/pricing">Open the price book</Link>
        </p>
      </>
    );
  }
  const use = howBusy(price);
  return (
    <>
      {assumptionWords(price)}
      {use && (
        <p>
          <StatusLabel tone={use.tone}>{use.words}</StatusLabel>
        </p>
      )}
      {use?.why && <p className="nx-hint">{use.why}</p>}
    </>
  );
}

function HoursForm(props: { gpus: OwnGpus; onSaved: () => void; onCancel: () => void }) {
  const { gpus } = props;
  const prices = useRequest(
    (signal) =>
      unwrap(engine.GET('/api/v1/pricing/prices', { params: { query: { limit: 200 } }, signal })),
    [],
  );
  return (
    <Load state={prices} loadingLabel="Loading the GPUs of the price book">
      {(page) => {
        const known = page.items
          .filter(({ price }) => price.kind === 'gpu' && price.path === gpus.path)
          .map(({ price }) => price.item);
        const now = gpus.price?.plan.gpu;
        const choices = [...new Set(now ? [now, ...known] : known)];
        if (choices.length === 0) {
          return (
            <Notice tone="info" title="The price book has no price for these GPUs yet.">
              Add what one hour costs, with the way of buying <code>{gpus.path}</code>. Then come
              back and enter the hours. <Link to="/pricing">Open the price book</Link>
            </Notice>
          );
        }
        return <Hours choices={choices} {...props} />;
      }}
    </Load>
  );
}

function Hours(props: {
  choices: string[];
  gpus: OwnGpus;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const plan = props.gpus.price?.plan;
  const form = useForm({
    initial: {
      gpu: plan?.gpu ?? props.choices[0] ?? '',
      count: String(plan?.gpu_count ?? 1),
      hours: String(plan?.hours_per_day ?? 24),
      tokens: plan ? String(plan.tokens_per_day) : '',
    },
    validate: (values) => ({
      gpu: values.gpu ? null : 'Choose a GPU.',
      count: whole(values.count, 1, 1_000) ? null : 'Enter a number from 1 to 1,000.',
      hours: whole(values.hours, 1, 24) ? null : 'Enter a number from 1 to 24.',
      tokens: whole(values.tokens, 1, 1e15) ? null : 'Enter how many tokens you expect, 1 or more.',
    }),
    onSubmit: async (values) => {
      const params = { path: { plan_id: props.gpus.id } };
      const body = {
        gpu: values.gpu,
        gpu_count: Number(parseNumber(values.count)),
        hours_per_day: Number(parseNumber(values.hours)),
        tokens_per_day: Number(parseNumber(values.tokens)),
      };
      await unwrap(engine.PUT('/api/v1/router/own-gpus/{plan_id}', { params, body }));
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save" onCancel={props.onCancel}>
      <SelectField
        label="GPU"
        hint={
          <>
            GPUs with a price for the way of buying <code>{props.gpus.path}</code>.
          </>
        }
        options={props.choices.map((gpu) => ({ value: gpu, label: gpu }))}
        {...form.field('gpu')}
      />
      <NumberField
        label="Number of GPUs"
        hint={props.gpus.id === 'local' ? undefined : 'Those that only this model uses.'}
        {...form.field('count')}
      />
      <NumberField
        label="Paid hours a day"
        hint="Idle hours count too. A GPU that you own is there for 24 hours."
        {...form.field('hours')}
      />
      <NumberField
        label="Tokens that you expect a day"
        hint="In and out together. They count until the first full day is measured."
        {...form.field('tokens')}
      />
      <p className="nx-hint">
        These numbers are only for comparing. They add nothing to the ledger of costs.
      </p>
    </Form>
  );
}

function whole(text: string, least: number, most: number): boolean {
  const value = parseNumber(text);
  return value !== null && Number.isInteger(value) && value >= least && value <= most;
}
