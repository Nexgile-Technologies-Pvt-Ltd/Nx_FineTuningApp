/** The runs of a model line or of one test set, the newest first. */
import { unwrap } from '@nexgile/api-client';
import {
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  formatShare,
  JobStatusLabel,
  Load,
  Pager,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { DifferenceLabel, isWorking, type RunInfo } from './run-words';
import { useFollow } from './useRun';

const COLUMNS: ReadonlyArray<Column<RunInfo>> = [
  { id: 'subject', header: 'Tested', minWidth: 12, grow: 2, cell: ({ run }) => run.subject.label },
  {
    id: 'set',
    header: 'Test set',
    minWidth: 12,
    grow: 2,
    cell: ({ run, test_set_name, test_set_kind }) =>
      test_set_kind === 'leaks'
        ? test_set_name
        : `${test_set_name}, version ${run.test_set_version}`,
  },
  {
    id: 'state',
    header: 'State',
    minWidth: 7,
    grow: 0,
    cell: ({ run }) => <JobStatusLabel state={run.state} />,
  },
  {
    id: 'truth',
    header: 'Against the source truth',
    minWidth: 12,
    cell: ({ run, test_set_kind }) => {
      if (test_set_kind === 'leaks' && run.state === 'succeeded') return 'Has a report, no score';
      if (run.score) return `${formatShare(run.score.rate)} of ${run.score.cases}`;
      return isWorking(run) ? `${run.cases_done} of ${run.cases_total} done` : 'No result';
    },
  },
  {
    id: 'frontier',
    header: 'Against the frontier model',
    minWidth: 11,
    cell: ({ run }) => <DifferenceLabel comparison={run.against_frontier?.comparison ?? null} />,
  },
  {
    id: 'live',
    header: 'Against the live version',
    minWidth: 11,
    cell: ({ run }) => <DifferenceLabel comparison={run.against_live?.comparison ?? null} />,
  },
  {
    id: 'base',
    header: 'Against the model before tuning',
    minWidth: 11,
    cell: ({ run }) => <DifferenceLabel comparison={run.against_base?.comparison ?? null} />,
  },
  {
    id: 'made',
    header: 'Started',
    minWidth: 10,
    grow: 0,
    cell: ({ run }) => formatDateTime(run.created_at),
  },
];

/** A run about safety or general skills is compared only with the model before tuning. */
function fits(column: string, runs: readonly RunInfo[]): boolean {
  if (column === 'base') return runs.some(({ run }) => run.against_base);
  if (column === 'frontier' || column === 'live')
    return runs.length === 0 || runs.some(({ run }) => !run.against_base);
  return true;
}

const PAGE = 50;

export function RunList({ lineId, testSetId }: { lineId: string; testSetId?: string }) {
  const navigate = useNavigate();
  // The cursor of every page up to the one on the screen. The newest runs need none.
  const [pages, setPages] = useState<readonly (string | null)[]>([null]);
  const cursor = pages.at(-1) ?? null;
  const runs = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/runs', {
          params: {
            query: {
              line_id: lineId,
              limit: PAGE,
              ...(testSetId ? { test_set_id: testSetId } : {}),
              ...(cursor ? { cursor } : {}),
            },
          },
          signal,
        }),
      ),
    [lineId, testSetId, cursor],
  );
  useFollow(
    runs.status === 'ready' &&
      !runs.refreshing &&
      runs.data.items.some((row) => isWorking(row.run)),
    runs.status === 'ready' ? runs.reload : null,
  );
  return (
    <Load
      state={runs}
      loadingLabel="Loading the runs"
      isEmpty={(data) => data.items.length === 0}
      whenEmpty={
        <EmptyState title="No runs yet">
          Start a run to see how a model does with these questions.
        </EmptyState>
      }
    >
      {(data) => (
        <div className="nx-stack">
          <DataTable
            label="Runs"
            columns={COLUMNS.filter((column) => fits(column.id, data.items))}
            rows={data.items}
            rowId={(row) => row.run.id}
            onOpenRow={(row) => navigate(`/evaluation/runs/${row.run.id}`)}
          />
          {(data.next_cursor || pages.length > 1) && (
            <Pager
              label="Runs"
              from={(pages.length - 1) * PAGE + 1}
              to={(pages.length - 1) * PAGE + data.items.length}
              total={null}
              onFirst={pages.length > 1 ? () => setPages([null]) : null}
              onPrevious={pages.length > 1 ? () => setPages(pages.slice(0, -1)) : null}
              onNext={
                data.next_cursor ? () => setPages([...pages, data.next_cursor ?? null]) : null
              }
            />
          )}
        </div>
      )}
    </Load>
  );
}
