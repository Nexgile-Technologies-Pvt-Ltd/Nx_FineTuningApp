/** One probe: how far it is, the share of each group, and the rows behind them. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  ErrorState,
  formatDateTime,
  formatNumber,
  Notice,
  plural,
  StatusLabel,
} from '@nexgile/ui';
import { engine } from '../../../app/engine';
import type { Part } from '../verdict/words';
import { useWork } from '../watch/useWork';
import type { Line } from '../WithLine';
import { ProbeRows } from './ProbeRows';
import { GROUPS, percent, type Probe } from './words';

type Share = Schemas['FitFactShare'];

const COLUMNS: ReadonlyArray<Column<Share>> = [
  { id: 'group', header: 'Group', cell: (it) => <strong>{GROUPS[it.group].label}</strong> },
  { id: 'means', header: 'What it means', grow: 3, cell: (it) => GROUPS[it.group].means },
  { id: 'rows', header: 'Rows', align: 'end', cell: (it) => formatNumber(it.rows) },
  {
    id: 'share',
    header: 'Share',
    align: 'end',
    cell: (it) => (it.percent === null ? 'does not count' : percent(it.percent)),
  },
  {
    id: 'range',
    header: 'In the whole dataset',
    align: 'end',
    cell: (it) =>
      it.percent === null
        ? 'does not count'
        : it.low === it.high
          ? percent(it.percent)
          : `${percent(it.low)} to ${percent(it.high)}`,
  },
];

export function ProbeView(props: {
  line: Line;
  projectId: string;
  probe: Probe;
  /** Then the result is shown without a warning. */
  setAside: boolean;
  onOpenPart: (part: Part) => void;
  onChanged: () => void;
}) {
  const { line, projectId, probe, setAside, onOpenPart, onChanged } = props;
  const { result } = probe;
  const mostlyNew = result.finding === 'mostly_new';
  return (
    <Card title={`What ${probe.model_name} knows`} actions={<StateLabel probe={probe} />}>
      <Progress line={line} probe={probe} onChanged={onChanged} />
      {probe.asked > 0 && (
        <>
          <Notice
            tone={mostlyNew && !setAside ? 'warn' : 'info'}
            title={result.headline}
            action={
              mostlyNew && !setAside ? (
                <Button onClick={() => onOpenPart('options')}>Test retrieval</Button>
              ) : undefined
            }
          >
            <p>{result.detail}</p>
            {!setAside && <p>{result.next_step}</p>}
          </Notice>
          <DataTable
            label="Shares"
            layout="fit"
            columns={COLUMNS}
            rows={result.shares.filter((it) => it.percent !== null || it.rows > 0)}
            rowId={(it) => it.group}
          />
          <p className="nx-hint">{sample(probe)}</p>
          <ProbeRows line={line} projectId={projectId} probe={probe} />
        </>
      )}
    </Card>
  );
}

/** How the rows were chosen, and how certain the shares are. */
function sample(probe: Probe): string {
  const { result } = probe;
  const rows = result.asked_all
    ? `All ${plural(probe.can_ask, 'row', 'rows')} of ${probe.dataset_name} were asked, so there is no sampling error.`
    : `${formatNumber(probe.asked)} of ${plural(probe.can_ask, 'row', 'rows')} of ${probe.dataset_name} were drawn at random. With 95% certainty the share in the whole dataset lies in the range of the last column.`;
  const left = probe.left_out.map((it) => `${plural(it.rows, 'row', 'rows')}: ${it.reason}`);
  return [
    rows,
    `The answers were graded with ${probe.test_set_name}, version ${probe.test_set_version}.`,
    ...(left.length > 0 ? [`Not asked: ${left.join(' ')}`] : []),
    `Started ${formatDateTime(probe.started_at)} by ${probe.started_by}.`,
  ].join(' ');
}

function StateLabel({ probe }: { probe: Probe }) {
  switch (probe.state) {
    case 'running':
      return <StatusLabel tone="info">Running</StatusLabel>;
    case 'finished':
      return <StatusLabel tone="good">Finished</StatusLabel>;
    case 'stopped':
      return <StatusLabel tone="quiet">Stopped</StatusLabel>;
    case 'failed':
      return <StatusLabel tone="bad">Not finished</StatusLabel>;
  }
}

function Progress(props: { line: Line; probe: Probe; onChanged: () => void }) {
  const { line, probe, onChanged } = props;
  const act = async (
    path: '/api/v1/fit/probes/{probe_id}/stop' | '/api/v1/fit/probes/{probe_id}/continue',
  ) => {
    await unwrap(engine.POST(path, { params: { path: { probe_id: probe.id } } }));
    onChanged();
  };
  const stop = useWork(() => act('/api/v1/fit/probes/{probe_id}/stop'));
  const goOn = useWork(() => act('/api/v1/fit/probes/{probe_id}/continue'));
  if (probe.state === 'finished') return null;
  const done = `${formatNumber(probe.asked)} of ${plural(probe.drawn, 'row', 'rows')} asked`;
  const problem = stop.problem ?? goOn.problem;
  return (
    <div className="nx-stack">
      <div className="nx-row">
        <label className="nx-row">
          <span role="status">{done}</span>
          <progress max={probe.drawn} value={probe.asked} />
        </label>
        {probe.state === 'running' ? (
          <Button busy={stop.busy} onClick={() => void stop.run()}>
            Stop
          </Button>
        ) : (
          <Button
            busy={goOn.busy}
            onClick={() => void goOn.run()}
            blockedReason={
              line.is_archived ? 'This model line is archived. Restore it first.' : null
            }
          >
            Ask the other rows
          </Button>
        )}
      </div>
      {probe.problem && (
        <Notice tone="bad" title={probe.problem}>
          {probe.next_step}
        </Notice>
      )}
      {problem && <ErrorState problem={problem} />}
    </div>
  );
}
