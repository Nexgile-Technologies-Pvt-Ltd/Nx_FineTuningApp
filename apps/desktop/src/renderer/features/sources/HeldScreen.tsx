import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  formatBytes,
  formatDateTime,
  formatNumber,
  formatShare,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  type Problem,
  SidePanel,
  StatusLabel,
  Tabs,
  toProblem,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useRef, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { saveFile } from '../../app/save-file';
import { documentsWords } from './GroupDecisions';
import { HeldDecision } from './HeldDecision';
import {
  type Batch,
  comparison,
  type Held,
  hasReason,
  openInBrowser,
  peopleWords,
  typesWords,
} from './held';
import { FirstPicture } from './PagePicture';
import { NoProject, projectOf } from './project';
import { asPage } from './requests';

type Overview = Schemas['HeldOverview'];

/** Changes that are unusual for their source, until a person has decided (SRC-10). */
export function HeldScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  return projectId ? <HeldBack key={projectId} projectId={projectId} /> : <NoProject />;
}

function HeldBack({ projectId }: { projectId: string }) {
  const [tab, setTab] = useState<'waiting' | 'decided'>('waiting');
  const [message, setMessage] = useState<string | null>(null);
  const [open, setOpen] = useState<Held | null>(null);
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/held', {
          params: { query: { project_id: projectId } },
          signal,
        }),
      ),
    [projectId],
  );

  function onDone(words: string) {
    setMessage(words);
    setOpen(null);
    state.reload();
  }

  return (
    <div className="nx-stack">
      <PageHeader title="Held back">
        These changes are unusual for their source, so nothing uses them until you decide. Bad
        documents that somebody planted look like this, and so does a yearly update of many files.
      </PageHeader>
      {message && (
        <Notice
          tone="good"
          title={message}
          action={
            <Button size="small" onClick={() => setMessage(null)}>
              Close
            </Button>
          }
        />
      )}
      <Load state={state} loadingLabel="Counting what is held back">
        {(overview) => (
          <Tabs
            label="Held back"
            tabs={[
              { id: 'waiting', label: 'Waiting', note: formatNumber(overview.waiting) },
              { id: 'decided', label: 'Decided' },
            ]}
            active={tab}
            onChange={setTab}
          >
            {tab === 'waiting' ? (
              <Batches overview={overview} projectId={projectId} onOpen={setOpen} onDone={onDone} />
            ) : (
              <Rows
                label="Decided"
                projectId={projectId}
                overview={overview}
                onOpen={setOpen}
                onDone={onDone}
              />
            )}
            <SidePanel
              open={open !== null}
              size="large"
              title={open?.name ?? ''}
              onClose={() => setOpen(null)}
            >
              {open && (
                <Details
                  key={open.id}
                  held={open}
                  projectId={projectId}
                  asOf={overview.as_of}
                  onDone={onDone}
                />
              )}
            </SidePanel>
          </Tabs>
        )}
      </Load>
    </div>
  );
}

function Batches(props: {
  overview: Overview;
  projectId: string;
  onOpen: (held: Held) => void;
  onDone: (message: string) => void;
}) {
  const { overview, projectId, onOpen, onDone } = props;
  const { batches } = overview;
  const [chosen, setChosen] = useState<string | null>(null);
  const shown = batches.some((batch) => batch.sync_id === chosen) ? chosen : batches[0]?.sync_id;
  if (batches.length === 0) {
    return (
      <EmptyState
        title="Nothing is held back"
        action={<Link to={`/sources?project=${encodeURIComponent(projectId)}`}>All sources</Link>}
      >
        The app compares each sync with what is normal at its source. What is unusual waits here.
        Each source has its own limits.
      </EmptyState>
    );
  }
  return (
    <div className="nx-stack">
      {batches.map((batch) => (
        <Card
          key={batch.sync_id}
          title={`${documentsWords(batch.waiting)} of “${batch.source_name}”`}
          actions={
            <HeldDecision
              projectId={projectId}
              syncId={batch.sync_id}
              heldIds={[]}
              count={batch.waiting}
              which={`of “${batch.source_name}”`}
              hasNewPeople={batch.people.some(({ name, is_approved }) => name && !is_approved)}
              hasNewTypes={batch.types.some(({ is_known }) => !is_known)}
              asOf={overview.as_of}
              onDone={onDone}
            />
          }
        >
          <Why batch={batch} />
          {batch.sync_id === shown ? (
            <Rows
              label={`Held back in “${batch.source_name}”`}
              projectId={projectId}
              overview={overview}
              batch={batch}
              onOpen={onOpen}
              onDone={onDone}
            />
          ) : (
            <Button size="small" onClick={() => setChosen(batch.sync_id)}>
              Show the documents
            </Button>
          )}
        </Card>
      ))}
    </div>
  );
}

