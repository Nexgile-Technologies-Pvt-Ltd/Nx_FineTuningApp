/** One search: what it has used of its limits, the best settings so far, and all trials. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  ConfirmDialog,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatDuration,
  formatMoney,
  formatNumber,
  JobStatusLabel,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  plural,
  Progress,
  SampleDataNotice,
  SelectField,
  StatusLabel,
  Toolbar,
  useRequest,
} from '@nexgile/ui';
import { Chart } from '@nexgile/ui/charts';
import { useMemo, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { big, ENDED, placeOf, type SearchDetail, type Trial, useAction, useRefresh } from './data';
import { trialsChart } from './search-chart';
import './training.css';
import { fieldName, settingValue } from './words';

export function SearchPage({ params }: ScreenProps) {
  const id = params.id ?? '';
  const search = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/training/searches/{search_id}', {
          params: { path: { search_id: id } },
          signal,
        }),
      ),
    [id],
  );
  // After a pause or a cancel, the last trial still needs a moment to save its work.
  const active =
    search.status === 'ready' &&
    (search.data.state === 'running' ||
      search.data.table.some((it) => it.state === 'running' || it.state === 'queued'));
  useRefresh(active, () => search.status === 'ready' && search.reload());
  return (
    <Load state={search} loadingLabel="Loading the search">
      {(data) => (
        <Details search={data} onChanged={() => search.status === 'ready' && search.reload()} />
      )}
    </Load>
  );
}

const loss = (value: number | null) => formatNumber(value, { maximumFractionDigits: 4 });

/** One word is not enough for a trial that the search ended. */
function StateOf({ trial, isBest }: { trial: Trial; isBest: boolean }) {
  return (
    <>
      <span className="tr-states">
        {trial.weak ? (
          <StatusLabel tone="quiet" icon="stateOff">
            Ended early, behind the others
          </StatusLabel>
        ) : (
          <JobStatusLabel state={trial.state} />
        )}
        {isBest && <StatusLabel tone="good">Best</StatusLabel>}
      </span>
      {trial.state === 'failed' && trial.reason && <div className="nx-hint">{trial.reason}</div>}
    </>
  );
}

function columnsOf(search: SearchDetail): ReadonlyArray<Column<Trial>> {
  const hasSeeds = search.table.some((it) => it.seed !== search.table[0]?.seed);
  return [
    {
      id: 'number',
      header: 'Trial',
      cell: (it) => formatNumber(it.number),
      sortValue: (it) => it.number,
      align: 'end',
      minWidth: 4,
    },
    ...search.ranges.map(
      ({ field }): Column<Trial> => ({
        id: field,
        header: fieldName(field),
        cell: (it) => settingValue(field, it.values[field]),
        sortValue: (it) => Number(it.values[field]),
        align: 'end',
        minWidth: 6,
      }),
    ),
    ...(hasSeeds
      ? [
          {
            id: 'seed',
            header: 'Seed',
            cell: (it: Trial) => String(it.seed),
            sortValue: (it: Trial) => it.seed,
            align: 'end' as const,
            minWidth: 4,
          },
        ]
      : []),
    {
      id: 'loss',
      header: 'Lowest validation loss',
      cell: (it) => loss(it.loss),
      sortValue: (it) => it.loss,
      align: 'end',
      minWidth: 7,
    },
    {
      id: 'steps',
      header: 'Steps',
      cell: (it) =>
        it.total_steps === null
          ? 'no data'
          : `${formatNumber(it.steps)} of ${formatNumber(it.total_steps)}`,
      align: 'end',
      minWidth: 6,
    },
    {
      id: 'time',
      header: 'Working time',
      cell: (it) => formatDuration(it.used_seconds),
      sortValue: (it) => it.used_seconds,
      align: 'end',
      minWidth: 6,
    },
    {
      id: 'state',
      header: 'State',
      cell: (it) => <StateOf trial={it} isBest={it.run_id === search.best_run_id} />,
      minWidth: 9,
      grow: 2,
    },
  ];
}

function Details({ search, onChanged }: { search: SearchDetail; onChanged: () => void }) {
  const navigate = useNavigate();
  const columns = useMemo(() => columnsOf(search), [search]);
  const best = search.table.find((it) => it.run_id === search.best_run_id);
  return (
    <div className="nx-stack">
      <PageHeader
        title={search.name}
        trail={<Link to={`/training?${placeOf(search.project_id, search.line_id)}`}>Training</Link>}
        actions={<Actions search={search} onChanged={onChanged} />}
      >
        Good settings for {search.model_name}, with {search.dataset_names.join(', then ')}. Started{' '}
        {formatDateTime(search.created_at)}.
      </PageHeader>
      {search.sample && (
        <SampleDataNotice>
          These trials used made-up rows or made-up values. Their numbers say nothing about quality.
        </SampleDataNotice>
      )}
      {search.reason && (
        <Notice
          tone={search.state === 'failed' ? 'bad' : search.state === 'paused' ? 'warn' : 'info'}
          title={search.reason}
        >
          {search.next_step}
        </Notice>
      )}
      <Limits search={search} />
      {best && <Best search={search} best={best} onChanged={onChanged} />}
      {search.table.filter((it) => it.loss !== null).length > 1 && <Picture search={search} />}
      <Card title="Trials">
        <DataTable
          label="Trials"
          columns={columns}
          rows={search.table}
          rowId={(it) => it.run_id}
          onOpenRow={(it) => void navigate(`/training/runs/${it.run_id}`)}
          layout="fit"
          whenEmpty={<EmptyState title="No trial has started yet" />}
        />
      </Card>
    </div>
  );
}

