/** The cases of a finished run. The filters are in the address, so a link opens the same view. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  type Column,
  DataTable,
  EmptyState,
  formatNumber,
  Notice,
  plural,
  SelectField,
  StatusLabel,
  type Tone,
  Toolbar,
  useCursorRows,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router';
import { engine } from '../../app/engine';
import { DeletedCases } from './DeletedCases';
import type { Run } from './run-words';

type Entry = Schemas['RunCaseEntry'];
type View = Schemas['CaseView'];
type Order = Schemas['CaseOrder'];

const RESULT: Record<Schemas['GradeStatus'], { tone: Tone; words: string }> = {
  passed: { tone: 'good', words: 'Passed' },
  failed: { tone: 'bad', words: 'Failed' },
  error: { tone: 'warn', words: 'Error' },
  waiting: { tone: 'quiet', words: 'Waits for a person' },
  not_graded: { tone: 'warn', words: 'Not graded' },
};

export function ShortResult({ status }: { status: Schemas['GradeStatus'] | undefined }) {
  if (!status) return <>Not asked</>;
  return <StatusLabel tone={RESULT[status].tone}>{RESULT[status].words}</StatusLabel>;
}

const VIEWS: ReadonlyArray<{ value: View; label: string; needs?: 'frontier' | 'live' | 'base' }> = [
  { value: 'all', label: 'All cases' },
  { value: 'not_passed', label: 'Not passed' },
  { value: 'critical_not_passed', label: 'Critical and not passed' },
  { value: 'no_result', label: 'Without a result' },
  { value: 'worse_than_live', label: 'Broken since the live version', needs: 'live' },
  { value: 'better_than_live', label: 'Fixed since the live version', needs: 'live' },
  { value: 'worse_than_frontier', label: 'Only the frontier model passed', needs: 'frontier' },
  { value: 'better_than_frontier', label: 'Only this model passed', needs: 'frontier' },
  { value: 'worse_than_base', label: 'Broken by tuning', needs: 'base' },
  { value: 'better_than_base', label: 'Fixed by tuning', needs: 'base' },
  { value: 'graders_disagree', label: 'Graders disagree' },
];

const OTHER_SIDES = [
  { id: 'frontier', header: 'Frontier model' },
  { id: 'live', header: 'Live version' },
  { id: 'base', header: 'Before tuning' },
] as const;

const ALL = '*';

const ORDERS: ReadonlyArray<{ value: Order; label: string }> = [
  { value: 'test_set', label: 'Order of the test set' },
  { value: 'result', label: 'Failed first' },
  { value: 'importance', label: 'Critical and important first' },
  { value: 'slice', label: 'By category' },
];

/** What the list shows, taken from the address. The page of a case keeps it for its way back. */
function caseFilter(query: URLSearchParams) {
  return {
    view: VIEWS.find((entry) => entry.value === query.get('view'))?.value ?? 'all',
    order: ORDERS.find((entry) => entry.value === query.get('order'))?.value ?? 'test_set',
    slice: query.get('slice'),
    grader: query.get('grader'),
  };
}

