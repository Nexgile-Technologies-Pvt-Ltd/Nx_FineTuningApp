/** What the time limits have deleted, and the certificate about it (ADM-10). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  type Problem,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { save } from './save';
import { DATA_KINDS, dayOf } from './words';

type Deletion = Schemas['DeletionView'];
type Item = Schemas['DeletedItemView'];

const SHOWN = 100;

export function Certificates() {
  const deletions = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/retention/deletions', { signal })),
    [],
  );
  const [open, setOpen] = useState<Deletion | null>(null);
  const columns: Array<Column<Deletion>> = [
    { id: 'at', header: 'When', cell: (row) => formatDateTime(row.started_at), minWidth: 9 },
    {
      id: 'items',
      header: 'Deleted',
      cell: (row) => formatNumber(row.items),
      align: 'end',
      minWidth: 6,
    },
    { id: 'state', header: 'Result', cell: resultOf, minWidth: 12, grow: 1 },
    {
      id: 'backups',
      header: 'In backups until',
      cell: (row) => (row.backups_until ? dayOf(row.backups_until) : 'See the certificate'),
      minWidth: 9,
      grow: 1,
    },
    {
      id: 'open',
      header: 'Certificate',
      cell: (row) => (
        <Button
          size="small"
          aria-label={`Open the certificate of ${formatDateTime(row.started_at)}`}
          onClick={() => setOpen(row)}
        >
          Open
        </Button>
      ),
      minWidth: 7,
    },
  ];
  return (
    <Card title="What was deleted">
      <Load state={deletions} loadingLabel="Loading the certificates">
        {(found) => (
          <DataTable
            label="What was deleted"
            layout="fit"
            rows={found}
            rowId={(row) => row.id}
            columns={columns}
            whenEmpty={<EmptyState title="No time limit has deleted anything yet" />}
          />
        )}
      </Load>
      <Dialog
        open={open !== null}
        size="large"
        title={`Certificate of ${formatDateTime(open?.started_at)}`}
        onClose={() => setOpen(null)}
      >
        {open && <Certificate deletion={open} />}
      </Dialog>
    </Card>
  );
}

function resultOf(row: Deletion) {
  if (!row.finished_at) return <StatusLabel tone="info">Not finished yet</StatusLabel>;
  if (row.failed > 0) {
    return <StatusLabel tone="bad">{formatNumber(row.failed)} could not be deleted</StatusLabel>;
  }
  if (row.with_rest > 0) {
    return (
      <StatusLabel tone="warn">Something is left of {formatNumber(row.with_rest)}</StatusLabel>
    );
  }
  return <StatusLabel tone="good">Nothing is left</StatusLabel>;
}

function Certificate({ deletion }: { deletion: Deletion }) {
  const params = { path: { deletion_id: deletion.id }, query: { limit: SHOWN } };
  const items = useRequest(
    (signal) =>
      unwrap(engine.GET('/api/v1/security/retention/deletions/{deletion_id}', { params, signal })),
    [deletion.id],
  );
  const [problem, setProblem] = useState<Problem | null>(null);
  async function download() {
    setProblem(null);
    try {
      const path = '/api/v1/security/retention/deletions/{deletion_id}/certificate';
      const text = await unwrap(
        engine.GET(path, { params: { path: params.path }, parseAs: 'text' }),
      );
      save(`deletion-${deletion.id}.jsonl`, String(text));
    } catch (error) {
      setProblem(toProblem(error));
    }
  }
  const columns: Array<Column<Item>> = [
    { id: 'name', header: 'What', cell: (row) => row.name, minWidth: 12, grow: 2 },
    { id: 'kind', header: 'Data', cell: (row) => DATA_KINDS[row.kind], minWidth: 8 },
    { id: 'rule', header: 'By which rule', cell: ruleOf, minWidth: 12, grow: 2 },
    { id: 'left', header: 'What is left', cell: leftOf, minWidth: 12, grow: 2 },
  ];
  return (
    <div className="nx-stack">
      <KeyValueList
        items={[
          { label: 'Began', value: formatDateTime(deletion.started_at) },
          {
            label: 'Ended',
            value: deletion.finished_at ? formatDateTime(deletion.finished_at) : 'Not yet',
          },
          { label: 'Deleted', value: formatNumber(deletion.items) },
          { label: 'In backups', value: deletion.backups ?? 'It is written at the end.' },
          { label: 'SHA-256 of the file', value: <code>{deletion.digest ?? 'Not yet'}</code> },
        ]}
      />
      <p>
        The activity log has the same SHA-256. So whoever has the file can prove that nobody changed
        it.
      </p>
      {problem && <ErrorState problem={problem} compact />}
      <div className="nx-row">
        <Button
          blockedReason={deletion.finished_at ? null : 'The certificate is not finished yet.'}
          onClick={() => void download()}
        >
          Save the certificate
        </Button>
      </div>
      <Load state={items} loadingLabel="Loading what was deleted">
        {(found) => (
          <>
            <DataTable
              label="What this certificate names"
              layout="fit"
              rows={found}
              rowId={(row) => String(row.position)}
              columns={columns}
            />
            {found.length === SHOWN && (
              <p>This list shows the first {SHOWN}. The file has all of them.</p>
            )}
          </>
        )}
      </Load>
    </div>
  );
}

const ruleOf = (row: Item) => (row.decided ? `${row.rule} ${row.decided}` : row.rule);

function leftOf(row: Item) {
  if (row.state === 'failed') {
    return <StatusLabel tone="bad">Not deleted. {row.problem}</StatusLabel>;
  }
  if (row.state === 'deleting') return <StatusLabel tone="info">Not finished yet</StatusLabel>;
  return row.left.length > 0 ? row.left.join(' ') : 'Nothing';
}
