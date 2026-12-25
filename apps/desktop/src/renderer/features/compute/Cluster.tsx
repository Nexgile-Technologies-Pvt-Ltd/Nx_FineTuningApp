/** The GPUs that business units share on the team server: whose they are, and who waits (TRN-10). */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  parseNumber,
  plural,
  SelectField,
  StatusLabel,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import { engine } from '../../app/engine';
import { useLiveReload } from '../../app/live';
import { useRights } from '../../app/rights';
import { ClusterSoftware } from './ClusterSoftware';
import {
  type ClusterOverview,
  type ClusterRun,
  type ClusterUnitShare,
  expectedIn,
  PRIORITIES,
  type RunPriority,
} from './words';

/** The expected times move, also when nothing happens to a run. */
const LOOK_AGAIN_MS = 15_000;

export function Cluster() {
  const cluster = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/compute/cluster', { signal })),
    [],
  );
  const { reload } = cluster;
  useLiveReload(['compute.run_changed'], reload);
  useEffect(() => {
    const timer = setInterval(reload, LOOK_AGAIN_MS);
    return () => clearInterval(timer);
  }, [reload]);
  return (
    <Load
      state={cluster}
      loadingLabel="Loading the cluster"
      isEmpty={(it) => !it.is_set_up}
      whenEmpty={
        <EmptyState title="No shared GPUs here">
          A team server can train on the GPUs of a Kubernetes cluster, which business units share.
          Whoever installs the server sets this up.
        </EmptyState>
      }
    >
      {({ overview, problem, next_step }) =>
        overview ? (
          <Shared overview={overview} onChanged={reload} />
        ) : (
          <Notice
            tone="bad"
            title={problem ?? 'The cluster cannot be shown.'}
            action={
              <Button size="small" onClick={reload}>
                Try again
              </Button>
            }
          >
            {next_step}
          </Notice>
        )
      }
    </Load>
  );
}

function Shared(props: { overview: ClusterOverview; onChanged: () => void }) {
  const { overview, onChanged } = props;
  const can = useRights();
  const [share, setShare] = useState<ClusterUnitShare | 'new' | null>(null);
  const [run, setRun] = useState<ClusterRun | null>(null);
  const mayGive = can('manage', null);
  const waiting = overview.runs.filter((one) => one.place !== null).length;
  return (
    <div className="nx-stack">
      <p>
        Each business unit has a share of the GPUs. It may use more while the others leave some
        free, and gives them back when they need them. An urgent run interrupts another run of its
        own unit. An interrupted run goes on from its last checkpoint.
      </p>
      {overview.note && (
        <Notice tone="warn" title="Different GPUs">
          {overview.note}
        </Notice>
      )}
      <Card title="GPUs">
        <KeyValueList
          items={[
            {
              label: 'In the cluster',
              value: `${formatNumber(overview.gpus)}${overview.gpu_name ? ` × ${overview.gpu_name}` : ''}`,
            },
            { label: 'In use', value: formatNumber(overview.in_use) },
            {
              label: 'Without an owner',
              value: overview.shared ? `${formatNumber(overview.shared)}, for everybody` : 'None',
            },
            { label: 'Waiting', value: plural(waiting, 'run', 'runs') },
          ]}
        />
      </Card>
      {overview.software && (
        <ClusterSoftware software={overview.software} mayLoad={mayGive} onChanged={onChanged} />
      )}
      <Card
        title="Shares"
        actions={
          mayGive && (
            <Button icon="add" onClick={() => setShare('new')}>
              Give a unit a share
            </Button>
          )
        }
      >
        <DataTable
          label="Shares of the business units"
          layout="fit"
          columns={shareColumns(mayGive ? setShare : null)}
          rows={overview.shares}
          rowId={(it) => it.unit}
          whenEmpty={
            <EmptyState title="No unit has a share yet">
              Until then, every run waits in the same way, and all units use the GPUs together.
            </EmptyState>
          }
        />
      </Card>
      <Card title="Runs">
        <DataTable
          label="Runs at work and in the queue"
          layout="fit"
          columns={runColumns(setRun)}
          rows={overview.runs}
          rowId={(it) => it.run_id ?? `${it.unit} ${it.created_at} ${it.place}`}
          whenEmpty={
            <EmptyState title="No run is here now">
              Start a training run and choose the cluster as its target.
            </EmptyState>
          }
        />
      </Card>
      {share && (
        <ShareForm
          share={share === 'new' ? null : share}
          onClose={() => setShare(null)}
          onSaved={() => {
            setShare(null);
            onChanged();
          }}
        />
      )}
      {run?.run_id && (
        <PriorityForm
          runId={run.run_id}
          name={run.name ?? ''}
          priority={run.priority}
          onClose={() => setRun(null)}
          onSaved={() => {
            setRun(null);
            onChanged();
          }}
        />
      )}
    </div>
  );
}