export function RunCases({
  run,
  graders,
}: {
  run: Run;
  graders: Readonly<Record<string, string>>;
}) {
  const navigate = useNavigate();
  const [query, setQuery] = useSearchParams();
  const { view, order, slice, grader } = caseFilter(query);
  const [counts, setCounts] = useState({ total: 0, hidden: 0, deleted: 0 });
  const rows = useCursorRows<Entry>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/evaluation/runs/{run_id}/cases', {
          params: {
            path: { run_id: run.id },
            query: {
              view,
              order,
              limit,
              ...(slice ? { slice } : {}),
              ...(grader ? { grader } : {}),
              ...(cursor ? { cursor } : {}),
            },
          },
          signal,
        }),
      );
      setCounts({
        total: page.total,
        hidden: page.hidden_blind_cases,
        deleted: page.deleted_cases,
      });
      return { items: page.items, nextCursor: page.next_cursor, total: page.total };
    },
    [run.id, view, order, slice, grader],
  );
  const has = {
    frontier: run.against_frontier?.available ?? false,
    live: run.against_live?.available ?? false,
    base: run.against_base?.available ?? false,
  };

  // The address changes a moment after a choice. A second choice in that moment must not undo
  // the first, so it starts from the newest one.
  const newest = useRef(query);
  useEffect(() => {
    newest.current = query;
  }, [query]);

  function filter(change: Record<string, string | null>) {
    const next = new URLSearchParams(newest.current);
    for (const [name, value] of Object.entries(change)) {
      if (value === null) next.delete(name);
      else next.set(name, value);
    }
    newest.current = next;
    setQuery(next, { replace: true });
  }

  const columns: ReadonlyArray<Column<Entry>> = [
    { id: 'question', header: 'Question', minWidth: 20, grow: 4, cell: (row) => row.question },
    { id: 'slice', header: 'Category', minWidth: 9, cell: (row) => row.slice },
    {
      id: 'subject',
      header: 'This model',
      minWidth: 9,
      grow: 0,
      cell: (row) => <ShortResult status={row.results.subject} />,
    },
    ...OTHER_SIDES.filter((side) => has[side.id]).map(({ id, header }) => ({
      id,
      header,
      minWidth: 9,
      grow: 0,
      cell: (row: Entry) => <ShortResult status={row.results[id]} />,
    })),
    {
      id: 'marks',
      header: 'Marks',
      minWidth: 9,
      grow: 0,
      cell: (row) => (
        <>
          {row.critical && <StatusLabel tone="info">Critical</StatusLabel>}{' '}
          {row.disagree && <StatusLabel tone="warn">Graders disagree</StatusLabel>}
        </>
      ),
    },
  ];

  return (
    <div className="nx-stack">
      {counts.hidden > 0 && (
        <Notice tone="info">
          {plural(counts.hidden, 'blind case is', 'blind cases are')} in the totals above and not in
          this list, whatever you filter by.
        </Notice>
      )}
      <DeletedCases count={counts.deleted}>They still count in the totals above.</DeletedCases>
      <Toolbar label="Filters">
        <SelectField
          label="Result"
          hideLabel
          value={view}
          onChange={(value) => filter({ view: value === 'all' ? null : value })}
          options={VIEWS.filter((entry) => !entry.needs || has[entry.needs])}
        />
        <SelectField
          label="Category"
          hideLabel
          value={slice ?? ALL}
          onChange={(value) => filter({ slice: value === ALL ? null : value })}
          options={[
            { value: ALL, label: 'All categories' },
            ...run.slices.map((entry) => ({ value: entry.name, label: entry.name })),
          ]}
        />
        {Object.keys(graders).length > 1 && (
          <SelectField
            label="Grader"
            hideLabel
            value={grader ?? ALL}
            onChange={(value) => filter({ grader: value === ALL ? null : value })}
            options={[
              { value: ALL, label: 'All graders' },
              ...Object.entries(graders).map(([id, name]) => ({
                value: id,
                label: `Not passed by ${name}`,
              })),
            ]}
          />
        )}
        <SelectField
          label="Order"
          hideLabel
          value={order}
          onChange={(value) => filter({ order: value === 'test_set' ? null : value })}
          options={ORDERS}
        />
        <span role="status">
          {formatNumber(counts.total)} {counts.total === 1 ? 'case fits' : 'cases fit'}
        </span>
      </Toolbar>
      <DataTable
        label="Cases of this run"
        columns={columns}
        rows={rows}
        rowId={(row) => row.case_id}
        onOpenRow={(row) =>
          navigate({
            pathname: `/evaluation/runs/${run.id}/cases/${row.case_id}`,
            search: query.toString(),
          })
        }
        whenEmpty={<EmptyState title="No open case fits">Change the filters.</EmptyState>}
      />
    </div>
  );
}
