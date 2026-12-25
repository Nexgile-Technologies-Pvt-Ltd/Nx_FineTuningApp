/** Every version that answers real users now or did so before, for the model inventory of the
 * company (REG-10). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  CheckboxField,
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  formatShare,
  Load,
  Notice,
  PageHeader,
  plural,
  StatusLabel,
  Toolbar,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { SaveCard } from './SaveCard';

type Row = Schemas['InventoryRow'];

const written = (value: string | null) =>
  value ?? <StatusLabel tone="warn">Not filled in</StatusLabel>;

const columns: ReadonlyArray<Column<Row>> = [
  {
    id: 'model',
    header: 'Model',
    cell: (row) => `${row.model}, ${row.version}`,
    sortValue: (row) => `${row.model} ${row.version}`,
    minWidth: 14,
    grow: 2,
  },
  {
    id: 'status',
    header: 'State',
    cell: (row) => row.status,
    sortValue: (row) => row.status,
    minWidth: 9,
  },
  { id: 'owner', header: 'Owner', cell: (row) => row.owner, sortValue: (row) => row.owner },
  {
    id: 'risk',
    header: 'Risk class',
    cell: (row) => written(row.risk_class),
    sortValue: (row) => row.risk_class,
    minWidth: 10,
  },
  {
    id: 'tested',
    header: 'Last test',
    cell: (row) => (row.tested_at ? formatDateTime(row.tested_at) : 'Never tested'),
    sortValue: (row) => row.tested_at,
    minWidth: 12,
  },
  {
    id: 'share',
    header: 'Passed',
    cell: (row) =>
      row.test_share === null
        ? 'Not known'
        : `${formatShare(row.test_share)} (${formatShare(row.test_low)} to ${formatShare(row.test_high)})`,
    sortValue: (row) => row.test_share,
    minWidth: 13,
  },
  {
    id: 'purpose',
    header: 'Purpose',
    cell: (row) => written(row.purpose),
    sortValue: (row) => row.purpose,
    minWidth: 14,
    grow: 2,
  },
];

export function InventoryScreen() {
  const [all, setAll] = useState(false);
  const navigate = useNavigate();
  const inventory = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/registry/inventory', {
          params: { query: { also_never_live: all } },
          signal,
        }),
      ),
    [all],
  );
  return (
    <div className="nx-stack">
      <PageHeader
        title="Model inventory"
        trail={<Link to="/registry">Model versions</Link>}
        actions={
          <SaveCard
            kind="inventory"
            path="/api/v1/registry/inventory/file"
            query={{ also_never_live: String(all) }}
            stem={inventory.status === 'ready' ? inventory.data.file_stem : 'model-inventory'}
            formats={['csv', 'json']}
          />
        }
      >
        Every version that answers real users now or did so before.
      </PageHeader>
      <Toolbar label="Filters">
        <CheckboxField
          label="Also list versions that never answered real users"
          checked={all}
          onChange={setAll}
        />
      </Toolbar>
      <Load state={inventory} loadingLabel="Making the list">
        {({ rows, not_filled_in }) => (
          <>
            {not_filled_in > 0 && (
              <Notice
                tone="warn"
                title={`${plural(not_filled_in, 'version has', 'versions have')} no purpose or no risk class`}
              >
                Open the version and write the texts of its card.
              </Notice>
            )}
            <DataTable
              label="Model inventory"
              columns={columns}
              rows={rows}
              rowId={(row) => row.version_id}
              onOpenRow={(row) => navigate(`/registry/versions/${row.version_id}/card`)}
              whenEmpty={
                <EmptyState title="No version was live yet">
                  A version appears here with its first release. Until then you can list the others.
                </EmptyState>
              }
            />
          </>
        )}
      </Load>
    </div>
  );
}
