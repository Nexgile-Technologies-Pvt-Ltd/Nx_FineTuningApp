/** The list of all model versions (REG-1, REG-2). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  PageHeader,
  SelectField,
  Toolbar,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import {
  SHOWN_STATUSES,
  scoreWords,
  statusWords,
  type Version,
  VersionState,
  type VersionStatus,
} from './words';

const columns: ReadonlyArray<Column<Version>> = [
  {
    id: 'version',
    header: 'Version',
    cell: (row) => `${row.line_name}, ${row.name}`,
    minWidth: 14,
    grow: 2,
  },
  { id: 'state', header: 'State', cell: (row) => <VersionState version={row} />, minWidth: 14 },
  { id: 'base', header: 'Base model', cell: (row) => row.base_name, minWidth: 12 },
  { id: 'score', header: 'Score', cell: score, minWidth: 14 },
  { id: 'owner', header: 'Owner', cell: (row) => row.owner_name },
  {
    id: 'registered',
    header: 'Registered',
    cell: (row) => formatDateTime(row.registered_at),
    minWidth: 12,
  },
];

function score(row: Version) {
  const found = row.scores.find((it) => it.against === 'source_truth');
  return found ? scoreWords(found) : 'Not tested';
}

export function VersionsScreen({ projectId, query }: Partial<ScreenProps>) {
  const inProject = projectId ? { project_id: projectId } : {};
  const [line, setLine] = useState(query?.get('line') ?? 'all');
  const [status, setStatus] = useState<VersionStatus | 'all'>('all');
  const navigate = useNavigate();
  const lines = useRequest(
    (signal) =>
      unwrap(engine.GET('/api/v1/registry/lines', { params: { query: inProject }, signal })),
    [projectId],
  );
  const rows = useCursorRows<Version>(
    async ({ cursor, limit, signal }) => {
      const filters = {
        cursor,
        limit,
        ...inProject,
        ...(line === 'all' ? {} : { line_id: line }),
        ...(status === 'all' ? {} : { status: [status] }),
      };
      const page = await unwrap(
        engine.GET('/api/v1/registry/versions', { params: { query: filters }, signal }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [projectId, line, status],
  );
  const known = lines.status === 'ready' ? lines.data : [];
  const isUnknown = line !== 'all' && !known.some((it) => it.id === line);
  const filtered = line !== 'all' || status !== 'all';

  return (
    <div className="nx-stack">
      <PageHeader
        title="Model versions"
        actions={
          <>
            <Link to="/registry/inventory">Model inventory</Link>
            <Link to="/registry/keys">Signing keys</Link>
            <Link to="/registry/import">Import a version</Link>
          </>
        }
      >
        Every version that was trained or imported here, and what state it is in.
      </PageHeader>
      <Toolbar label="Filters">
        <SelectField
          label="Model line"
          value={line}
          onChange={setLine}
          options={[
            { value: 'all', label: 'All model lines' },
            // A line without a version is not in the list, and a link can still name it.
            ...(isUnknown ? [{ value: line, label: 'The line of the link' }] : []),
            ...known.map((it) => ({ value: it.id, label: it.name })),
          ]}
        />
        <SelectField<VersionStatus | 'all'>
          label="State"
          value={status}
          onChange={setStatus}
          options={[
            { value: 'all', label: 'All states' },
            ...SHOWN_STATUSES.map((value) => ({ value, label: statusWords(value) })),
          ]}
        />
      </Toolbar>
      <DataTable
        label="Model versions"
        columns={columns}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={(row) => navigate(`/registry/versions/${row.id}`)}
        whenEmpty={
          filtered ? (
            <EmptyState
              title="No version matches"
              action={
                <Button
                  onClick={() => {
                    setLine('all');
                    setStatus('all');
                  }}
                >
                  Clear the filters
                </Button>
              }
            />
          ) : (
            <EmptyState title="No model versions yet">
              A version appears here when a training run finishes, or when you import one.
            </EmptyState>
          )
        }
      />
    </div>
  );
}
