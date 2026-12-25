import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  ConfirmDialog,
  Dialog,
  Form,
  KeyValueList,
  Load,
  Notice,
  type Problem,
  SelectField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { documentsWords } from './GroupDecisions';
import {
  choiceOf,
  type FileGroup,
  groupWords,
  loadReaders,
  type Reader,
  type ReaderKind,
  type Readers,
  readersAddress,
} from './readers';
import { changeSource } from './requests';
import { SyncProblem } from './SyncProblem';

type Source = Schemas['SourceInfo'];

/** Which reader reads the files of a source, and what that means (SRC-11). */
export function ReadingCard({ source, onSaved }: { source: Source; onSaved: () => void }) {
  const [open, setOpen] = useState<'change' | 'again' | null>(null);
  const close = () => setOpen(null);
  const state = useRequest(loadReaders, []);
  const states = source.documents_by_state;
  const count = (states['ready'] ?? 0) + (states['needs_review'] ?? 0);
  return (
    <Card
      title="How files are read"
      actions={
        <>
          <Link to={readersAddress(source.project_id)}>About the readers</Link>
          {count > 0 && (
            <Button size="small" icon="refresh" onClick={() => setOpen('again')}>
              Read again
            </Button>
          )}
          {state.status === 'ready' && (
            <Button size="small" icon="edit" onClick={() => setOpen('change')}>
              Choose the readers
            </Button>
          )}
        </>
      }
    >
      <WaitsForReader source={source} onAsked={onSaved} />
      <Load state={state} loadingLabel="Loading the readers">
        {(known) => (
          <>
            <InUse source={source} known={known} />
            <Dialog open={open === 'change'} title={`Readers for “${source.name}”`} onClose={close}>
              <ReadersForm
                source={source}
                known={known}
                onCancel={close}
                onSaved={() => {
                  close();
                  onSaved();
                }}
              />
            </Dialog>
          </>
        )}
      </Load>
      <ConfirmDialog
        open={open === 'again'}
        title={`Read ${documentsWords(count)} again?`}
        confirmLabel="Read again"
        onClose={close}
        onConfirm={async () => {
          const { document_count: asked } = await unwrap(
            engine.POST('/api/v1/sources/connections/{source_id}/read-again', {
              params: { path: { source_id: source.id } },
            }),
          );
          announce(`${documentsWords(asked)} will be read again.`);
          onSaved();
        }}
      >
        <p>
          The app reads the documents of this source with the readers and languages that it has now.
          When a text comes out differently, the document gets a new version. Training pairs keep
          the version that they were made from.
        </p>
        <p>
          Corrections that a person made are put into the new text where it has the same words.
          Other documents with corrections wait for a person.
        </p>
      </ConfirmDialog>
    </Card>
  );
}

/** Nothing is wrong with the files, only nobody can read them now. */
function WaitsForReader({ source, onAsked }: { source: Source; onAsked: () => void }) {
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  const waits = source.reader_problem;
  if (!waits) return null;

  async function tryAgain() {
    setProblem(null);
    setBusy(true);
    try {
      await unwrap(
        engine.POST('/api/v1/sources/connections/{source_id}/read', {
          params: { path: { source_id: source.id } },
        }),
      );
      onAsked();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Notice
        tone="warn"
        title={waits.message}
        action={
          <Button busy={busy} onClick={() => void tryAgain()}>
            Try again
          </Button>
        }
      >
        {documentsWords(source.documents_by_state['stored'] ?? 0)} of this source wait to be read.{' '}
        {waits.next_step}
      </Notice>
      {problem && <SyncProblem problem={problem} />}
    </>
  );
}

function InUse({ source, known }: { source: Source; known: Readers }) {
  const choice = choiceOf(source, known);
  const used = [...new Set(choice.values())];
  return (
    <>
      <KeyValueList
        items={used.map((reader) => ({
          label: reader.label,
          value: groupWords(
            [...choice].filter(([, one]) => one === reader).map(([group]) => group),
            known,
          ),
        }))}
      />
      {used.map((reader) => (
        <AboutReader key={reader.kind} reader={reader} known={known} />
      ))}
    </>
  );
}

/** What a person has to know before files are read in this way. */
export function AboutReader({ reader, known }: { reader: Reader; known: Readers }) {
  return (
    <>
      {reader.not_ready && (
        <Notice tone="warn" title={`${reader.label}: ${reader.not_ready}`}>
          Files that need it are not read until then.
        </Notice>
      )}
      {!reader.works_offline && known.server && (
        <Notice tone="info" title="Whole documents leave this app.">
          Each file is sent to <strong dir="ltr">{known.server.address}</strong>.
        </Notice>
      )}
      {reader.stops_working.length > 0 && (
        <Notice tone="info" title={`What does not work with the ${reader.label}`}>
          <ul>
            {reader.stops_working.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </Notice>
      )}
    </>
  );
}

type Values = Record<FileGroup, ReaderKind>;

function ReadersForm(props: {
  source: Source;
  known: Readers;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const { source, known, onSaved, onCancel } = props;
  const choice = choiceOf(source, known);
  const form = useForm<Values>({
    initial: Object.fromEntries(
      known.groups.map(({ group }) => [group, choice.get(group)?.kind ?? known.usual]),
    ) as Values,
    onSubmit: async (values) => {
      await changeSource(source.id, {
        reading: { languages: source.reading.languages, readers: values },
      });
      onSaved();
    },
  });
  const chosen = known.readers.filter(({ kind }) => Object.values(form.values).includes(kind));
  const server = known.readers.find((reader) => !reader.works_offline);
  return (
    <Form form={form} submitLabel="Save the readers" onCancel={onCancel}>
      <p>
        The change counts for files that are read from now on. Documents that were read already stay
        as they are, until you choose “Read again”.
      </p>
      {known.groups.map(({ group, label }) => (
        <SelectField<ReaderKind>
          key={group}
          label={label}
          name={group}
          value={form.values[group]}
          onChange={(value) => form.set(group, value)}
          options={known.readers
            .filter(
              ({ kind, reads, is_ready }) =>
                // The usual one stays in the list, also when its add-on is missing.
                reads.includes(group) &&
                (is_ready || kind === known.usual || kind === form.values[group]),
            )
            .map((reader) => ({
              value: reader.kind,
              label: reader.is_ready ? reader.label : `${reader.label} (not ready)`,
            }))}
        />
      ))}
      {server && !server.is_ready && (
        <p>
          Your company can also run a server that reads documents.{' '}
          <Link to={readersAddress(source.project_id)}>Set it up</Link>
        </p>
      )}
      {chosen.map((reader) => (
        <AboutReader key={reader.kind} reader={reader} known={known} />
      ))}
    </Form>
  );
}