function shareColumns(
  onChange: ((share: ClusterUnitShare) => void) | null,
): Column<ClusterUnitShare>[] {
  const columns: Column<ClusterUnitShare>[] = [
    { id: 'unit', header: 'Business unit', minWidth: 12, grow: 2, cell: (it) => it.unit },
    {
      id: 'share',
      header: 'Share',
      minWidth: 12,
      cell: (it) => (
        <>
          {formatNumber(it.gpus)}
          {it.now !== it.gpus && (
            <>
              <br />
              <small>
                {it.now > it.gpus
                  ? `${formatNumber(it.now)} until its runs have ended`
                  : `${formatNumber(it.now)} until others have ended runs`}
              </small>
            </>
          )}
        </>
      ),
    },
    { id: 'used', header: 'In use', align: 'end', cell: (it) => formatNumber(it.in_use) },
    { id: 'waiting', header: 'Waiting runs', align: 'end', cell: (it) => formatNumber(it.waiting) },
  ];
  if (!onChange) return columns;
  const change: Column<ClusterUnitShare> = {
    id: 'change',
    header: 'Change',
    grow: 0,
    minWidth: 8,
    cell: (it) => (
      <Button
        size="small"
        aria-label={`Change the share of ${it.unit}`}
        onClick={() => onChange(it)}
      >
        Change
      </Button>
    ),
  };
  return [...columns, change];
}

function runColumns(onPriority: (run: ClusterRun) => void): Column<ClusterRun>[] {
  return [
    {
      id: 'run',
      header: 'Run',
      minWidth: 14,
      grow: 2,
      cell: (it) => (
        <>
          {it.name ?? 'A run of another project'}
          <br />
          <small>
            {it.unit}, from {formatDateTime(it.created_at)}
          </small>
        </>
      ),
    },
    {
      id: 'state',
      header: 'State',
      minWidth: 18,
      grow: 3,
      cell: (it) => (
        <>
          <StatusLabel tone={it.is_at_work ? 'info' : 'quiet'} icon={stateIcon(it)}>
            {it.is_at_work ? 'Works' : it.place ? `Waits, number ${it.place}` : 'Gets its GPU'}
          </StatusLabel>
          {it.reason && <div>{it.reason}</div>}
          {it.next_step && <div>{it.next_step}</div>}
          {it.is_at_work && it.interruptions > 0 && (
            <div>
              <small>
                Interrupted {plural(it.interruptions, 'time', 'times')} so far.
                {it.is_protected && ' No run of its unit interrupts it again.'}
              </small>
            </div>
          )}
        </>
      ),
    },
    {
      id: 'when',
      header: 'Expected',
      minWidth: 11,
      cell: (it) =>
        it.place ? expectedIn('Starts', it.expected_start) : expectedIn('Ends', it.expected_end),
    },
    {
      id: 'priority',
      header: 'Priority',
      minWidth: 9,
      cell: (it) =>
        it.may_change ? (
          <Button
            size="small"
            aria-label={`Priority of ${it.name}: ${PRIORITIES[it.priority].name}. Change`}
            onClick={() => onPriority(it)}
          >
            {PRIORITIES[it.priority].name}
          </Button>
        ) : (
          PRIORITIES[it.priority].name
        ),
    },
  ];
}

const stateIcon = (run: ClusterRun) => (run.is_at_work ? 'stateRunning' : 'stateWaiting');

interface ShareFormProps {
  /** Null for a unit that has none yet. */
  share: ClusterUnitShare | null;
  onClose: () => void;
  onSaved: () => void;
}

function ShareForm({ share, onClose, onSaved }: ShareFormProps) {
  const form = useForm({
    initial: { unit: share?.unit ?? '', gpus: share ? String(share.gpus) : '' },
    validate: (it) => ({
      unit: it.unit.trim() ? null : 'Enter the name of the business unit.',
      gpus: isCount(it.gpus) ? null : 'Enter a whole number, or 0 to take the share away.',
    }),
    onSubmit: async (it) => {
      const unit = it.unit.trim();
      await unwrap(
        engine.PUT('/api/v1/compute/cluster/shares', {
          body: { unit, gpus: parseNumber(it.gpus) ?? 0 },
        }),
      );
      announce(`The share of ${unit} was saved.`);
      onSaved();
    },
  });
  return (
    <Dialog open title={share ? `Share of ${share.unit}` : 'Give a unit a share'} onClose={onClose}>
      <Form form={form} submitLabel="Save the share" onCancel={onClose}>
        {!share && (
          <TextField
            label="Business unit"
            hint="As it is written in the settings of its projects."
            {...form.field('unit')}
          />
        )}
        <NumberField
          label="GPUs"
          hint="Runs that work now go on to their end, also when the share becomes smaller."
          {...form.field('gpus')}
        />
      </Form>
    </Dialog>
  );
}

function isCount(text: string): boolean {
  const number = parseNumber(text);
  return number !== null && Number.isInteger(number) && number >= 0;
}

interface PriorityFormProps {
  runId: string;
  name: string;
  priority: RunPriority;
  onClose: () => void;
  onSaved: () => void;
}

function PriorityForm({ runId, name, priority, onClose, onSaved }: PriorityFormProps) {
  const form = useForm({
    initial: { priority },
    onSubmit: async (it) => {
      await unwrap(
        engine.PUT('/api/v1/compute/cluster/runs/{run_id}/priority', {
          params: { path: { run_id: runId } },
          body: { priority: it.priority },
        }),
      );
      announce(`The priority of ${name} is now ${PRIORITIES[it.priority].name}.`);
      onSaved();
    },
  });
  return (
    <Dialog open title={`Priority of ${name}`} onClose={onClose}>
      <Form form={form} submitLabel="Save the priority" onCancel={onClose}>
        <SelectField
          label="Priority"
          hint={PRIORITIES[form.values.priority].note}
          options={(['low', 'normal', 'urgent'] as const).map((value) => ({
            value,
            label: PRIORITIES[value].name,
          }))}
          {...form.field('priority')}
        />
      </Form>
    </Dialog>
  );
}
