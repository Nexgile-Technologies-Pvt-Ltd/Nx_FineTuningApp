import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  Form,
  formatDateTime,
  formatNumber,
  Load,
  Notice,
  type Problem,
  SidePanel,
  StatusLabel,
  TextAreaField,
  toProblem,
  useCursorRows,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { asPage } from '../requests';
import { Segments } from '../Segments';
import { OneChunk, TYPED } from './OneChunk';
import { type Chunk, headingText, pagesText, rowPath } from './words';

type Edit = Schemas['ChunkEditInfo'];
type Pair = Schemas['ChunkPair'];

const KINDS: Record<Edit['kind'], string> = {
  split: 'Split',
  join: 'Joined',
  change: 'Text changed',
  drop: 'Not used',
};
const CONFLICTS = 20;

interface CardProps {
  projectId: string;
  /** Something changed, so the numbers and lists of the tab are not right any more. */
  onChanged: () => void;
}

/** What people changed, to take it back, and what they have to look at again. */
export function ChangesByHand(props: CardProps & { made: number; toSolve: number }) {
  const { projectId, made, toSolve, onChanged } = props;
  return (
    <Card title="Changes by hand">
      <p>
        They are kept when the documents are cut again. A change that does not fit the new text
        waits here for you.
      </p>
      {toSolve > 0 && <Conflicts projectId={projectId} count={toSolve} onChanged={onChanged} />}
      {made > 0 && <Made projectId={projectId} onChanged={onChanged} />}
    </Card>
  );
}

function undoing(projectId: string, edit: Edit) {
  return unwrap(
    engine.POST('/api/v1/curation/chunks/edits/{edit_id}/undo', {
      params: { path: { edit_id: edit.id } },
      body: { project_id: projectId },
    }),
  );
}

/** One thing at a time, with what went wrong. */
function useOne(onChanged: () => void) {
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  async function run(key: string, work: () => Promise<unknown>, words: string) {
    setBusy(key);
    setProblem(null);
    try {
      await work();
      announce(words);
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(null);
    }
  }
  return { busy, problem, run };
}

function Made({ projectId, onChanged }: CardProps) {
  const { busy, problem, run } = useOne(onChanged);
  const rows = useCursorRows<Edit>(
    ({ cursor, limit, signal }) =>
      asPage(
        unwrap(
          engine.GET('/api/v1/curation/chunks/edits', {
            params: {
              query: {
                project_id: projectId,
                state: 'applied',
                limit,
                ...(cursor ? { cursor } : {}),
              },
            },
            signal,
          }),
        ),
      ),
    [projectId],
    50,
  );
  const columns: Array<Column<Edit>> = [
    { id: 'kind', header: 'What', cell: (row) => KINDS[row.kind], minWidth: 9 },
    { id: 'document', header: 'Document', cell: (row) => row.document_name, minWidth: 12, grow: 2 },
    {
      id: 'before',
      header: 'Text before',
      cell: (row) => row.before.join(' '),
      minWidth: 12,
      grow: 4,
    },
    { id: 'by', header: 'By', cell: (row) => row.made_by, minWidth: 8 },
    { id: 'at', header: 'When', cell: (row) => formatDateTime(row.made_at), minWidth: 13 },
    {
      id: 'undo',
      header: 'Take back',
      cell: (row) => (
        <Button
          size="small"
          busy={busy === row.id}
          aria-label={`Undo: ${KINDS[row.kind]}, ${row.document_name}`}
          onClick={() => void run(row.id, () => undoing(projectId, row), 'The change is undone.')}
        >
          Undo
        </Button>
      ),
      minWidth: 8,
    },
  ];
  return (
    <>
      {problem && <ErrorState problem={problem} compact />}
      <DataTable label="Changes in use" columns={columns} rows={rows} rowId={(row) => row.id} />
    </>
  );
}

function Conflicts({ projectId, count, onChanged }: CardProps & { count: number }) {
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/curation/chunks/edits', {
          params: { query: { project_id: projectId, state: 'conflict', limit: CONFLICTS } },
          signal,
        }),
      ),
    [projectId, count],
  );
  return (
    <section className="nx-stack">
      <h3>Changes that do not fit the text of today</h3>
      <p>
        The document or the size of the chunks is different now. Until you decide, the new text is
        used as it is.
      </p>
      <Load state={state} loadingLabel="Loading the changes">
        {({ items }) => (
          <ul className="cur-plain" aria-label="Changes to decide">
            {items.map((row) => (
              <li key={row.id} className="cur-copy">
                <Conflict edit={row} projectId={projectId} onChanged={onChanged} />
              </li>
            ))}
          </ul>
        )}
      </Load>
      {count > CONFLICTS && (
        <p className="nx-hint">
          {`${formatNumber(count - CONFLICTS)} more appear when some of these are decided.`}
        </p>
      )}
    </section>
  );
}