function Limits({ search }: { search: SearchDetail }) {
  const { currency } = search;
  const money = (micros: string | null) => {
    const amount = big(micros);
    return amount === null || currency === null ? 'not known' : formatMoney(amount, currency);
  };
  return (
    <Card title="Limits">
      <Progress
        label="Working time of all trials"
        value={search.used_seconds / search.limit_seconds}
        detail={`${formatDuration(search.used_seconds)} of ${formatDuration(search.limit_seconds)}`}
      />
      <KeyValueList
        items={[
          { label: 'Trials', value: `${search.trials} of at most ${search.most_trials}` },
          {
            label: 'Cost',
            value:
              search.limit_micros === null
                ? money(search.used_micros)
                : `${money(search.used_micros)} of at most ${money(search.limit_micros)}`,
          },
        ]}
      />
    </Card>
  );
}

function Best(props: { search: SearchDetail; best: Trial; onChanged: () => void }) {
  const { search, best, onChanged } = props;
  const { spread } = search;
  const navigate = useNavigate();
  const again = useAction();
  const isOver = ENDED.has(search.state);
  return (
    <Card title={isOver ? 'Best settings' : 'Best settings so far'}>
      <KeyValueList
        items={[
          ...search.ranges.map(({ field }) => ({
            label: fieldName(field),
            value: settingValue(field, best.values[field]),
          })),
          { label: 'Lowest validation loss', value: `${loss(best.loss)}, in trial ${best.number}` },
        ]}
      />
      {spread && (
        <Notice
          tone={spread.could_be_chance ? 'warn' : 'info'}
          title={
            spread.could_be_chance
              ? 'These settings could be better only by chance'
              : 'These settings are clearly ahead'
          }
        >
          {spread.detail} All trials together: from {loss(spread.lowest)} to {loss(spread.highest)},
          with {loss(spread.median)} in the middle.
          {spread.could_be_chance && spread.next_step && ` ${spread.next_step}`}
        </Notice>
      )}
      {again.problem && <ErrorState problem={again.problem} compact />}
      <div className="tr-buttons">
        <Button
          variant="primary"
          icon="arrowRight"
          onClick={() =>
            void navigate(
              `/training/new?${placeOf(search.project_id, search.line_id)}&like_run=${best.run_id}`,
            )
          }
        >
          Launch with these settings
        </Button>
        {search.state === 'succeeded' && (
          <Button
            icon="refresh"
            busy={again.busy}
            blockedReason={
              search.can_try_second_seed
                ? null
                : 'The rest of the budget is not enough for another trial.'
            }
            onClick={() =>
              void again.run(async () => {
                await unwrap(
                  engine.POST('/api/v1/training/searches/{search_id}/second-seed', {
                    params: { path: { search_id: search.id } },
                  }),
                );
                onChanged();
              })
            }
          >
            Try them with another seed
          </Button>
        )}
      </div>
    </Card>
  );
}

/** The loss against one of the settings. */
function Picture({ search }: { search: SearchDetail }) {
  const [chosen, setChosen] = useState(search.ranges[0]?.field ?? '');
  const data = useMemo(() => ({ search, field: chosen }), [search, chosen]);
  return (
    <section className="nx-stack" aria-label="What the settings do">
      {search.ranges.length > 1 && (
        <Toolbar label="Chart">
          <SelectField
            label="Setting in the chart"
            value={chosen}
            onChange={setChosen}
            options={search.ranges.map(({ field }) => ({ value: field, label: fieldName(field) }))}
          />
        </Toolbar>
      )}
      <Chart chart={trialsChart} data={data} />
    </section>
  );
}

function Actions({ search, onChanged }: { search: SearchDetail; onChanged: () => void }) {
  const action = useAction();
  const [asking, setAsking] = useState(false);
  const path = { params: { path: { search_id: search.id } } };
  if (ENDED.has(search.state)) return null;
  return (
    <>
      {action.problem && <ErrorState problem={action.problem} compact />}
      {search.state === 'running' && (
        <Button
          icon="pause"
          busy={action.busy}
          onClick={() =>
            void action.run(async () => {
              await unwrap(engine.POST('/api/v1/training/searches/{search_id}/pause', path));
              onChanged();
            })
          }
        >
          Pause search
        </Button>
      )}
      <Button icon="close" onClick={() => setAsking(true)}>
        End search
      </Button>
      {search.state === 'paused' && (
        <Button
          variant="primary"
          icon="play"
          busy={action.busy}
          onClick={() =>
            void action.run(async () => {
              await unwrap(engine.POST('/api/v1/training/searches/{search_id}/resume', path));
              onChanged();
            })
          }
        >
          Resume search
        </Button>
      )}
      <ConfirmDialog
        open={asking}
        danger
        title="End this search?"
        confirmLabel="End search"
        onClose={() => setAsking(false)}
        onConfirm={async () => {
          await unwrap(engine.POST('/api/v1/training/searches/{search_id}/cancel', path));
          onChanged();
        }}
      >
        <p>
          The search stops for good. {plural(search.trials, 'trial stays', 'trials stay')} in the
          table, and the best ones keep their files. To stop only for a while, pause it.
        </p>
      </ConfirmDialog>
    </>
  );
}
