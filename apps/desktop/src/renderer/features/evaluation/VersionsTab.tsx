/** Every version of a test set, and which one the gate uses. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  ConfirmDialog,
  DataTable,
  formatDateTime,
  Load,
  plural,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { VersionInfo } from './data';

export function VersionsTab({ info, onChanged }: { info: VersionInfo; onChanged: () => void }) {
  const id = info.test_set.id;
  const navigate = useNavigate();
  const [choosing, setChoosing] = useState<number | null>(null);
  const versions = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/test-sets/{test_set_id}/versions', {
          params: { path: { test_set_id: id } },
          signal,
        }),
      ),
    [id, info],
  );
  const columns: ReadonlyArray<Column<VersionInfo>> = [
    {
      id: 'number',
      header: 'Version',
      minWidth: 6,
      grow: 0,
      align: 'end',
      cell: (row) => row.test_set.version,
    },
    {
      id: 'made',
      header: 'Made',
      minWidth: 11,
      cell: (row) => formatDateTime(row.test_set.created_at),
    },
    { id: 'reason', header: 'Reason', minWidth: 16, grow: 3, cell: (row) => row.reason },
    {
      id: 'cases',
      header: 'Open and blind cases',
      minWidth: 10,
      cell: (row) => `${row.test_set.open_cases} and ${row.test_set.blind_cases}`,
    },
    {
      id: 'use',
      header: 'Use',
      minWidth: 11,
      cell: (row) =>
        row.in_use ? (
          <StatusLabel tone="good">In use</StatusLabel>
        ) : (
          <Button
            size="small"
            blockedReason={
              row.deleted_cases > 0
                ? `The text of ${plural(row.deleted_cases, 'case', 'cases')} was deleted for good, so no model can answer this version.`
                : null
            }
            onClick={() => setChoosing(row.test_set.version)}
          >
            Use this version
          </Button>
        ),
    },
  ];
  return (
    <>
      <Load state={versions} loadingLabel="Loading the versions">
        {(data) => (
          <DataTable
            label="Versions"
            layout="fit"
            columns={columns}
            rows={data.items}
            rowId={(row) => String(row.test_set.version)}
            onOpenRow={(row) =>
              navigate(`/evaluation/test-sets/${id}?version=${row.test_set.version}`)
            }
          />
        )}
      </Load>
      <ConfirmDialog
        open={choosing !== null}
        title={`Use version ${choosing} from now on?`}
        confirmLabel="Use this version"
        onClose={() => setChoosing(null)}
        onConfirm={async () => {
          await unwrap(
            engine.POST('/api/v1/evaluation/test-sets/{test_set_id}/use', {
              params: { path: { test_set_id: id } },
              body: { version: choosing ?? 1 },
            }),
          );
          onChanged();
        }}
      >
        <p>
          The gate counts only results with this version. A model that passed with another version
          has to be tested again before it can be released. That also holds for the live version:
          the router gives it no more tasks until it passes. So test it with this version first.
        </p>
      </ConfirmDialog>
    </>
  );
}
