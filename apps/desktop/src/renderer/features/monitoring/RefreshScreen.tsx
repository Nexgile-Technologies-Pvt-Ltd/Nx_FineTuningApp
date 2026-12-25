/** Rebuild a model when its documents change: what changed, how far it is, and the rules. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatNumber,
  Icon,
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
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useLiveReload } from '../../app/live';
import {
  GoesLiveAloneDialog,
  RefreshRulesDialog,
  StartRefreshDialog,
  StopRefreshDialog,
} from './RefreshDialogs';
import {
  EFFECT,
  placeWords,
  type Refresh,
  type RefreshPlan,
  type RefreshWatch,
  STATE,
  STEPS,
  stepWords,
  TRIGGER,
} from './refresh';
import { TOPICS } from './words';

export function RefreshScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const path = { line_id: id };
  const state = useRequest(
    async (signal) => {
      const [line, watch, refreshes] = await Promise.all([
        unwrap(engine.GET('/api/v1/monitoring/lines/{line_id}', { params: { path }, signal })),
        unwrap(
          engine.GET('/api/v1/monitoring/lines/{line_id}/refresh', { params: { path }, signal }),
        ),
        unwrap(
          engine.GET('/api/v1/monitoring/lines/{line_id}/refreshes', { params: { path }, signal }),
        ),
      ]);
      return { name: line.line_name, liveVersion: line.live_versions[0] ?? null, watch, refreshes };
    },
    [id],
  );
  useLiveReload(TOPICS, state.reload);
  return (
    <Load state={state} loadingLabel="Loading the refreshes">
      {(loaded) => <RefreshPage {...loaded} reload={state.reload} />}
    </Load>
  );
}

interface PageProps {
  name: string;
  liveVersion: string | null;
  watch: RefreshWatch;
  refreshes: readonly Refresh[];
  reload: () => void;
}

type Open = 'start' | 'stop' | 'rules' | 'alone';

function RefreshPage({ name, liveVersion, watch, refreshes, reload }: PageProps) {
  const [open, setOpen] = useState<Open>();
  const { current, last } = watch;
  const dialog = {
    onClose: () => setOpen(undefined),
    onSaved: () => {
      setOpen(undefined);
      reload();
    },
  };
  let blocked: string | null = null;
  if (current) blocked = 'One runs already. A model line has one at a time.';
  else if (!liveVersion) blocked = 'No version is live, so there is nothing to refresh.';
  const shown = current ?? last;
  return (
    <div className="nx-stack">
      <PageHeader
        title={`Refresh of ${name}`}
        trail={<Link to={`/monitoring/lines/${watch.line_id}`}>Checks of {name}</Link>}
        actions={
          <Button variant="primary" blockedReason={blocked} onClick={() => setOpen('start')}>
            Refresh now
          </Button>
        }
      >
        When documents change, the app makes only the affected rows anew, and trains a new candidate
        from them. The live version stays until the new one is released.
      </PageHeader>
      {shown && <OneRefresh refresh={shown} onStop={() => setOpen('stop')} reload={reload} />}
      {!current && liveVersion && <Changes watch={watch} />}
      <Rules
        watch={watch}
        onChange={() => setOpen('rules')}
        onChangeAlone={() => setOpen('alone')}
      />
      <Earlier refreshes={refreshes} />
      {open === 'start' && liveVersion && (
        <StartRefreshDialog watch={watch} versionName={liveVersion} {...dialog} />
      )}
      {open === 'stop' && current && <StopRefreshDialog refresh={current} {...dialog} />}
      {open === 'rules' && <RefreshRulesDialog watch={watch} {...dialog} />}
      {open === 'alone' && <GoesLiveAloneDialog watch={watch} {...dialog} />}
    </div>
  );
}

// The one that runs, or ran last

function OneRefresh(props: { refresh: Refresh; onStop: () => void; reload: () => void }) {
  const { refresh, onStop, reload } = props;
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem>();
  const state = STATE[refresh.state];
  const isOpen = !refresh.ended_at;

  async function goOn() {
    setBusy(true);
    setProblem(undefined);
    try {
      await unwrap(
        engine.POST('/api/v1/monitoring/refreshes/{refresh_id}/go-on', {
          params: { path: { refresh_id: refresh.id } },
        }),
      );
      reload();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card
      title={isOpen ? `Refresh of ${refresh.from_version_name}` : 'The last refresh'}
      actions={isOpen && <Button onClick={onStop}>Stop it</Button>}
    >
      <p>
        <StatusLabel tone={state.tone}>{state.words}</StatusLabel>{' '}
        {isOpen ? `Step: ${stepWords(refresh.step)}` : formatDateTime(refresh.ended_at)}
      </p>
      {refresh.reason && <p>{refresh.reason}</p>}
      {(refresh.next_step || refresh.screen_path || refresh.can_go_on) && (
        <div className="monitoring-next">
          {refresh.next_step && <p>{refresh.next_step}</p>}
          <div className="monitoring-alert-actions">
            {refresh.screen_path && (
              <Link to={refresh.screen_path}>{placeWords(refresh.screen_path)}</Link>
            )}
            {refresh.can_go_on && (
              <Button busy={busy} onClick={goOn}>
                Go on
              </Button>
            )}
          </div>
        </div>
      )}
      {problem && <ErrorState problem={problem} compact />}
      {isOpen && refresh.next_at && (
        <p className="monitoring-quiet">
          The app looks again by itself at {formatDateTime(refresh.next_at)}.
        </p>
      )}
      <Steps refresh={refresh} />
      <KeyValueList items={facts(refresh)} />
      <details>
        <summary>Log ({formatNumber(refresh.notes?.length ?? 0)})</summary>
        <ol className="monitoring-steps" aria-label="Log">
          {refresh.notes?.map((note) => (
            <li key={`${note.at} ${note.text}`}>
              <strong>
                {formatDateTime(note.at)}: {stepWords(note.step)}
              </strong>
              <p>{note.text}</p>
            </li>
          ))}
        </ol>
      </details>
    </Card>
  );
}

const ENDED_WELL: ReadonlyArray<Refresh['state']> = ['candidate', 'live'];

function Steps({ refresh }: { refresh: Refresh }) {
  const at = STEPS.findIndex((it) => it.step === refresh.step);
  const steps = STEPS.filter((it) => it.step !== 'approval' || refresh.trigger !== 'person');
  return (
    <ol className="monitoring-way" aria-label="Steps">
      {steps.map((it) => {
        const place = STEPS.indexOf(it);
        const isDone = place < at || (place === at && ENDED_WELL.includes(refresh.state));
        const isHere = place === at && !isDone;
        return (
          <li key={it.step} {...(isHere ? { 'aria-current': 'step' as const } : {})}>
            <Icon name={isDone ? 'stateGood' : isHere ? hereIcon(refresh) : 'stateNone'} />
            <span>
              {it.words}
              <span className="nx-sr">
                {isDone ? ', done' : isHere ? ', here now' : ', not yet'}
              </span>
            </span>
          </li>
        );
      })}
    </ol>
  );
}

function hereIcon(refresh: Refresh) {
  if (refresh.state === 'running') return 'stateRunning';
  if (refresh.state === 'waiting') return 'stateWaiting';
  return refresh.state === 'failed' || refresh.state === 'worse' ? 'stateBad' : 'stateOff';
}

function facts(refresh: Refresh) {
  const link = (path: string, words: string) => <Link to={path}>{words}</Link>;
  const { dataset_version_id: dataset, run_id: run, evaluation_run_id: test } = refresh;
  return [
    {
      label: 'Why',
      value: [TRIGGER[refresh.trigger], refresh.trigger_detail].filter(Boolean).join('. '),
    },
    {
      label: 'Started',
      value: `${formatDateTime(refresh.started_at)}, ${refresh.started_by}`,
    },
    ...(refresh.goes_on == null
      ? []
      : [
          {
            label: 'Training',
            value: refresh.goes_on
              ? `Goes on from ${refresh.from_version_name}`
              : 'Starts again from the base model',
          },
        ]),
    ...(refresh.tries
      ? [{ label: 'Failed tries', value: `${formatNumber(refresh.tries)} of 3` }]
      : []),
    ...(dataset
      ? [{ label: 'Dataset', value: link(`/datasets/versions/${dataset}`, 'Open the rows') }]
      : []),
    ...(run ? [{ label: 'Run', value: link(`/training/runs/${run}`, 'Open the training') }] : []),
    ...(test ? [{ label: 'Test', value: link(`/evaluation/runs/${test}`, 'Open the test') }] : []),
    ...(refresh.version_id
      ? [
          {
            label: 'Candidate',
            value: link(`/registry/versions/${refresh.version_id}`, 'Open the version'),
          },
        ]
      : []),
  ];
}

// What a refresh would do

function Changes({ watch }: { watch: RefreshWatch }) {
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/monitoring/lines/{line_id}/refresh/plan', {
          params: { path: { line_id: watch.line_id } },
          signal,
        }),
      ),
    [watch.line_id, watch.last?.id, watch.changed_since],
  );
  return (
    <Card title="What changed" actions={<Button onClick={state.reload}>Look again</Button>}>
      <Load state={state} loadingLabel="Comparing every row with its document">
        {(plan) => <Plan plan={plan} watch={watch} />}
      </Load>
    </Card>
  );
}

function Plan({ plan, watch }: { plan: RefreshPlan; watch: RefreshWatch }) {
  return (
    <>
      {plan.problem && (
        <Notice tone="info" title={plan.problem}>
          {plan.next_step && <p>{plan.next_step}</p>}
        </Notice>
      )}
      {plan.documents.length > 0 && (
        <DataTable
          label="Changed documents"
          layout="fit"
          columns={documentColumns}
          rows={plan.documents}
          rowId={(row) => row.id}
          whenEmpty={null}
        />
      )}
      {plan.version_id && (
        <KeyValueList
          items={[
            {
              label: 'Documents',
              value: `${formatNumber(plan.documents.length)} of ${formatNumber(plan.documents_total)} behind ${plan.version_name} changed`,
            },
            {
              label: 'Rows',
              value: `${formatNumber(plan.rows_out)} of ${formatNumber(plan.rows_total)} do not hold any more. The others stay as they are`,
            },
            { label: 'New rows', value: formatNumber(plan.rows_new) },
            ...(plan.documents_uncut
              ? [
                  {
                    label: 'Not cut yet',
                    value: `${plural(plan.documents_uncut, 'changed document', 'changed documents')}. Until then all rows from there count as out`,
                  },
                ]
              : []),
            ...(plan.passages_new
              ? [
                  {
                    label: 'Without a row',
                    value: plural(plan.passages_new, 'new passage', 'new passages'),
                  },
                ]
              : []),
            ...(plan.problem
              ? []
              : [
                  {
                    label: 'Trained again',
                    value: `${plural(plan.rows_kept, 'earlier row', 'earlier rows')}, so that the model does not forget`,
                  },
                  { label: 'Start', value: plan.start_reason },
                ]),
          ]}
        />
      )}
      {watch.due_at && (
        <p>
          The next refresh starts by itself at <strong>{formatDateTime(watch.due_at)}</strong>.
        </p>
      )}
    </>
  );
}

type Changed = RefreshPlan['documents'][number];

const documentColumns: ReadonlyArray<Column<Changed>> = [
  { id: 'name', header: 'Document', cell: (row) => row.name, grow: 2, minWidth: 12 },
  {
    id: 'effect',
    header: 'What',
    cell: (row) => (
      <StatusLabel tone={EFFECT[row.effect].tone}>{EFFECT[row.effect].words}</StatusLabel>
    ),
    minWidth: 9,
  },
  { id: 'detail', header: 'Why', cell: (row) => row.detail, grow: 2, minWidth: 12 },
  {
    id: 'rows',
    header: 'Rows from it',
    cell: (row) => formatNumber(row.rows),
    align: 'end',
    minWidth: 6,
  },
];

// The rules

function Rules(props: { watch: RefreshWatch; onChange: () => void; onChangeAlone: () => void }) {
  const { watch, onChange, onChangeAlone } = props;
  const { rules } = watch;
  return (
    <Card title="Rules" actions={<Button onClick={onChange}>Change the rules</Button>}>
      {rules.goes_live_alone && (
        <Notice
          tone="warn"
          title="Candidates go live without a question"
          action={<Button onClick={onChangeAlone}>Ask again</Button>}
        >
          <p>
            {rules.alone_allowed_by} allowed it: {rules.alone_reason}
          </p>
        </Notice>
      )}
      <KeyValueList
        items={[
          {
            label: 'Starts by itself',
            value: rules.is_automatic
              ? `Yes, ${plural(rules.wait_hours ?? 0, 'hour', 'hours')} after the first change, and at most every ${plural(rules.days_between ?? 0, 'day', 'days')}`
              : 'No. Somebody starts it by hand',
          },
          {
            label: 'Earlier rows',
            value: `${formatNumber(rules.keep_percent ?? 0)}% are trained again`,
          },
          ...(rules.goes_live_alone
            ? []
            : [
                {
                  label: 'Release',
                  value: (
                    <span className="monitoring-alert-actions">
                      A person decides about each candidate
                      <Button size="small" variant="quiet" onClick={onChangeAlone}>
                        Change this
                      </Button>
                    </span>
                  ),
                },
              ]),
          {
            label: 'Looked at',
            value: watch.looked_at ? formatDateTime(watch.looked_at) : 'Not yet',
          },
        ]}
      />
    </Card>
  );
}

// Earlier ones

const earlierColumns: ReadonlyArray<Column<Refresh>> = [
  { id: 'when', header: 'Started', cell: (row) => formatDateTime(row.started_at), minWidth: 11 },
  { id: 'from', header: 'Version', cell: (row) => row.from_version_name, minWidth: 5 },
  { id: 'trigger', header: 'Why', cell: (row) => TRIGGER[row.trigger], minWidth: 10 },
  {
    id: 'state',
    header: 'Outcome',
    cell: (row) => <StatusLabel tone={STATE[row.state].tone}>{STATE[row.state].words}</StatusLabel>,
    minWidth: 12,
  },
  { id: 'reason', header: 'What happened', cell: (row) => row.reason ?? '', grow: 2, minWidth: 14 },
];

function Earlier({ refreshes }: { refreshes: readonly Refresh[] }) {
  return (
    <Card title="All refreshes">
      <DataTable
        label="Refreshes"
        layout="fit"
        columns={earlierColumns}
        rows={refreshes}
        rowId={(row) => row.id}
        whenEmpty={
          <EmptyState title="No refresh yet">
            Start one when documents have changed, or let the app do it by the rules above.
          </EmptyState>
        }
      />
    </Card>
  );
}
