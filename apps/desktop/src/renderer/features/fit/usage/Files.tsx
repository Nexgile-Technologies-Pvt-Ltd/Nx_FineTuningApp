/** Every file that was imported, with its report, and the way to take it back. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  formatDateTime,
  Load,
  Notice,
  type Problem,
  SidePanel,
  StatusLabel,
  TextField,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import { engine } from '../../../app/engine';
import { ReportView } from './ReportView';
import { STATES, type UsageImport, whole } from './text';

const COLUMNS: Array<Column<UsageImport>> = [
  { id: 'file', header: 'File', cell: (row) => row.file_name, minWidth: 14, grow: 3 },
  {
    id: 'state',
    header: 'State',
    minWidth: 9,
    cell: (row) => (
      <StatusLabel tone={STATES[row.state].tone}>{STATES[row.state].label}</StatusLabel>
    ),
  },
  {
    id: 'when',
    header: 'Imported',
    cell: (row) => formatDateTime(row.started_at),
    sortValue: (row) => row.started_at,
    minWidth: 11,
  },
  {
    id: 'lines',
    header: 'Lines counted',
    align: 'end',
    minWidth: 9,
    cell: (row) =>
      row.report ? `${whole(row.report.counted)} of ${whole(row.report.lines)}` : 'no data',
  },
];

export function Files({ projectId }: { projectId: string }) {
  const [openedId, setOpenedId] = useState<string | null>(null);
  const [removing, setRemoving] = useState<UsageImport | null>(null);
  const imports = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/fit/usage/imports', {
          params: { query: { project_id: projectId } },
          signal,
        }),
      ),
    [projectId],
  );
  const files = imports.status === 'ready' ? imports.data : [];
  const running = files.some((it) => it.state === 'running');
  useEffect(() => {
    if (!running || imports.status !== 'ready' || imports.refreshing) return;
    const timer = setTimeout(imports.reload, 2_000);
    return () => clearTimeout(timer);
  });
  const opened = files.find((it) => it.id === openedId) ?? null;

  return (
    <Load
      state={imports}
      loadingLabel="Loading the files"
      isEmpty={(data) => data.length === 0}
      whenEmpty={<EmptyState title="No file was imported yet" />}
    >
      {(data) => (
        <>
          <DataTable
            label="Imported files"
            columns={COLUMNS}
            rows={data}
            rowId={(row) => row.id}
            onOpenRow={(row) => setOpenedId(row.id)}
          />
          <SidePanel
            open={opened !== null}
            title={opened?.file_name ?? ''}
            onClose={() => setOpenedId(null)}
            footer={
              opened?.state === 'done' && (
                <Button variant="danger" onClick={() => setRemoving(opened)}>
                  Remove its numbers
                </Button>
              )
            }
          >
            {opened && (
              <div className="nx-stack">
                {opened.problem && (
                  <Notice tone="bad" title={opened.problem}>
                    {opened.next_step}
                  </Notice>
                )}
                {opened.state === 'removed' && (
                  <Notice tone="info" title="Its numbers were removed and no longer count." />
                )}
                {opened.state === 'replaced' && (
                  <Notice tone="info" title="A later import of the same file took its place." />
                )}
                {opened.report && <ReportView report={opened.report} />}
              </div>
            )}
          </SidePanel>
          {removing && (
            <RemoveFile
              file={removing}
              onClose={() => setRemoving(null)}
              onRemoved={() => {
                setRemoving(null);
                setOpenedId(null);
                if (imports.status === 'ready') imports.reload();
              }}
            />
          )}
        </>
      )}
    </Load>
  );
}

function RemoveFile(props: { file: UsageImport; onClose: () => void; onRemoved: () => void }) {
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function remove() {
    setBusy(true);
    try {
      await unwrap(
        engine.POST('/api/v1/fit/usage/imports/{import_id}/remove', {
          params: { path: { import_id: props.file.id } },
          body: { reason: reason.trim() },
        }),
      );
      props.onRemoved();
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(false);
    }
  }

  return (
    <Dialog
      open
      size="small"
      title={`Remove the numbers of “${props.file.file_name}”?`}
      onClose={props.onClose}
      footer={
        <>
          <Button onClick={props.onClose}>Keep them</Button>
          <Button
            variant="danger"
            busy={busy}
            blockedReason={reason.trim() ? null : 'Write the reason first.'}
            onClick={() => void remove()}
          >
            Remove its numbers
          </Button>
        </>
      }
    >
      <div className="nx-stack">
        <p>
          The ranking no longer counts this file. The import stays on the list, with your reason in
          the activity log. You can import the file again later.
        </p>
        <TextField
          label="Reason"
          hint="For example “Counted twice with the export of November”."
          value={reason}
          onChange={setReason}
        />
        {problem && <ErrorState problem={problem} compact />}
      </div>
    </Dialog>
  );
}
