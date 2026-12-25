import type { Schemas } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  formatDateTime,
  formatNumber,
  Load,
  PageHeader,
  PlaceLabel,
  type Problem,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useCallback, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { AddFiles } from './AddFiles';
import { NoProject, projectOf } from './project';
import { readersAddress } from './readers';
import { loadSources, startSync } from './requests';
import { MissingAudience, NarrowedNotice } from './SharingCard';
import { SyncProblem } from './SyncProblem';
import { ConnectForm } from './ConnectForm';
import { isSyncing, unread, useSyncWatch } from './useSyncWatch';
import { countOf, SyncStateLabel } from './words';

type Source = Schemas['SourceInfo'];

export function SourcesScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  return projectId ? <Sources projectId={projectId} /> : <NoProject />;
}

function Sources({ projectId }: { projectId: string }) {
  const navigate = useNavigate();
  const [connecting, setConnecting] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const state = useRequest((signal) => loadSources(projectId, signal), [projectId]);
  const reloadNow = state.status === 'loading' ? undefined : state.reload;
  const reload = useCallback(() => reloadNow?.(), [reloadNow]);
  const sources = state.status === 'ready' ? state.data.items : [];
  useSyncWatch(sources, reload);

  async function sync(sourceId: string) {
    setProblem(null);
    try {
      await startSync(sourceId);
      reload();
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  const columns: Array<Column<Source>> = [
    { id: 'name', header: 'Source', cell: (row) => row.name, minWidth: 10, grow: 2 },
    { id: 'kind', header: 'Kind', cell: (row) => row.kind_label, minWidth: 8 },
    {
      id: 'place',
      header: 'Where',
      cell: (row) => <PlaceLabel local={row.is_local} />,
      minWidth: 9,
    },
    {
      id: 'documents',
      header: 'Documents ready',
      cell: (row) => <Ready source={row} />,
      align: 'end',
    },
    {
      id: 'sync',
      header: 'Last sync',
      cell: (row) => <LastSync source={row} />,
      minWidth: 11,
      grow: 2,
    },
    {
      id: 'actions',
      header: 'Action',
      cell: (row) =>
        row.kind === 'uploads' ? null : (
          <Button
            size="small"
            icon="refresh"
            busy={isSyncing(row)}
            aria-label={`Sync “${row.name}” now`}
            onClick={() => void sync(row.id)}
          >
            Sync now
          </Button>
        ),
      minWidth: 9,
    },
  ];
  const connect = (
    <Button variant="primary" icon="add" onClick={() => setConnecting(true)}>
      Connect a source
    </Button>
  );

  return (
    <div className="nx-stack">
      <PageHeader
        title="Sources"
        actions={
          <>
            <Link to={readersAddress(projectId)}>Readers</Link>
            {connect}
          </>
        }
      >
        Where the documents of this project come from. The app only reads from a source. It never
        changes or deletes a file there.
      </PageHeader>
      {problem && <SyncProblem problem={problem} />}
      <AddFiles projectId={projectId} onSent={reload} />
      <MissingAudience sources={sources} />
      <NarrowedNotice projectId={projectId} />
      <Load
        state={state}
        loadingLabel="Loading sources"
        isEmpty={(page) => page.items.length === 0}
        whenEmpty={
          <EmptyState title="No sources yet" action={connect}>
            Connect a folder or a service such as SharePoint to keep its documents up to date, or
            add single files above.
          </EmptyState>
        }
      >
        {(page) => (
          <DataTable
            label="Sources"
            layout="fit"
            columns={columns}
            rows={page.items}
            rowId={(row) => row.id}
            onOpenRow={(row) =>
              navigate(`/sources/connections/${row.id}?project=${encodeURIComponent(projectId)}`)
            }
          />
        )}
      </Load>
      <Dialog open={connecting} title="Connect a source" onClose={() => setConnecting(false)}>
        <ConnectForm
          projectId={projectId}
          onCancel={() => setConnecting(false)}
          onSaved={(id, next) => {
            setConnecting(false);
            void navigate(
              `/sources/connections/${id}/${next}?project=${encodeURIComponent(projectId)}`,
            );
          }}
        />
      </Dialog>
    </div>
  );
}

function Ready({ source }: { source: Source }) {
  const states = source.documents_by_state;
  const there = Object.entries(states)
    .filter(([state]) => state !== 'deleted')
    .reduce((sum, [, count]) => sum + count, 0);
  return (
    <span>
      {formatNumber(states['ready'] ?? 0)} of {formatNumber(there)}
    </span>
  );
}

function LastSync({ source }: { source: Source }) {
  const sync = source.last_sync;
  if (source.sync_now) {
    const toRead = sync?.state === 'running' ? sync.counts['to_read'] : null;
    return (
      <span className="nx-row">
        <SyncStateLabel state={source.sync_now} />
        {typeof toRead === 'number' && sync && (
          <span>
            {formatNumber(countOf(sync, 'read'))} of {formatNumber(toRead)}
          </span>
        )}
      </span>
    );
  }
  if (!sync) return <span>Not synced yet</span>;
  if (unread(source) > 0) {
    return (
      <StatusLabel tone="info" icon="stateRunning">
        Reading, {formatNumber(unread(source))} left
      </StatusLabel>
    );
  }
  return (
    <span className="nx-row">
      <SyncStateLabel state={sync.state} />
      <time dateTime={sync.started_at}>{formatDateTime(sync.started_at)}</time>
    </span>
  );
}
