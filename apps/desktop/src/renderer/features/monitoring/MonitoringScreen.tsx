/** Every model line with its next check, also those that nobody watches (MON-1). */
import { unwrap } from '@nexgile/api-client';
import {
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  Load,
  PageHeader,
  useRequest,
} from '@nexgile/ui';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useLiveReload } from '../../app/live';
import { AlertCards } from './AlertCards';
import { byUrgency, CheckLabel, scheduleWords, TOPICS, type Watch, WatchLabel } from './words';

const columns: ReadonlyArray<Column<Watch>> = [
  { id: 'line', header: 'Model line', cell: (row) => row.line_name, grow: 2, minWidth: 11 },
  { id: 'state', header: 'State', cell: (row) => <WatchLabel state={row.state} />, minWidth: 11 },
  { id: 'next', header: 'Next check', cell: nextCheck, minWidth: 12 },
  {
    id: 'last',
    header: 'Last check',
    cell: (row) =>
      row.last ? (
        <>
          <CheckLabel check={row.last} /> {formatDateTime(row.last.ended_at)}
        </>
      ) : (
        'Never'
      ),
    minWidth: 18,
  },
  {
    id: 'versions',
    header: 'Live now',
    cell: (row) => row.live_versions.join(', ') || 'None',
    minWidth: 6,
  },
  { id: 'schedule', header: 'Schedule', cell: (row) => scheduleWords(row.schedule), minWidth: 10 },
];

function nextCheck(row: Watch) {
  if (row.running) return row.running.state === 'running' ? 'Runs now' : 'Waits for its turn';
  if (row.next_check_at) return formatDateTime(row.next_check_at);
  return row.state === 'no_live_version' ? 'When a version is live' : 'None, checks are off';
}

export function MonitoringScreen({ projectId }: Partial<ScreenProps>) {
  const navigate = useNavigate();
  const state = useRequest(
    async (signal) => {
      const query = projectId ? { project_id: projectId } : {};
      const [watches, alerts] = await Promise.all([
        unwrap(engine.GET('/api/v1/monitoring/lines', { params: { query }, signal })),
        unwrap(engine.GET('/api/v1/monitoring/alerts', { signal })),
      ]);
      const lines = new Set(watches.map((it) => it.line_id));
      return {
        watches: [...watches].sort(byUrgency),
        alerts: alerts.filter((it) => it.line_id == null || lines.has(it.line_id)),
      };
    },
    [projectId],
  );
  useLiveReload(TOPICS, state.reload);
  return (
    <div className="nx-stack">
      <PageHeader title="Live checks" actions={<Link to="/monitoring/removals">Removals</Link>}>
        The versions that answer real users are tested again and again, and compared with the test
        at release. The app has to be open at that time. A check that was missed runs once at the
        next start.
      </PageHeader>
      <Load state={state} loadingLabel="Loading the checks">
        {({ watches, alerts }) => (
          <>
            <AlertCards alerts={alerts} onClosed={state.reload} />
            <DataTable
              label="Model lines"
              columns={columns}
              rows={watches}
              rowId={(row) => row.line_id}
              onOpenRow={(row) => navigate(`/monitoring/lines/${row.line_id}`)}
              whenEmpty={
                <EmptyState title="No model lines yet">
                  A model line is checked by itself as soon as one of its versions is live.
                </EmptyState>
              }
            />
          </>
        )}
      </Load>
    </div>
  );
}
