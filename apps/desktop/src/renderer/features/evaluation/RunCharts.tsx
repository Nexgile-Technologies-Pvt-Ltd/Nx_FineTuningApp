/** The two charts of a run that a release decision needs (VIS-9, VIS-10). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  plural,
  SearchField,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import {
  type CaseChange,
  type CaseChanges,
  Chart,
  caseChangesChart,
  type GateVerdict,
  type JudgedSlice,
  type SliceScores,
  shownChanges,
  shownSlices,
  sliceScoresChart,
} from '@nexgile/ui/charts';
import { type ReactNode, useMemo, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router';
import { engine } from '../../app/engine';
import { ShortResult } from './RunCases';
import type { Run, RunReport } from './run-words';
import './charts.css';

type Entry = Schemas['RunCaseEntry'];

/** More categories than this do not fit on a screen, so the weakest are shown first. */
const MOST = 15;

/** The part of a chart that both charts of a run share. */
function tested({ run, test_set_name }: RunReport) {
  return {
    subject: run.subject.label,
    testSet: `${test_set_name}, version ${run.test_set_version}`,
    at: run.started_at && run.finished_at ? { from: run.started_at, to: run.finished_at } : null,
    // The engine puts this sentence there when an answer did not come from a real model.
    madeUp: (run.warnings ?? []).some((warning) => warning.includes('made-up sample answers')),
  };
}

// --- The score of each category -------------------------------------------------------------------

type Decided = Schemas['GateResult'] | Schemas['Assessment'];

/** The chart is about what decides. A warning decides nothing, and the chart has no word for it. */
const deciding = ({ rules, ...verdict }: Decided): GateVerdict => ({
  ...verdict,
  rules: (rules ?? []).flatMap(({ status, ...rule }) =>
    status === 'warning' ? [] : [{ ...rule, status }],
  ),
});

/**
 * What the module `evaluation` decided, untouched. A run of a version shows the result of the
 * gate, when it is the run that decides. Every other run is measured by the same rules.
 */
function useVerdict(run: Run) {
  const versionId = run.subject.version_id;
  return useRequest(
    async (signal): Promise<{ verdict: GateVerdict; decides: boolean }> => {
      if (versionId) {
        const { gate } = await unwrap(
          engine.GET('/api/v1/evaluation/versions/{version_id}/gate', {
            params: { path: { version_id: versionId } },
            signal,
          }),
        );
        if (gate.run_id === run.id) return { verdict: deciding(gate), decides: true };
      }
      const { assessment } = await unwrap(
        engine.GET('/api/v1/evaluation/runs/{run_id}/assessment', {
          params: { path: { run_id: run.id } },
          signal,
        }),
      );
      return { verdict: deciding(assessment), decides: false };
    },
    [run.id, versionId],
  );
}

export function SliceChart({ report }: { report: RunReport }) {
  const { run } = report;
  const found = useVerdict(run);
  if ((run.slices ?? []).length === 0) return null;
  return (
    <Load state={found} loadingLabel="Applying the rules">
      {({ verdict, decides }) => (
        <Slices report={report} verdict={verdict} decides={decides || !run.subject.version_id} />
      )}
    </Load>
  );
}

function Slices(props: { report: RunReport; verdict: GateVerdict; decides: boolean }) {
  const { report, verdict, decides } = props;
  const { run } = report;
  const { find, most, controls } = useMany(run.slices?.length ?? 0, 'category', 'categories');
  const data = useMemo(
    (): SliceScores => ({
      ...tested(report),
      slices: report.run.slices ?? [],
      verdict,
      find,
      ...(most === null ? {} : { most }),
    }),
    [report, verdict, find, most],
  );
  const chart = useMemo(
    () => sliceScoresChart((opened) => <SliceCases run={run} opened={opened} />),
    [run],
  );
  return (
    <div className="nx-stack">
      {controls}
      {!decides && (
        <p className="nx-hint">
          These are the rules for a release, applied to this run. It is not the run that decides.
        </p>
      )}
      {shownSlices(data).length === 0 ? <NothingFound /> : <Chart chart={chart} data={data} />}
    </div>
  );
}

