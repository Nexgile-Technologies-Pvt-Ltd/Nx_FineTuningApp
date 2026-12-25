/** All removals of a project, and how a new one starts (MON-9). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  Load,
  Notice,
  PageHeader,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useLiveReload } from '../../app/live';
import { useRights } from '../../app/rights';
import { RemoveDocumentsDialog, RemovePersonDialog } from './RemovalStart';
import { layoutFor, REMOVAL_KIND, type RemovalSummary, STATE } from './removals';
import { TOPICS } from './words';

const columns: ReadonlyArray<Column<RemovalSummary>> = [
  { id: 'title', header: 'Removal', cell: (row) => row.title, grow: 2, minWidth: 11 },
  { id: 'kind', header: 'What goes', cell: (row) => REMOVAL_KIND[row.kind], minWidth: 7 },
  {
    id: 'state',
    header: 'State',
    cell: (row) => <StatusLabel tone={STATE[row.state].tone}>{STATE[row.state].words}</StatusLabel>,
    minWidth: 12,
  },
  { id: 'waits', header: 'Waits for', cell: waitsFor, grow: 2, minWidth: 14 },
  {
    id: 'asked',
    header: 'Asked',
    cell: (row) => `${formatDateTime(row.asked_at)}, ${row.asked_by}`,
    minWidth: 14,
  },
];

function waitsFor(row: RemovalSummary) {
  if (row.waits_for) return row.waits_for;
  if (row.risk_until) return `The end of the accepted risk, ${formatDateTime(row.risk_until)}`;
  return row.ended_at ? '' : 'Nothing';
}

export function RemovalsScreen({ projectId }: Partial<ScreenProps>) {
  const navigate = useNavigate();
  const can = useRights();
  const [open, setOpen] = useState<'documents' | 'person'>();
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/monitoring/removals', {
          params: { query: projectId ? { project_id: projectId } : {} },
          signal,
        }),
      ),
    [projectId],
  );
  useLiveReload(TOPICS, state.reload);
  const mayStart = Boolean(projectId) && can('build', projectId ?? null);
  const dialog = {
    projectId: projectId ?? '',
    onClose: () => setOpen(undefined),
    onStarted: (id: string) => navigate(`/monitoring/removals/${id}`),
  };
  return (
    <div className="nx-stack">
      <PageHeader
        title="Removals"
        trail={<Link to="/monitoring">Live checks</Link>}
        actions={
          mayStart && (
            <>
              <Button onClick={() => setOpen('person')}>Remove a person</Button>
              <Button onClick={() => setOpen('documents')}>Remove documents</Button>
            </>
          )
        }
      >
        When a document is withdrawn, or a person wants to be forgotten, the app finds everything
        that was made from it: rows, datasets, models and test cases. You see the plan before
        anything is deleted.
      </PageHeader>
      {!mayStart && (
        <Notice
          tone="info"
          title={projectId ? 'Your role does not allow a new removal' : 'Open a project first'}
        >
          <p>
            {projectId
              ? 'Ask somebody who may build in this project.'
              : 'A removal belongs to one project. Here are those of all projects.'}
          </p>
        </Notice>
      )}
      <Load state={state} loadingLabel="Loading the removals">
        {(removals) => (
          <DataTable
            label="Removals"
            layout={layoutFor(removals)}
            columns={columns}
            rows={removals}
            rowId={(row) => row.id}
            onOpenRow={(row) => navigate(`/monitoring/removals/${row.id}`)}
            whenEmpty={
              <EmptyState title="Nothing was removed yet">
                A removal begins with a search, and the search alone changes nothing.
              </EmptyState>
            }
          />
        )}
      </Load>
      {open === 'documents' && <RemoveDocumentsDialog {...dialog} />}
      {open === 'person' && <RemovePersonDialog {...dialog} />}
    </div>
  );
}
