/** Do people ask something else than before, and are the answers still as good? (MON-3) */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatMoney,
  formatShare,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  type Problem,
  plural,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { Chart } from '@nexgile/ui/charts';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useLiveReload } from '../../app/live';
import { useFirstOpenPath } from '../../app/open-paths';
import { AlertCards } from './AlertCards';
import { qualityChart } from './qualityChart';
import { ExpectDialog, NewStartDialog, SampleDialog } from './TrafficDialogs';
import {
  daysIn,
  daysWords,
  INPUT_KINDS,
  type Move,
  ONE_OF,
  type Point,
  PointLabel,
  type Start,
  type Traffic,
} from './traffic';
import { type Alert, isAboutTraffic, points as pointsWords, TOPICS } from './words';

const SHOWN = 90;

export function TrafficScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const path = { line_id: id };
  const state = useRequest(
    async (signal) => {
      const points = (kind: Point['kind']) =>
        unwrap(
          engine.GET('/api/v1/monitoring/lines/{line_id}/traffic/points', {
            params: { path, query: { kind, limit: SHOWN } },
            signal,
          }),
        );
      const [traffic, inputs, quality, alerts] = await Promise.all([
        unwrap(
          engine.GET('/api/v1/monitoring/lines/{line_id}/traffic', { params: { path }, signal }),
        ),
        points('inputs'),
        points('quality'),
        unwrap(
          engine.GET('/api/v1/monitoring/alerts', { params: { query: { line_id: id } }, signal }),
        ),
      ]);
      return { traffic, inputs, quality, alerts: alerts.filter(isAboutTraffic) };
    },
    [id],
  );
  useLiveReload(TOPICS, state.reload);
  return (
    <Load state={state} loadingLabel="Loading the live traffic">
      {(loaded) => <TrafficPage {...loaded} reload={state.reload} />}
    </Load>
  );
}

interface PageProps {
  traffic: Traffic;
  inputs: readonly Point[];
  quality: readonly Point[];
  alerts: readonly Alert[];
  reload: () => void;
}

type Open = 'sample' | 'expect' | 'start';

function TrafficPage({ traffic, inputs, quality, alerts, reload }: PageProps) {
  const [open, setOpen] = useState<Open>();
  const firstOpen = useFirstOpenPath();
  const dialog = {
    traffic,
    onClose: () => setOpen(undefined),
    onSaved: () => {
      setOpen(undefined);
      reload();
    },
  };
  return (
    <div className="nx-stack">
      <PageHeader
        title={`Live traffic of ${traffic.line_name}`}
        trail={
          <Link to={`/monitoring/lines/${traffic.line_id}`}>Checks of {traffic.line_name}</Link>
        }
        actions={
          <>
            {firstOpen('/projects/lines/:id') && (
              <Link
                to={`/projects/lines/${traffic.line_id}?project=${traffic.project_id}&view=time`}
              >
                Everything on one time axis
              </Link>
            )}
            <Button onClick={() => setOpen('expect')}>A change is expected</Button>
            <Button onClick={() => setOpen('start')}>Start anew</Button>
          </>
        }
      >
        Tests show how the model answers old questions. This page shows what people ask today, and
        whether the answers are still as good. Each whole day is compared with the start.
      </PageHeader>
      <AlertCards alerts={alerts} onClosed={reload} />
      <InputsCard traffic={traffic} points={inputs} reload={reload} />
      <QualityCard traffic={traffic} points={quality} onSetUp={() => setOpen('sample')} />
      {open === 'sample' && <SampleDialog {...dialog} />}
      {open === 'expect' && <ExpectDialog {...dialog} />}
      {open === 'start' && <NewStartDialog {...dialog} />}
    </div>
  );
}

// What people ask

interface InputsProps {
  traffic: Traffic;
  points: readonly Point[];
  reload: () => void;
}

