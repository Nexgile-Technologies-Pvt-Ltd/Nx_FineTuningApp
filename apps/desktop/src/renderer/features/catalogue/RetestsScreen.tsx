/** Which live model lines were tested against new base models, and what came of it (CAT-7). */
import { unwrap } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  Load,
  Notice,
  PageHeader,
  plural,
  useRequest,
} from '@nexgile/ui';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { useLiveReload } from '../../app/live';
import { EVERY, isOpen, RETEST_TOPIC, RetestLabel } from './retestWords';
import type { RetestLine } from './words';

const PARTS: Record<string, string> = {
  registry: 'Model versions',
  evaluation: 'Evaluation',
  training: 'Training',
  datasets: 'Datasets',
};

const columns: Column<RetestLine>[] = [
  {
    id: 'line',
    header: 'Model line',
    grow: 2,
    minWidth: 12,
    cell: (row) => (
      <div>
        <Link to={`/catalogue/retests/${row.line_id}`}>{row.line_name}</Link>
        <div className="nx-hint">{row.project_name}</div>
      </div>
    ),
    sortValue: (row) => row.line_name,
  },
  {
    id: 'live',
    header: 'Live version',
    grow: 2,
    minWidth: 12,
    cell: (row) => (
      <div>
        {row.live_version_name}
        <div className="nx-hint">on {row.live_model_name}</div>
      </div>
    ),
  },
  {
    id: 'newest',
    header: 'Newest test',
    grow: 3,
    minWidth: 16,
    cell: (row) =>
      row.newest ? (
        <div>
          <RetestLabel test={row.newest} />
          <div className="nx-hint">
            {isOpen(row.newest)
              ? `Started on ${formatDateTime(row.newest.created_at)}`
              : `${formatDateTime(row.newest.ended_at)}. ${row.newest.headline}`}
          </div>
        </div>
      ) : (
        'Not tested yet'
      ),
    sortValue: (row) => row.newest?.created_at ?? null,
  },
  {
    id: 'schedule',
    header: 'Schedule',
    minWidth: 10,
    cell: (row) =>
      row.every ? (
        <div>
          {EVERY[row.every]}
          <div className="nx-hint">Next on {formatDateTime(row.next_at)}</div>
        </div>
      ) : (
        'Only when you ask'
      ),
  },
];

export function RetestsScreen() {
  const navigate = useNavigate();
  const lines = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/catalogue/retests/lines', { signal })),
    [],
  );
  useLiveReload([RETEST_TOPIC], () => 'reload' in lines && lines.reload());
  return (
    <div className="nx-stack">
      <PageHeader
        title="Tests of new base models"
        trail={<Link to="/catalogue">Model catalogue</Link>}
      >
        A better base model can make a tuned one unnecessary. Test new ones on the same cases as
        your live version, and see whether to keep it, tune again or stop tuning.
      </PageHeader>
      <Load state={lines} loadingLabel="Loading the model lines">
        {(page) =>
          page.missing.length > 0 ? (
            <Notice tone="info" title="This version of the app cannot test new base models yet">
              It needs these parts: {page.missing.map((one) => PARTS[one] ?? one).join(', ')}.
            </Notice>
          ) : (
            <Card title="Live model lines">
              <DataTable
                label="Live model lines"
                layout="fit"
                columns={columns}
                rows={page.items}
                rowId={(row) => row.line_id}
                onOpenRow={(row) => navigate(`/catalogue/retests/${row.line_id}`)}
                whenEmpty={
                  <EmptyState title="No model line has a live version yet">
                    New base models are compared with the version that answers real users. Release a
                    version first.
                  </EmptyState>
                }
              />
              {page.items.length > 0 && page.without_live > 0 && (
                <p className="nx-hint">
                  {plural(page.without_live, 'model line has', 'model lines have')} no live version
                  and cannot be tested yet.
                </p>
              )}
            </Card>
          )
        }
      </Load>
    </div>
  );
}
