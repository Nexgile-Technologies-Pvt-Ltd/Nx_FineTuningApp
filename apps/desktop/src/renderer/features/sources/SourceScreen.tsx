import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  PlaceLabel,
  plural,
  type Problem,
  SelectField,
  SidePanel,
  toProblem,
  Toolbar,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useCallback, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { AccountSignIn } from './AccountSignIn';
import { AllowAddresses } from './AllowAddresses';
import { HeldNotice, HoldingCard } from './HoldingCard';
import { LanguagesForm } from './Languages';
import { ManyMissing } from './ManyMissing';
import { ReadingCard } from './ReadingCard';
import { asPage, changeSource, startSync } from './requests';
import { ScheduleCard } from './Schedule';
import { RemoteForm } from './RemoteForm';
import { accountOf, placeOf, remoteKind } from './remote';
import { SharingCard } from './SharingCard';
import { SyncProblem } from './SyncProblem';
import { FolderForm } from './SourceForm';
import { isSyncing, useSyncWatch } from './useSyncWatch';
import {
  DOCUMENT_STATES,
  EntryKindLabel,
  REPORT_KINDS,
  SyncStateLabel,
  summary,
  triggerWords,
} from './words';

type Source = Schemas['SourceInfo'];
type SyncReport = Schemas['SyncReport'];
type SyncEntry = Schemas['SyncEntry'];

export function SourceScreen({ params }: ScreenProps) {
  const sourceId = params['sourceId'] ?? '';
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/connections/{source_id}', {
          params: { path: { source_id: sourceId } },
          signal,
        }),
      ),
    [sourceId],
  );
  const reloadNow = state.status === 'loading' ? undefined : state.reload;
  const reload = useCallback(() => reloadNow?.(), [reloadNow]);
  return (
    <Load state={state} loadingLabel="Loading the source">
      {(source) => <SourceDetails source={source} reload={reload} />}
    </Load>
  );
}

