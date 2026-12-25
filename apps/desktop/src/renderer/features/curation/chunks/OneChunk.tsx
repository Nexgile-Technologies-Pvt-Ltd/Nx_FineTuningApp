import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  ErrorState,
  Form,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  type Problem,
  RadioField,
  TextAreaField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { Segments } from '../Segments';
import { type Chunk, ChunkFlags, ChunkText, headingText, pagesText, rowPath } from './words';

type Details = Schemas['ChunkDetails'];

const DONE: Record<Schemas['ChunkEditKind'], string> = {
  split: 'Split',
  join: 'Joined',
  change: 'Text changed',
  drop: 'Not used',
};

interface Props {
  id: string;
  projectId: string;
  /** What to show instead: the chunk that a change made, or nothing after it was dropped.
   * Without this, the chunk can only be read. */
  onChanged?: ((next: Chunk | null) => void) | undefined;
  onOpen: (chunk: Chunk) => void;
}

/** A chunk at its place in the document, what a person changed, and what a person can do. */
export function OneChunk({ id, projectId, onChanged, onOpen }: Props) {
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/curation/chunks/items/{chunk_id}', {
          params: { path: { chunk_id: id } },
          signal,
        }),
      ),
    [id],
  );
  return (
    <Load state={state} loadingLabel="Loading the chunk">
      {(details) => (
        <div className="cur-one-chunk">
          <NotInUse details={details} onOpen={onOpen} />
          {details.chunk.flags.length > 0 && (
            <div className="cur-put">
              <ChunkFlags chunk={details.chunk} />
            </div>
          )}
          <Facts details={details} />
          {details.may_change && onChanged && (
            <Changes projectId={projectId} details={details} onChanged={onChanged} />
          )}
          <InTheDocument details={details} />
          {details.by_hand && <ByHand chunk={details.chunk} byHand={details.by_hand} />}
          {details.pairs.length > 0 && <Pairs details={details} />}
        </div>
      )}
    </Load>
  );
}

function NotInUse({ details, onOpen }: { details: Details; onOpen: (chunk: Chunk) => void }) {
  const { out_of_date, now_instead } = details;
  if (out_of_date.length === 0) return null;
  const byHand = out_of_date.some((row) => row.reason === 'edited_by_hand');
  return (
    <Notice tone="warn" title="This chunk is not used for new rows any more.">
      <p>{out_of_date.map((row) => row.title).join('. ')}.</p>
      {byHand && now_instead.length === 0 && <p>Nothing is used in its place.</p>}
      {byHand && now_instead.length > 0 && (
        <div className="cur-put">
          {now_instead.map((row, place) => (
            <Button key={row.id} size="small" onClick={() => onOpen(row)}>
              {now_instead.length === 1
                ? 'Open what is used now'
                : `Open part ${formatNumber(place + 1)} of what is used now`}
            </Button>
          ))}
        </div>
      )}
    </Notice>
  );
}

function Facts({ details }: { details: Details }) {
  const { chunk, document_path, source_name } = details;
  return (
    <KeyValueList
      items={[
        {
          label: 'Document',
          value: document_path
            ? `${source_name}, ${document_path}`
            : 'Not in the workspace any more',
        },
        { label: 'Place', value: `${pagesText(chunk)}, version ${chunk.document_version}` },
        { label: 'Heading', value: headingText(chunk) },
        { label: 'Tokens', value: formatNumber(chunk.token_count) },
        {
          label: 'Redacted values',
          value:
            Object.entries(chunk.redactions)
              .map(([type, count]) => `${type.replaceAll('_', ' ')}: ${count}`)
              .join(', ') || 'none',
        },
      ]}
    />
  );
}

/** The passage with the text around it. Of a changed chunk, it shows what the app had cut there. */
function InTheDocument({ details }: { details: Details }) {
  const { chunk, before, after, held, by_hand } = details;
  const originals = by_hand?.originals ?? [];
  return (
    <section>
      <h3>
        {originals.length > 0 ? 'What the document says here' : 'At its place in the document'}
      </h3>
      <p className="cur-text">
        {before && <span className="cur-around">… {before}</span>}
        <mark>
          {originals.length > 0 ? originals.map(ownText).join('\n\n') : <ChunkText chunk={chunk} />}
        </mark>
        {after && <span className="cur-around">{after} …</span>}
      </p>
      {held && (
        <p className="nx-hint">
          The document is on hold because of personal data, so the text around it is not shown.
        </p>
      )}
    </section>
  );
}

const ownText = (chunk: Chunk) => chunk.text.slice(chunk.repeated_chars);

function ByHand({ chunk, byHand }: { chunk: Chunk; byHand: Schemas['ChunkByHand'] }) {
  const { segments, originals } = byHand;
  const added = chunk.flags.some((row) => row.flag === 'contains_added_text');
  return (
    <section>
      <h3>What a person changed</h3>
      <p>{`${DONE[byHand.kind]} by ${byHand.made_by}, ${formatDateTime(byHand.made_at)}.`}</p>
      {originals.length > 1 && (
        <p>
          {`Made from ${formatNumber(originals.length)} chunks: ${originals
            .map((row) => `chunk ${formatNumber(row.ordinal + 1)} (${pagesText(row)})`)
            .join(', ')}.`}
        </p>
      )}
      {added && (
        <Notice tone="warn" title="Some words do not stand in the document.">
          Check that they are right. Training treats them like the rest of the text.
        </Notice>
      )}
      <Segments
        segments={segments}
        one="Only in the document, or in another part"
        two="Only in this chunk"
      />
    </section>
  );
}