function InputsCard({ traffic, points, reload }: InputsProps) {
  const now = traffic.inputs;
  if (!now) {
    return (
      <Card title="What people ask">
        <EmptyState title="No whole day with requests yet">
          The app reads the log of the router once a day. It needs a live version, and requests that
          come through the address of the app.
        </EmptyState>
      </Card>
    );
  }
  return (
    <Card title="What people ask">
      <p>
        <PointLabel point={now} /> {!now.moves?.length && now.reason}
      </p>
      <Moves point={now} />
      <Expected traffic={traffic} reload={reload} />
      <KeyValueList
        items={[
          { label: 'Now', value: sizeWords(now, 'request', 'requests') },
          { label: 'Start', value: startWords(traffic.inputs_start, 'request', 'requests') },
          {
            label: 'Looked at',
            value: traffic.words_problem
              ? `Tasks, agents and lengths. The words are not compared: ${traffic.words_problem}`
              : `Tasks, agents, lengths, and the words of ${plural(now.questions ?? 0, 'stored question', 'stored questions')}`,
          },
        ]}
      />
      <Days points={points} label="Days, what people ask" unit={['request', 'requests']} />
    </Card>
  );
}

function Moves({ point }: { point: Point }) {
  if (!point.moves?.length) return null;
  return (
    <DataTable
      label="What changed"
      columns={moveColumns}
      rows={point.moves}
      rowId={(row) => `${row.kind} ${row.value}`}
      whenEmpty={null}
    />
  );
}

const moveColumns: ReadonlyArray<Column<Move>> = [
  { id: 'kind', header: 'What', cell: (row) => ONE_OF[row.kind], minWidth: 6 },
  { id: 'label', header: 'Which', cell: (row) => row.label, grow: 2, minWidth: 12 },
  { id: 'now', header: 'Now', cell: (row) => formatShare(row.share), align: 'end', minWidth: 5 },
  {
    id: 'start',
    header: 'At the start',
    cell: (row) => formatShare(row.start_share),
    align: 'end',
    minWidth: 7,
  },
  {
    id: 'change',
    header: 'Change',
    cell: (row) => pointsWords(row.share - row.start_share),
    align: 'end',
    minWidth: 8,
  },
  {
    id: 'expected',
    header: 'Expected',
    cell: (row) =>
      row.is_expected ? (
        <StatusLabel tone="info">Yes</StatusLabel>
      ) : (
        <StatusLabel tone="warn">No</StatusLabel>
      ),
    minWidth: 6,
  },
];

function Expected({ traffic, reload }: { traffic: Traffic; reload: () => void }) {
  const [busy, setBusy] = useState<string>();
  const [problem, setProblem] = useState<Problem>();

  async function end(expectedId: string) {
    setBusy(expectedId);
    setProblem(undefined);
    try {
      await unwrap(
        engine.DELETE('/api/v1/monitoring/lines/{line_id}/traffic/expected/{expected_id}', {
          params: { path: { line_id: traffic.line_id, expected_id: expectedId } },
        }),
      );
      reload();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(undefined);
    }
  }

  return (
    <>
      {problem && <ErrorState problem={problem} compact />}
      {traffic.expected.map((it) => (
        <Notice
          key={it.id}
          tone="info"
          title={`Expected until ${formatDateTime(it.until)}: ${it.reason}`}
          action={
            <Button busy={busy === it.id} onClick={() => end(it.id)}>
              End it now
            </Button>
          }
        >
          {it.kinds.map((kind) => INPUT_KINDS[kind]).join(', ')}. A change in them gives no alert.
          Set by {it.set_by} on {formatDateTime(it.set_at)}.
        </Notice>
      ))}
    </>
  );
}

// How good the answers are

interface QualityProps {
  traffic: Traffic;
  points: readonly Point[];
  onSetUp: () => void;
}