function SourceDetails({ source, reload }: { source: Source; reload: () => void }) {
  const navigate = useNavigate();
  const [changing, setChanging] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [open, setOpen] = useState<SyncReport | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  useSyncWatch([source], reload);
  const running = isSyncing(source);
  const canSync = source.kind !== 'uploads';
  const remote = remoteKind(source.kind);
  const account = accountOf(source);
  const Change = canSync ? FolderForm : LanguagesForm;
  const project = `project=${encodeURIComponent(source.project_id)}`;

  const changes = {
    projectId: source.project_id,
    source,
    onCancel: () => setChanging(false),
    onSaved: () => {
      setChanging(false);
      reload();
    },
  };

  async function sync(acceptGone?: number) {
    setProblem(null);
    try {
      await startSync(source.id, acceptGone);
      reload();
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  return (
    <div className="nx-stack">
      <PageHeader
        title={source.name}
        trail={<Link to={`/sources?${project}`}>Sources</Link>}
        actions={
          <>
            {canSync && (
              <Button icon="trash" onClick={() => setRemoving(true)}>
                Disconnect
              </Button>
            )}
            <Button icon="edit" onClick={() => setChanging(true)}>
              Change
            </Button>
            {canSync && (
              <Button variant="primary" icon="refresh" busy={running} onClick={() => void sync()}>
                Sync now
              </Button>
            )}
          </>
        }
      />
      {problem && <SyncProblem problem={problem} />}
      <OnlineOnly
        source={source}
        onDownload={async () => {
          try {
            await changeSource(source.id, {
              settings: { ...source.settings, download_online_files: true },
            });
          } catch (error) {
            setProblem(toProblem(error));
            return;
          }
          await sync();
        }}
      />
      <AllowAddresses source={source} onAllowed={reload} />
      {account && <AccountSignIn sourceId={source.id} account={account} />}
      {source.question && <ManyMissing question={source.question} busy={running} onSync={sync} />}
      <HeldNotice source={source} />
      <Card
        title="Documents"
        actions={
          <>
            {remote && (
              <Link to={`/sources/connections/${source.id}/place?${project}`}>
                Choose the place
              </Link>
            )}
            {canSync && (
              <Link to={`/sources/connections/${source.id}/scope?${project}`}>
                Choose the files
              </Link>
            )}
            <Link to={`/sources/documents?${project}&source=${source.id}`}>Show the documents</Link>
          </>
        }
      >
        <KeyValueList
          items={[
            { label: 'Kind', value: source.kind_label },
            { label: 'Where', value: <PlaceLabel local={source.is_local} /> },
            ...(!remote && 'folder' in source.settings
              ? [{ label: 'Folder', value: String(source.settings['folder']) }]
              : []),
            ...(remote
              ? [
                  {
                    label: 'Place',
                    value: placeOf(source) ?? 'Not chosen yet',
                  },
                  {
                    label: 'Connects to',
                    value: source.addresses.map(({ name }) => name).join(', '),
                  },
                ]
              : []),
            ...Object.entries(DOCUMENT_STATES).flatMap(([name, { words }]) => {
              const count = source.documents_by_state[name] ?? 0;
              return count > 0 || name === 'ready'
                ? [{ label: words, value: formatNumber(count) }]
                : [];
            }),
          ]}
        />
      </Card>
      <ReadingCard source={source} onSaved={reload} />
      <SharingCard source={source} onSaved={reload} />
      {canSync && <ScheduleCard source={source} onSaved={reload} />}
      {canSync && <HoldingCard source={source} />}
      <Reports source={source} running={running} onOpen={setOpen} />
      <SidePanel
        open={open !== null}
        size="large"
        title={open ? `Sync of ${formatDateTime(open.started_at)}` : ''}
        onClose={() => setOpen(null)}
      >
        {open && <Report sync={open} />}
      </SidePanel>
      <Dialog open={changing} title={`Change “${source.name}”`} onClose={() => setChanging(false)}>
        {remote ? <RemoteForm kind={remote} {...changes} /> : <Change {...changes} />}
      </Dialog>
      <ConfirmDialog
        open={removing}
        title={`Disconnect “${source.name}”?`}
        confirmLabel="Disconnect"
        danger
        onClose={() => setRemoving(false)}
        onConfirm={async () => {
          await unwrap(
            engine.DELETE('/api/v1/sources/connections/{source_id}', {
              params: { path: { source_id: source.id } },
            }),
          );
          void navigate(`/sources?${project}`);
        }}
      >
        <p>
          The app stops looking for new files there. The files at the source stay as they are.
          Documents that the app has already stored stay as well, because datasets point to them.
          They are not used for new datasets.
        </p>
      </ConfirmDialog>
    </div>
  );
}

/** The app never downloads files from OneDrive or iCloud without asking. */
function OnlineOnly(props: { source: Source; onDownload: () => Promise<void> }) {
  const { source } = props;
  const skipped = source.last_sync?.counts['skipped_by_reason'] as
    | Record<string, number>
    | undefined;
  const count = skipped?.['online_only'] ?? 0;
  if (count === 0 || source.settings['download_online_files'] === true) return null;
  return (
    <Notice
      tone="warn"
      title={`${plural(count, 'file is', 'files are')} only in OneDrive or iCloud, not on this computer.`}
      action={<Button onClick={() => void props.onDownload()}>Download and read them</Button>}
    >
      The app left them out. To read them, it has to download them. That uses disk space and your
      connection.
    </Notice>
  );
}

function Reports(props: {
  source: Source;
  running: boolean;
  onOpen: (report: SyncReport) => void;
}) {
  const { source, running, onOpen } = props;
  const rows = useCursorRows<SyncReport>(
    ({ cursor, limit, signal }) =>
      asPage(
        unwrap(
          engine.GET('/api/v1/sources/connections/{source_id}/syncs', {
            params: {
              path: { source_id: source.id },
              query: { limit, ...(cursor ? { cursor } : {}) },
            },
            signal,
          }),
        ),
      ),
    // A new report, and the end of a running one, load the list again.
    [source.id, source.last_sync?.id, running],
  );
  const columns: Array<Column<SyncReport>> = [
    {
      id: 'started',
      header: 'Started',
      cell: (row) => formatDateTime(row.started_at),
      minWidth: 12,
    },
    { id: 'state', header: 'State', cell: (row) => <SyncStateLabel state={row.state} /> },
    { id: 'trigger', header: 'Why', cell: (row) => triggerWords(row.trigger) },
    {
      id: 'result',
      header: 'Result',
      cell: (row) => row.error ?? summary(row),
      minWidth: 20,
      grow: 4,
    },
  ];
  return (
    <Card title="Reports">
      <DataTable
        label="Reports"
        columns={columns}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={onOpen}
        maxHeight="20rem"
        whenEmpty={
          <EmptyState title="No reports yet">
            After each sync, a report says what was added, changed and skipped, and why.
          </EmptyState>
        }
      />
    </Card>
  );
}

function Report({ sync }: { sync: SyncReport }) {
  const [kind, setKind] = useState('all');
  const rows = useCursorRows<SyncEntry>(
    ({ cursor, limit, signal }) =>
      asPage(
        unwrap(
          engine.GET('/api/v1/sources/syncs/{sync_id}/entries', {
            params: {
              path: { sync_id: sync.id },
              query: { limit, ...(cursor ? { cursor } : {}), ...(kind === 'all' ? {} : { kind }) },
            },
            signal,
          }),
        ),
      ),
    [sync.id, kind],
  );
  const columns: Array<Column<SyncEntry>> = [
    { id: 'kind', header: 'What', cell: (row) => <EntryKindLabel kind={row.kind} />, minWidth: 8 },
    {
      id: 'path',
      header: 'File',
      cell: (row) => <span title={row.path}>{row.path}</span>,
      minWidth: 14,
      grow: 3,
    },
    { id: 'why', header: 'Why', cell: (row) => <Why entry={row} />, minWidth: 16, grow: 3 },
  ];
  const [chosen, setChosen] = useState<SyncEntry | null>(null);
  return (
    <div className="nx-stack">
      <div>
        <SyncStateLabel state={sync.state} />
      </div>
      {sync.error ? (
        <Notice tone="bad" title={sync.error}>
          {sync.error_next_step}
        </Notice>
      ) : (
        <p>{summary(sync)}</p>
      )}
      <Toolbar label="Filters">
        <SelectField
          label="Show"
          value={kind}
          onChange={setKind}
          options={[
            { value: 'all', label: 'Everything that changed or was skipped' },
            ...REPORT_KINDS.map(({ kind: value, words }) => ({ value, label: words })),
          ]}
        />
      </Toolbar>
      <DataTable
        label="Files"
        columns={columns}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={setChosen}
        whenEmpty={<EmptyState title="No file in this group" />}
      />
      {chosen && (
        <Card title={chosen.path}>
          <KeyValueList
            items={[
              { label: 'What', value: <EntryKindLabel kind={chosen.kind} /> },
              ...(chosen.previous_path ? [{ label: 'Before', value: chosen.previous_path }] : []),
              ...(chosen.message ? [{ label: 'Why', value: chosen.message }] : []),
              ...(chosen.next_step ? [{ label: 'Next step', value: chosen.next_step }] : []),
            ]}
          />
        </Card>
      )}
    </div>
  );
}

function Why({ entry }: { entry: SyncEntry }) {
  if (entry.message) return <span title={entry.next_step ?? undefined}>{entry.message}</span>;
  if (entry.previous_path) return <span>Was {entry.previous_path}</span>;
  return null;
}