/** Why this batch waits, and what a normal day looks like at its source. */
function Why({ batch }: { batch: Batch }) {
  const { activity, reasons, replaces, waiting } = batch;
  return (
    <>
      <ul>
        {reasons.map(({ code, title, count }) => (
          <li key={code}>
            {title}: {documentsWords(count)}
          </li>
        ))}
      </ul>
      <KeyValueList
        items={[
          { label: 'Sync', value: formatDateTime(batch.started_at) },
          ...(activity ? comparison(activity) : []),
          { label: 'Changed by', value: peopleWords(batch) },
          { label: 'Types', value: typesWords(batch.types) },
          ...(replaces > 0
            ? [
                {
                  label: 'Already in the app',
                  value: `${formatNumber(replaces)} of ${formatNumber(waiting)}. Their earlier version stays in use`,
                },
              ]
            : []),
        ]}
      />
    </>
  );
}

const NAME: Column<Held> = {
  id: 'name',
  header: 'Document',
  cell: (row) => <span title={row.path}>{row.name}</span>,
  minWidth: 12,
  grow: 2,
};
const REASONS: Column<Held> = {
  id: 'reasons',
  header: 'Why it waits',
  cell: (row) => {
    const words = row.reasons.map(({ title }) => title).join('. ');
    return <span title={words}>{words}</span>;
  },
  minWidth: 14,
  grow: 3,
};
const PERSON: Column<Held> = {
  id: 'person',
  header: 'Changed by',
  cell: (row) => row.changed_by ?? 'Not known',
  minWidth: 9,
};
const WAITING: Array<Column<Held>> = [
  NAME,
  REASONS,
  PERSON,
  {
    id: 'kind',
    header: 'What it is',
    cell: (row) => (row.previous_version ? 'New version' : 'New document'),
    minWidth: 9,
  },
];
const DECIDED: Array<Column<Held>> = [
  NAME,
  { id: 'state', header: 'Decision', cell: (row) => <Decision held={row} />, minWidth: 9 },
  {
    id: 'reason',
    header: 'Reason',
    cell: (row) => <span title={row.decision_reason ?? undefined}>{row.decision_reason}</span>,
    minWidth: 12,
    grow: 3,
  },
  { id: 'by', header: 'Decided by', cell: (row) => row.decided_by, minWidth: 9 },
  { id: 'at', header: 'When', cell: (row) => formatDateTime(row.decided_at), minWidth: 11 },
];

function Decision({ held }: { held: Held }) {
  if (held.state === 'released') return <StatusLabel tone="good">Released</StatusLabel>;
  if (held.state === 'rejected') {
    return (
      <StatusLabel tone="quiet" icon="stateOff">
        Rejected
      </StatusLabel>
    );
  }
  return (
    <StatusLabel tone="warn" icon="statePaused">
      Held back
    </StatusLabel>
  );
}

