/** All test sets of a model line, or of the whole workspace. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  EmptyState,
  Load,
  PageHeader,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { blindWords, type TestSetEntry } from './data';
import { NewTestSetDialog } from './NewTestSetDialog';

const NEEDS_LINE = 'Open this page from a model line first, because each test set belongs to one.';

const COLUMNS: ReadonlyArray<Column<TestSetEntry>> = [
  {
    id: 'name',
    header: 'Test set',
    minWidth: 14,
    grow: 2,
    cell: ({ test_set: set }) => set.name,
    sortValue: ({ test_set: set }) => set.name,
  },
  {
    id: 'line',
    header: 'Model line',
    minWidth: 12,
    cell: (row) => row.line_name ?? 'Not available now',
    sortValue: (row) => row.line_name ?? null,
  },
  {
    id: 'version',
    header: 'Version in use',
    minWidth: 8,
    grow: 0,
    align: 'end',
    cell: ({ test_set: set }) => set.version,
  },
  {
    id: 'cases',
    header: 'Open cases',
    minWidth: 8,
    grow: 0,
    align: 'end',
    cell: ({ test_set: set }) => set.open_cases,
    sortValue: ({ test_set: set }) => set.open_cases,
  },
  {
    id: 'blind',
    header: 'Blind part',
    minWidth: 18,
    grow: 2,
    cell: ({ test_set: set }) => blindWords(set),
  },
  {
    id: 'slices',
    header: 'Categories',
    minWidth: 14,
    cell: ({ test_set: set }) => {
      const small = set.slices.filter((slice) => slice.warning).length;
      return small === 0 ? (
        <StatusLabel tone="good">{set.slices.length} with enough cases</StatusLabel>
      ) : (
        <StatusLabel tone="warn">
          {small} of {set.slices.length} with few cases
        </StatusLabel>
      );
    },
  },
];

export function TestSetsScreen({ query }: ScreenProps) {
  const line = query.get('line');
  const navigate = useNavigate();
  const [adding, setAdding] = useState(false);
  const sets = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/test-sets', {
          params: { query: line ? { line_id: line } : {} },
          signal,
        }),
      ),
    [line],
  );
  const open = (id: string) => navigate(`/evaluation/test-sets/${id}`);
  const add = (
    <Button
      variant="primary"
      icon="add"
      blockedReason={line ? null : NEEDS_LINE}
      onClick={() => setAdding(true)}
    >
      New test set
    </Button>
  );
  return (
    <>
      <PageHeader title="Test sets" actions={add}>
        The questions that decide whether a model is good enough.{' '}
        <Link to="/evaluation/graders">Try a grader</Link>
        {line && (
          <>
            {', or '}
            <Link to={`/evaluation/runs?line=${line}`}>see all runs of this line</Link>
          </>
        )}
      </PageHeader>
      <Load
        state={sets}
        loadingLabel="Loading test sets"
        isEmpty={(data) => data.items.length === 0}
        whenEmpty={
          <EmptyState title="No test sets yet">
            Import a file with questions and right answers, or take the test part of a dataset.
          </EmptyState>
        }
      >
        {(data) => (
          <DataTable
            label="Test sets"
            layout="fit"
            columns={COLUMNS}
            rows={data.items}
            rowId={(row) => row.test_set.id}
            onOpenRow={(row) => open(row.test_set.id)}
          />
        )}
      </Load>
      {line && (
        <NewTestSetDialog
          open={adding}
          lineId={line}
          onClose={() => setAdding(false)}
          onMade={(made) => open(made.id)}
        />
      )}
    </>
  );
}
