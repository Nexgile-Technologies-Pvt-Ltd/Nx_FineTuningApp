/** Bring rows in from a file, and write a version as a file. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  EmptyState,
  ErrorState,
  FileDrop,
  formatBytes,
  formatDateTime,
  formatNumber,
  JobStatusLabel,
  KeyValueList,
  Load,
  Notice,
  Progress,
  SelectField,
  SidePanel,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { engine } from '../../app/engine';
import { JobLink } from '../../app/JobTray';
import { useLiveReload } from '../../app/live';
import {
  type ExportFormat,
  type Import,
  type ImportNote,
  page,
  type StoredFile,
  useAction,
  type Version,
  type VersionDetails,
} from './api';
import { saveFile, sendFile, systemChooser } from './files';
import { ImportForm } from './ImportForm';
import { FORMATS, versionName } from './labels';

const isActive = (item: Import) => ['queued', 'running', 'paused'].includes(item.state);

const NOTES = 50;

/** A list and not a table, because the reason is a sentence that has to be read whole. */
function Notes({ item }: { item: Import }) {
  const [older, setOlder] = useState<readonly ImportNote[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const next = useRequest(
    (signal) =>
      page<ImportNote>(
        engine.GET('/api/v1/datasets/imports/{import_id}/notes', {
          params: { path: { import_id: item.id }, query: { cursor, limit: NOTES } },
          signal,
        }),
      ),
    [item.id, cursor],
  );
  return (
    <div className="nx-stack">
      <NoteList notes={older} />
      <Load state={next} loadingLabel="Loading the notes">
        {({ items, nextCursor }) => (
          <>
            <NoteList notes={items} />
            {nextCursor && (
              <Button
                onClick={() => {
                  setOlder([...older, ...items]);
                  setCursor(nextCursor);
                }}
              >
                Show more notes
              </Button>
            )}
          </>
        )}
      </Load>
    </div>
  );
}

function NoteList({ notes }: { notes: readonly ImportNote[] }) {
  if (notes.length === 0) return null;
  return (
    <ul className="ds-trail">
      {notes.map((note) => (
        <li key={note.number}>
          <div className="nx-row">
            {note.skipped ? (
              <StatusLabel tone="bad">Left out</StatusLabel>
            ) : (
              <StatusLabel tone="warn">Came in changed</StatusLabel>
            )}
            <strong>Line {formatNumber(note.place)}</strong>
          </div>
          <p>{note.reason}</p>
          {note.excerpt && (
            <p className="ds-text ds-quote" dir="auto">
              {note.excerpt}
            </p>
          )}
        </li>
      ))}
    </ul>
  );
}

function ImportCard({ item }: { item: Import }) {
  const [open, setOpen] = useState(false);
  const ignored = Object.entries(item.ignored).map(
    ([name, count]) => `${name} (${formatNumber(count)})`,
  );
  return (
    <li className="nx-stack ds-run">
      <div className="nx-row">
        <JobStatusLabel state={item.state} />
        <strong>{item.file.name}</strong>
        <span>
          {formatBytes(item.file.size)}, {formatDateTime(item.created_at)}, {item.created_by}
        </span>
      </div>
      {isActive(item) && (
        <Progress
          label="Read so far"
          value={item.percent / 100}
          detail={`${formatNumber(item.read)} records`}
        />
      )}
      {item.reason && (
        <Notice tone="bad" title={item.reason}>
          {item.next_step}
        </Notice>
      )}
      <KeyValueList
        items={[
          { label: 'Records read', value: formatNumber(item.read) },
          { label: 'Rows added', value: formatNumber(item.added) },
          { label: 'Left out', value: formatNumber(item.skipped) },
          { label: 'Came in changed', value: formatNumber(item.noted) },
          { label: 'Allowed by', value: item.settings.licence },
          ...(ignored.length > 0
            ? [{ label: 'Fields that stayed behind', value: ignored.join(', ') }]
            : []),
        ]}
      />
      <div className="nx-row">
        {item.skipped + item.noted > 0 && (
          <Button onClick={() => setOpen(true)}>Show the notes</Button>
        )}
        {isActive(item) && <JobLink id={item.job_id}>Pause or cancel</JobLink>}
      </div>
      <SidePanel open={open} title="Notes of the import" onClose={() => setOpen(false)}>
        <Notes item={item} />
      </SidePanel>
    </li>
  );
}

function Imports({ versionId, onEnded }: { versionId: string; onEnded: () => void }) {
  const imports = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/imports', {
          params: { path: { version_id: versionId } },
          signal,
        }),
      ),
    [versionId],
  );
  useLiveReload(['jobs'], imports.reload);
  const active = imports.status === 'ready' && imports.data.some(isActive);
  const was = useRef(false);
  useEffect(() => {
    if (was.current && !active) {
      announce('The import has ended.');
      onEnded();
    }
    was.current = active;
  }, [active, onEnded]);
  return (
    <Load
      state={imports}
      loadingLabel="Loading the imports"
      isEmpty={(all) => all.length === 0}
      whenEmpty={<EmptyState title="No file was imported into this version" />}
    >
      {(all) => (
        <ul className="ds-trail" aria-label="Imported files">
          {all.map((item) => (
            <ImportCard key={item.id} item={item} />
          ))}
        </ul>
      )}
    </Load>
  );
}