/** The documents of one batch, or without one everything that was decided. */
function Rows(props: {
  label: string;
  projectId: string;
  overview: Overview;
  batch?: Batch;
  onOpen: (held: Held) => void;
  onDone: (message: string) => void;
}) {
  const { label, projectId, overview, batch, onOpen, onDone } = props;
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  // The rows are as old as their first page.
  const seenAt = useRef(overview.as_of);
  const rows = useCursorRows<Held>(
    ({ cursor, limit, signal }) => {
      if (!cursor) seenAt.current = overview.as_of;
      return asPage(
        unwrap(
          engine.GET('/api/v1/sources/held/documents', {
            params: {
              query: {
                project_id: projectId,
                limit,
                decided: !batch,
                ...(cursor ? { cursor } : {}),
                ...(batch ? { sync_id: batch.sync_id } : {}),
              },
            },
            signal,
          }),
        ),
      );
    },
    [projectId, batch?.sync_id, overview.as_of],
  );
  if (!batch) {
    return (
      <DataTable
        label={label}
        columns={DECIDED}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={onOpen}
        whenEmpty={
          <EmptyState title="Nothing was decided yet">
            What people release or reject stays in this list, with the reason.
          </EmptyState>
        }
      />
    );
  }
  const chosen = Array.from({ length: rows.count }, (_, index) => rows.at(index)).filter(
    (row): row is Held => row !== undefined && selected.has(row.id),
  );
  return (
    <DataTable
      label={label}
      columns={WAITING}
      rows={rows}
      rowId={(row) => row.id}
      onOpenRow={onOpen}
      selected={selected}
      onSelectedChange={setSelected}
      maxHeight="24rem"
      selectionActions={
        chosen.length > 0 && (
          <HeldDecision
            projectId={projectId}
            syncId={batch.sync_id}
            heldIds={chosen.map((row) => row.id)}
            count={chosen.length}
            which="that you chose"
            hasNewPeople={chosen.some((row) => hasReason(row, 'unknown_author'))}
            hasNewTypes={chosen.some((row) => hasReason(row, 'new_type'))}
            asOf={seenAt.current}
            onDone={(message) => {
              setSelected(new Set());
              onDone(message);
            }}
          />
        )
      }
      whenEmpty={<EmptyState title="Nothing waits here any more" />}
    />
  );
}

/** One document, with what a person needs to judge it. The app does not open the file itself. */
function Details(props: {
  held: Held;
  projectId: string;
  asOf: string;
  onDone: (message: string) => void;
}) {
  const { held, projectId, asOf, onDone } = props;
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const project = `project=${encodeURIComponent(projectId)}`;
  const address = (version: number) =>
    `/sources/documents/${held.document_id}?${project}&version=${version}`;

  async function save() {
    setSaving(true);
    setProblem(null);
    try {
      const file = await unwrap(
        engine.GET('/api/v1/sources/documents/{document_id}/original', {
          params: { path: { document_id: held.document_id }, query: { version: held.version } },
          parseAs: 'blob',
        }),
      );
      await saveFile(held.name, file as Blob);
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="nx-stack">
      <div>
        <Decision held={held} />
      </div>
      <ul>
        {held.reasons.map(({ code, message }) => (
          <li key={code}>{message}</li>
        ))}
      </ul>
      {held.can_decide && (
        <HeldDecision
          projectId={projectId}
          syncId={held.sync_id}
          heldIds={[held.id]}
          count={1}
          which={`“${held.name}”`}
          hasNewPeople={hasReason(held, 'unknown_author')}
          hasNewTypes={hasReason(held, 'new_type')}
          asOf={asOf}
          onDone={onDone}
        />
      )}
      <KeyValueList
        items={[
          { label: 'Path', value: held.path },
          { label: 'Type', value: `${held.type_label}, ${formatBytes(held.size_bytes)}` },
          { label: 'Changed by', value: held.changed_by ?? 'The source does not say' },
          {
            label: 'Changed at the source',
            value: held.modified_at ? formatDateTime(held.modified_at) : 'Not known',
          },
          { label: 'Held back', value: formatDateTime(held.held_at) },
          ...(held.previous_version
            ? [
                {
                  label: 'Stays in use',
                  value: (
                    <Link to={address(held.previous_version)}>Version {held.previous_version}</Link>
                  ),
                },
              ]
            : []),
          ...(held.share_left === null
            ? []
            : [{ label: 'Earlier text that is left', value: formatShare(held.share_left) }]),
          ...(held.decided_at && held.decision_reason
            ? [
                {
                  label: 'Decided',
                  value: `${formatDateTime(held.decided_at)}, ${held.decided_by}: ${held.decision_reason}`,
                },
              ]
            : []),
        ]}
      />
      <div className="nx-row">
        {held.has_text && <Link to={address(held.version)}>Read the text of this version</Link>}
        {held.url && (
          <Button size="small" onClick={() => openInBrowser(held.url ?? '')}>
            Open it at the source
          </Button>
        )}
        <Button size="small" icon="download" busy={saving} onClick={() => void save()}>
          Save the file to look at it
        </Button>
      </div>
      {problem && <ErrorState problem={problem} compact />}
      <FirstPicture documentId={held.document_id} version={held.version} name={held.name} />
    </div>
  );
}