function QualityCard({ traffic, points, onSetUp }: QualityProps) {
  const { sample, quality, quality_start: start } = traffic;
  const failures = useFirstOpenPath()('/traces/themes');
  const actions = (
    <>
      {failures && points.length > 0 && (
        <Link to={`${failures}?project=${traffic.project_id}&show=list`}>See the bad answers</Link>
      )}
      <Button onClick={onSetUp}>Set up the sample</Button>
    </>
  );
  return (
    <Card title="How good the answers are" actions={actions}>
      {!sample.is_on && (
        <p>
          <StatusLabel tone="warn">Off</StatusLabel> No live answer is scored. The checks on the
          schedule still test the model with old questions.
        </p>
      )}
      {sample.is_on && traffic.scoring_problem && (
        <Notice tone="bad" title="No answer can be scored now">
          {traffic.scoring_problem} {traffic.scoring_next_step}
        </Notice>
      )}
      {quality.map((now) => (
        <p key={now.version_id}>
          <strong>{now.version_name}</strong> <PointLabel point={now} /> {now.reason}
        </p>
      ))}
      {quality.map((now) => {
        const own = points.filter((it) => it.version_id === now.version_id);
        return (
          own.some((it) => it.rate != null) && (
            <Chart
              key={now.version_id}
              chart={qualityChart}
              data={{
                lineName: traffic.line_name,
                points: [...own].reverse(),
                start,
                madeUp: traffic.line_name.startsWith('Sample:'),
              }}
            />
          )
        );
      })}
      <KeyValueList
        items={[
          { label: 'Sample', value: sampleWords(traffic) },
          { label: 'Budget', value: budgetWords(traffic) },
          ...(traffic.waiting > 0
            ? [{ label: 'Waiting', value: plural(traffic.waiting, 'answer', 'answers') }]
            : []),
          ...(start
            ? [
                { label: 'Start', value: startWords(start, 'answer', 'answers') },
                { label: 'Reference', value: start.reference_name ?? 'Not known yet' },
                { label: 'Judge', value: start.judge_name ?? 'Not known yet' },
              ]
            : []),
        ]}
      />
      {points.length > 0 && (
        <Days points={points} label="Days, how good" unit={['answer', 'answers']} />
      )}
    </Card>
  );
}

function sampleWords({ sample }: Traffic): string {
  const shares = Object.entries(sample.task_rates ?? {}).map(
    ([task, share]) => `${formatShare(share)} of “${task}”`,
  );
  return `${[`${formatShare(sample.rate)} of the requests that may be stored`, ...shares].join(', ')}. At most ${sample.most_a_day} each day.`;
}

function budgetWords({ budget, spent }: Traffic): string {
  if (!budget) return 'None is set, so nothing can be scored';
  const money = (it: { amount_micros: string; currency: string }) =>
    formatMoney(Number(it.amount_micros), it.currency);
  return `${spent ? money(spent) : 'Nothing'} of ${money(budget)} used in this month`;
}

// Both

const sizeWords = (point: Point, one: string, many: string) =>
  `${plural(point.size, one, many)}, ${daysWords(point.since, point.until)}`;

function startWords(start: Start | null, one: string, many: string): string {
  if (!start) return 'Not measured yet';
  if (!start.until)
    return `Is measured since ${daysWords(start.since, nextDay(start.since))}. ${start.reason}`;
  const rate = start.rate == null ? '' : `${formatShare(start.rate)} of `;
  return `${rate}${plural(start.size, one, many)}, ${daysWords(start.since, start.until)}. ${start.reason}`;
}

const nextDay = (iso: string) => new Date(Date.parse(iso) + 24 * 60 * 60 * 1000).toISOString();

function Days(props: { points: readonly Point[]; label: string; unit: readonly [string, string] }) {
  const { points, label, unit } = props;
  const [opened, setOpened] = useState<Point>();
  const columns: ReadonlyArray<Column<Point>> = [
    {
      id: 'days',
      header: 'Days',
      cell: (row) => `${daysWords(row.since, row.until)} (${daysIn(row)})`,
      minWidth: 16,
    },
    ...(points[0]?.kind === 'quality'
      ? [{ id: 'version', header: 'Version', cell: (row: Point) => row.version_name, minWidth: 5 }]
      : []),
    {
      id: 'size',
      header: 'Sample size',
      cell: (row) => plural(row.size, ...unit),
      align: 'end',
      minWidth: 9,
    },
    { id: 'state', header: 'Outcome', cell: (row) => <PointLabel point={row} />, minWidth: 14 },
    { id: 'reason', header: 'What it says', cell: (row) => row.reason, grow: 2, minWidth: 18 },
  ];
  return (
    <>
      <DataTable
        label={label}
        columns={columns}
        rows={points}
        rowId={(row) => `${row.version_id ?? ''} ${row.until}`}
        onOpenRow={setOpened}
        whenEmpty={<EmptyState title="No day yet" />}
      />
      {points.length === SHOWN && <p>These are the newest {SHOWN} days.</p>}
      {opened && (
        <Dialog
          open
          title={daysWords(opened.since, opened.until)}
          onClose={() => setOpened(undefined)}
        >
          <div className="nx-stack">
            <p>
              <PointLabel point={opened} /> {opened.reason}
            </p>
            <KeyValueList items={[{ label: 'Sample size', value: plural(opened.size, ...unit) }]} />
            <Moves point={opened} />
          </div>
        </Dialog>
      )}
    </>
  );
}