function ChooseFile(props: { versionId: string; onStored: (file: StoredFile) => void }) {
  const { versionId, onStored } = props;
  const action = useAction();
  const choose = systemChooser(versionId);
  const store = (send: () => Promise<StoredFile>) =>
    void action.run(async () => onStored(await send()));
  return (
    <>
      <FileDrop
        label="File with questions and answers"
        multiple={false}
        blockedReason={action.busy ? 'Wait until the file has arrived.' : null}
        onFiles={([file]) => file && store(() => sendFile(file, versionId))}
        {...(choose && {
          onChoose: () =>
            void choose().then((send) => {
              if (send) store(send);
            }),
        })}
      >
        <span className="nx-hint">
          JSON, JSON Lines, CSV or Parquet, for example a training file that was saved from OpenAI.
          You see its first records before anything comes in.
        </span>
      </FileDrop>
      {action.busy && <Progress label="Adding the file" value={null} />}
      {action.problem && <ErrorState problem={action.problem} compact />}
    </>
  );
}

function Export({ version }: { version: Version }) {
  const preference = version.kinds.length === 1 && version.kinds[0] === 'preference';
  const [format, setFormat] = useState<ExportFormat>(preference ? 'preference' : 'chat');
  const action = useAction();
  return (
    <>
      <SelectField
        label="Format"
        hint="Only the two formats with everything keep the passages, the checks and the writers of the rows."
        value={format}
        onChange={setFormat}
        options={Object.entries(FORMATS).map(([value, label]) => ({
          value: value as ExportFormat,
          label,
        }))}
      />
      {action.problem && <ErrorState problem={action.problem} compact />}
      <div className="nx-row">
        <Button
          icon="download"
          busy={action.busy}
          blockedReason={version.row_count === 0 ? 'This version has no rows.' : null}
          onClick={() =>
            void action.run(async () => {
              const file = await unwrap(
                engine.POST('/api/v1/datasets/versions/{version_id}/package', {
                  params: { path: { version_id: version.id } },
                  body: { format },
                }),
              );
              if (await saveFile(file, version.project_id)) announce(`${file.name} is saved.`);
            })
          }
        >
          Save as a ZIP file
        </Button>
      </div>
      <p>
        It holds one file for each part of the split, and a description of {versionName(version)}{' '}
        with its digest, its sources and their licences.
      </p>
    </>
  );
}

export function FilesTab(props: { details: VersionDetails; onChanged: () => void }) {
  const { version } = props.details;
  const [file, setFile] = useState<StoredFile | null>(null);
  const [started, setStarted] = useState(0);
  return (
    <div className="nx-stack">
      <Card title="Import a file">
        <div className="nx-stack">
          {version.state !== 'draft' ? (
            <Notice tone="info">
              This version is frozen. Start a new draft from it to import a file.
            </Notice>
          ) : file ? (
            <ImportForm
              key={file.digest}
              version={version}
              file={file}
              onCancel={() => setFile(null)}
              onStarted={() => {
                setFile(null);
                setStarted((old) => old + 1);
              }}
            />
          ) : (
            <ChooseFile versionId={version.id} onStored={setFile} />
          )}
        </div>
      </Card>
      <Card title="Imported files">
        <Imports key={started} versionId={version.id} onEnded={props.onChanged} />
      </Card>
      <Card title="Export this version">
        <div className="nx-stack">
          <Export version={version} />
        </div>
      </Card>
    </div>
  );
}