function Conflict({ edit, projectId, onChanged }: CardProps & { edit: Edit }) {
  const { now, kind } = edit;
  const { busy, problem, run } = useOne(onChanged);
  const [typing, setTyping] = useState(false);
  const here = (text: string | null) =>
    unwrap(
      engine.POST('/api/v1/curation/chunks/edits/{edit_id}/use-here', {
        params: { path: { edit_id: edit.id } },
        body: { project_id: projectId, chunk_id: now?.id ?? '', text },
      }),
    );
  return (
    <>
      <div className="cur-copy-head">
        <strong>{edit.document_name}</strong>
        <StatusLabel tone="warn">{KINDS[kind]}</StatusLabel>
      </div>
      <p className="nx-hint">{`${edit.made_by}, ${formatDateTime(edit.made_at)}`}</p>
      {kind !== 'change' && (
        <>
          <h4>The text that it was made for</h4>
          <p className="cur-text">{edit.before.join('\n\n')}</p>
        </>
      )}
      {now === null ? (
        <Notice tone="info" title="The document has no text like it any more." />
      ) : (
        <>
          <h4>{`The most similar text of today, ${pagesText(now)}, ${headingText(now)}`}</h4>
          {kind === 'change' ? (
            <Segments
              segments={edit.against_now}
              one="Only in the document of today"
              two="Only in the changed text"
            />
          ) : (
            <p className="cur-text">{now.text.slice(now.repeated_chars)}</p>
          )}
        </>
      )}
      {problem && <ErrorState problem={problem} compact />}
      {typing ? (
        <UseHere
          text={edit.after[0] ?? ''}
          onCancel={() => setTyping(false)}
          onSave={async (text) => {
            await here(text);
            announce('The changed text is used here.');
            onChanged();
          }}
        />
      ) : (
        <div className="cur-put">
          {edit.fits_here && kind === 'change' && (
            <Button size="small" onClick={() => setTyping(true)}>
              Use the changed text here
            </Button>
          )}
          {edit.fits_here && kind === 'drop' && (
            <Button
              size="small"
              busy={busy === 'here'}
              onClick={() => void run('here', () => here(null), 'The new text is not used.')}
            >
              Do not use the new text either
            </Button>
          )}
          <Button
            size="small"
            busy={busy === 'undo'}
            onClick={() =>
              void run('undo', () => undoing(projectId, edit), 'The change is given up.')
            }
          >
            Give up the change
          </Button>
          {(kind === 'split' || kind === 'join') && (
            <span className="nx-hint">
              You can {kind === 'split' ? 'split' : 'join'} the new chunks in the list below.
            </span>
          )}
        </div>
      )}
    </>
  );
}

function UseHere(props: {
  text: string;
  onCancel: () => void;
  onSave: (text: string) => Promise<void>;
}) {
  const form = useForm({
    initial: { text: props.text },
    validate: ({ text }) => ({ text: text.trim() ? null : 'Type a text, or give up the change.' }),
    onSubmit: ({ text }) => props.onSave(text),
  });
  return (
    <Form form={form} submitLabel="Use this text" onCancel={props.onCancel}>
      <TextAreaField label="Text of the chunk" rows={8} hint={TYPED} {...form.field('text')} />
    </Form>
  );
}

/**
 * The training pairs made from a chunk that a person changed since. With `quiet`, it appears only
 * when there are some: a pair can also cite a change that was undone.
 */
export function PairsToCheck({ projectId, quiet }: { projectId: string; quiet: boolean }) {
  const [open, setOpen] = useState<{ id: string; title: string } | null>(null);
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/curation/chunks/pairs', {
          params: { query: { project_id: projectId } },
          signal,
        }),
      ),
    [projectId],
  );
  const { busy, problem, run } = useOne(() => state.reload());
  const columns: Array<Column<Pair>> = [
    {
      id: 'question',
      header: 'Question',
      cell: (row) => <Link to={rowPath(row)}>{row.question || 'Open the pair'}</Link>,
      minWidth: 14,
      grow: 3,
    },
    { id: 'answer', header: 'Answer', cell: (row) => row.answer, minWidth: 14, grow: 3 },
    {
      id: 'dataset',
      header: 'Dataset',
      cell: (row) => `${row.dataset_name}, version ${formatNumber(row.version_number)}`,
      minWidth: 10,
      grow: 2,
    },
    {
      id: 'chunk',
      header: 'Passage',
      cell: (row) => (
        <Button
          size="small"
          aria-label={`See what changed: ${row.question}`}
          onClick={() => setOpen({ id: row.chunk_id, title: row.question })}
        >
          See what changed
        </Button>
      ),
      minWidth: 10,
    },
    {
      id: 'right',
      header: 'Decision',
      cell: (row) => (
        <Button
          size="small"
          busy={busy === `${row.row_id} ${row.chunk_id}`}
          aria-label={`Still right: ${row.question}`}
          onClick={() =>
            void run(
              `${row.row_id} ${row.chunk_id}`,
              () =>
                unwrap(
                  engine.POST('/api/v1/curation/chunks/pairs/still-right', {
                    body: { project_id: projectId, row_id: row.row_id, chunk_id: row.chunk_id },
                  }),
                ),
              'The pair stays as it is.',
            )
          }
        >
          Still right
        </Button>
      ),
      minWidth: 7,
    },
  ];
  const nothing = state.status === 'ready' ? state.data.pairs.length === 0 : true;
  if (quiet && nothing && state.status !== 'error') return null;
  return (
    <Card title="Training pairs to look at again">
      <Load state={state} loadingLabel="Looking for pairs">
        {({ pairs, more }) =>
          pairs.length === 0 ? (
            <EmptyState title="No pair has to be looked at">
              No training pair cites a chunk that a person changed since.
            </EmptyState>
          ) : (
            <>
              <p>
                A person changed the chunk that these pairs cite. Correct the pair in its dataset,
                or say that it is still right.
              </p>
              {problem && <ErrorState problem={problem} compact />}
              <DataTable
                label="Pairs to look at again"
                columns={columns}
                rows={pairs}
                rowId={(row) => `${row.row_id} ${row.chunk_id}`}
              />
              {more && <p className="nx-hint">There are more. They appear when some are done.</p>}
            </>
          )
        }
      </Load>
      <SidePanel
        open={open !== null}
        title={open?.title ?? ''}
        size="large"
        onClose={() => setOpen(null)}
      >
        {open && (
          <OneChunk
            key={open.id}
            id={open.id}
            projectId={projectId}
            onOpen={(chunk: Chunk) => setOpen({ id: chunk.id, title: open.title })}
          />
        )}
      </SidePanel>
    </Card>
  );
}