function Pairs({ details }: { details: Details }) {
  const { pairs, more_pairs } = details;
  return (
    <section>
      <h3>Training pairs made from it</h3>
      <ul className="cur-plain">
        {pairs.map((row) => (
          <li key={`${row.dataset_version_id} ${row.row_id}`}>
            <Link to={rowPath(row)}>{row.question || 'Open the pair'}</Link>{' '}
            <span className="cur-type">
              {`${row.dataset_name}, version ${formatNumber(row.version_number)}`}
            </span>
          </li>
        ))}
      </ul>
      {more_pairs && <p className="nx-hint">There are more of them in the datasets.</p>}
    </section>
  );
}

// ---- What a person can do -----------------------------------------------------------------

type Action = 'change' | 'split' | 'join';

interface FormProps {
  projectId: string;
  details: Details;
  onDone: (made: Chunk[], words: string) => void;
  onCancel: () => void;
}

function Changes(props: {
  projectId: string;
  details: Details;
  onChanged: (next: Chunk | null) => void;
}) {
  const { projectId, details, onChanged } = props;
  const { chunk, split_places, next_chunk } = details;
  const [action, setAction] = useState<Action | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);

  function done(made: Chunk[], words: string) {
    announce(words);
    onChanged(made[0] ?? null);
  }

  async function drop() {
    setBusy(true);
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/curation/chunks/edits/drop', {
          body: { project_id: projectId, chunk_ids: [chunk.id] },
        }),
      );
      done([], 'The chunk is not used any more.');
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(false);
    }
  }

  const form = { projectId, details, onDone: done, onCancel: () => setAction(null) };
  return (
    <section aria-label="Change this chunk">
      {problem && <ErrorState problem={problem} compact />}
      {action === null && (
        <div className="cur-put">
          <Button size="small" icon="edit" onClick={() => setAction('change')}>
            Change the text
          </Button>
          <Button
            size="small"
            blockedReason={split_places.length > 0 ? null : 'It has only one sentence.'}
            onClick={() => setAction('split')}
          >
            Split
          </Button>
          <Button
            size="small"
            blockedReason={next_chunk ? null : 'It is the last chunk of the document.'}
            onClick={() => setAction('join')}
          >
            Join with the next one
          </Button>
          <Button size="small" busy={busy} onClick={() => void drop()}>
            Do not use it
          </Button>
        </div>
      )}
      {action === 'change' && <ChangeForm {...form} />}
      {action === 'split' && <SplitForm {...form} />}
      {action === 'join' && <JoinForm {...form} />}
    </section>
  );
}

function ChangeForm({ projectId, details, onDone, onCancel }: FormProps) {
  const { chunk, own_text } = details;
  const form = useForm({
    initial: { text: own_text },
    validate: ({ text }) => ({ text: textError(text, own_text) }),
    onSubmit: async ({ text }) => {
      const made = await unwrap(
        engine.POST('/api/v1/curation/chunks/edits/change', {
          body: { project_id: projectId, chunk_id: chunk.id, text },
        }),
      );
      onDone(made, 'The text is changed.');
    },
  });
  return (
    <Form form={form} submitLabel="Save the text" onCancel={onCancel}>
      <TextAreaField label="Text of the chunk" rows={12} hint={TYPED} {...form.field('text')} />
      {chunk.repeated_chars > 0 && (
        <p className="nx-hint">What it repeats from before stays as it is.</p>
      )}
    </Form>
  );
}

export const TYPED =
  'What does not stand in the document is marked as added text. The rules for personal data hold for what you type.';

export function textError(text: string, before: string): string | null {
  if (!text.trim()) return 'Type a text, or choose “Do not use it”.';
  return text.trim() === before.trim() ? 'The text is the same as before.' : null;
}

function SplitForm({ projectId, details, onDone, onCancel }: FormProps) {
  const form = useForm<{ at: string }>({
    initial: { at: '' },
    validate: ({ at }) => ({ at: at === '' ? 'Choose where to split.' : null }),
    onSubmit: async ({ at }) => {
      const made = await unwrap(
        engine.POST('/api/v1/curation/chunks/edits/split', {
          body: { project_id: projectId, chunk_id: details.chunk.id, at: Number(at) },
        }),
      );
      onDone(made, 'The chunk is split. You see the first part.');
    },
  });
  return (
    <Form form={form} submitLabel="Split" onCancel={onCancel}>
      <RadioField
        label="The second part begins with"
        options={details.split_places.map((row) => ({ value: String(row.at), label: row.begins }))}
        {...form.field('at')}
      />
    </Form>
  );
}

function JoinForm({ projectId, details, onDone, onCancel }: FormProps) {
  const next = details.next_chunk;
  const form = useForm({
    initial: {},
    onSubmit: async () => {
      if (!next) return;
      const made = await unwrap(
        engine.POST('/api/v1/curation/chunks/edits/join', {
          body: { project_id: projectId, chunk_ids: [details.chunk.id, next.id] },
        }),
      );
      onDone(made, 'The two chunks are one now.');
    },
  });
  if (!next) return null;
  return (
    <Form form={form} submitLabel="Join" onCancel={onCancel}>
      <p>{`This text comes to the end of the chunk. It is from ${pagesText(next)}, ${headingText(next)}, and keeps that place.`}</p>
      <p className="cur-text">{ownText(next)}</p>
    </Form>
  );
}