function SliceCases({ run, opened }: { run: Run; opened: JudgedSlice }) {
  const { slice, rule } = opened;
  return (
    <div className="nx-stack">
      {rule && (
        <KeyValueList
          items={[
            { label: 'What the rule says', value: rule.detail },
            ...(rule.next_step ? [{ label: 'What to do', value: rule.next_step }] : []),
          ]}
        />
      )}
      <Cases
        run={run}
        slice={slice.name}
        view="all"
        order="result"
        expected={slice.score.cases}
        tab="slices"
      />
    </div>
  );
}

// --- Fixed, broken and unchanged ------------------------------------------------------------------

export function ChangesChart({ report }: { report: RunReport }) {
  const live = report.run.against_live;
  // A run about safety or general skills is compared only with the model before tuning.
  if (report.safety || report.general) return null;
  if (!live?.available || !live.comparison) {
    return (
      <NoComparison>
        {live?.unavailable_reason ?? 'This run was not compared with a live version.'}
      </NoComparison>
    );
  }
  if (live.comparison.difference === 'not_comparable') {
    return <NoComparison>{live.comparison.detail}</NoComparison>;
  }
  return <Changes report={report} live={live.label ?? 'the live version'} all={live.comparison} />;
}

function NoComparison({ children }: { children: ReactNode }) {
  return (
    <Card title="Fixed and broken cases">
      <p>There is no comparison with a live version.</p>
      <p dir="auto">{children}</p>
    </Card>
  );
}

function Changes(props: { report: RunReport; live: string; all: CaseChanges['all'] }) {
  const { report, live, all } = props;
  const { run } = report;
  const { find, most, controls } = useMany(run.slices?.length ?? 0, 'category', 'categories');
  const data = useMemo(
    (): CaseChanges => ({
      ...tested(report),
      live,
      all,
      slices: (report.run.slices ?? []).map((slice) => ({
        name: slice.name,
        comparison: slice.against_live ?? null,
      })),
      find,
      ...(most === null ? {} : { most }),
    }),
    [report, live, all, find, most],
  );
  const chart = useMemo(
    () =>
      caseChangesChart((change, slice, count) => (
        <Cases run={run} slice={slice} view={VIEW[change]} order="importance" expected={count} />
      )),
    [run],
  );
  return (
    <div className="nx-stack">
      {controls}
      {shownChanges(data).length === 0 ? <NothingFound /> : <Chart chart={chart} data={data} />}
    </div>
  );
}

const VIEW: Record<CaseChange, Schemas['CaseView'] | 'same_as_live'> = {
  broken: 'worse_than_live',
  fixed: 'better_than_live',
  unchanged: 'same_as_live',
};

// --- The cases behind a mark ----------------------------------------------------------------------

const passed = (entry: Entry, side: 'subject' | 'live') => entry.results[side] === 'passed';

/** The cases that nobody may read are counted in every total, and never listed. */
export function Cases(props: {
  run: Run;
  slice: string;
  view: Schemas['CaseView'] | 'same_as_live';
  order: Schemas['CaseOrder'];
  expected: number;
  /** The tab with the chart, so that the page of a case leads back to it. */
  tab?: 'slices' | 'cases';
}) {
  const { run, slice, view, order, expected, tab = 'cases' } = props;
  const navigate = useNavigate();
  const [query] = useSearchParams();
  const [listed, setListed] = useState<number | null>(null);
  const hasLive = run.against_live?.available ?? false;
  const rows = useCursorRows<Entry>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/evaluation/runs/{run_id}/cases', {
          params: {
            path: { run_id: run.id },
            query: {
              view: view === 'same_as_live' ? 'all' : view,
              slice,
              order,
              limit,
              ...(cursor ? { cursor } : {}),
            },
          },
          signal,
        }),
      );
      const nextCursor = page.next_cursor ?? null;
      // The engine has no list of the unchanged cases, so the others are left out here.
      if (view !== 'same_as_live') {
        setListed(page.total);
        return { items: page.items, nextCursor };
      }
      return {
        items: page.items.filter((entry) => passed(entry, 'subject') === passed(entry, 'live')),
        nextCursor,
      };
    },
    [run.id, slice, view, order],
    200,
  );
  const blind = listed === null ? 0 : expected - listed;
  const columns: ReadonlyArray<Column<Entry>> = [
    { id: 'question', header: 'Question', minWidth: 18, grow: 4, cell: (row) => row.question },
    {
      id: 'subject',
      header: 'This model',
      minWidth: 9,
      grow: 0,
      cell: (row) => <ShortResult status={row.results['subject']} />,
    },
    ...(hasLive
      ? [
          {
            id: 'live',
            header: 'Live version',
            minWidth: 9,
            grow: 0,
            cell: (row: Entry) => <ShortResult status={row.results['live']} />,
          },
        ]
      : []),
  ];
  return (
    <div className="nx-stack">
      {blind > 0 && (
        <Notice tone="info">
          {formatNumber(blind)} of these {plural(expected, 'case is', 'cases are')} blind. They
          count, and nobody can open them.
        </Notice>
      )}
      <DataTable
        label={`Cases of “${slice}”`}
        columns={columns}
        rows={rows}
        rowId={(row) => row.case_id}
        onOpenRow={(row) => {
          const search = new URLSearchParams({ tab });
          for (const name of MANY) {
            const value = query.get(name);
            if (value) search.set(name, value);
          }
          if (tab === 'cases') search.set('slice', slice);
          if (tab === 'cases' && view !== 'same_as_live' && view !== 'all')
            search.set('view', view);
          void navigate({
            pathname: `/evaluation/runs/${run.id}/cases/${row.case_id}`,
            search: search.toString(),
          });
        }}
        whenEmpty={
          <EmptyState title="No case to open">
            {expected === 0 ? 'There is none of this kind.' : 'All of them are blind.'}
          </EmptyState>
        }
      />
      <p>
        <Link to={`/evaluation/runs/${run.id}?tab=cases&slice=${encodeURIComponent(slice)}`}>
          See all cases of this category
        </Link>
      </p>
    </div>
  );
}

// --- Many categories ------------------------------------------------------------------------------

/** What `useMany` keeps in the address, so that "Back" finds the same chart again. */
const MANY = ['category', 'all_categories'];

/** A search and "show all", as soon as there are more than fit on a screen. */
function useMany(count: number, one: string, many: string) {
  const [query, setQuery] = useSearchParams();
  // The address follows a moment after a key is pressed, and a field must not wait for it.
  const [find, setFind] = useState(query.get('category') ?? '');
  const isAll = query.get('all_categories') === 'yes';
  const keep = (name: string, value: string | null) =>
    setQuery(
      (old) => {
        const next = new URLSearchParams(old);
        if (value) next.set(name, value);
        else next.delete(name);
        return next;
      },
      { replace: true },
    );
  if (count <= MOST) return { find: '', most: null, controls: null };
  return {
    find,
    most: isAll ? null : MOST,
    controls: (
      <div className="ev-many">
        <SearchField
          label={`Find a ${one}`}
          value={find}
          onChange={(value) => {
            setFind(value);
            keep('category', value);
          }}
        />
        <Button onClick={() => keep('all_categories', isAll ? null : 'yes')}>
          {isAll ? `Show the ${MOST} weakest` : `Show all ${plural(count, one, many)}`}
        </Button>
      </div>
    ),
  };
}

function NothingFound() {
  return <EmptyState title="No category with this name">Change the search.</EmptyState>;
}
