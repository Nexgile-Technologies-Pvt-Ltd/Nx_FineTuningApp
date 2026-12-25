import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  EmptyState,
  ErrorState,
  Form,
  formatDateTime,
  formatShare,
  Load,
  Notice,
  RadioField,
  SelectField,
  StatusLabel,
  TextAreaField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useDeferredValue, useState } from 'react';
import { engine } from '../../../app/engine';
import { OneChunk } from '../chunks/OneChunk';
import { useOne } from '../useOne';
import {
  decide,
  type Entry,
  entryText,
  foundText,
  LINK_OPTIONS,
  type LinkKind,
  originText,
  reasonText,
  type State,
  StateLabel,
} from './words';

type Details = Schemas['ConceptEntryDetails'];
type Passage = Schemas['ConceptPassage'];
type Doing = 'edit' | 'name' | 'link' | 'merge';

/** An entry with the passages that it comes from, and everything that a person can do with it. */
export function OneEntry(props: {
  id: string;
  projectId: string;
  onChanged: () => void;
  /** Another entry to look at, or nothing when this one is gone. */
  onOpen: (entry: Entry | null) => void;
}) {
  const { id, projectId, onChanged, onOpen } = props;
  const [chunk, setChunk] = useState<string | null>(null);
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/curation/map/entries/{entry_id}', {
          params: { path: { entry_id: id }, query: { project_id: projectId } },
          signal,
        }),
      ),
    [id, projectId],
  );
  if (chunk !== null) {
    return (
      <div className="nx-stack">
        <div>
          <Button size="small" icon="chevronLeft" onClick={() => setChunk(null)}>
            Back to the entry
          </Button>
        </div>
        <OneChunk key={chunk} id={chunk} projectId={projectId} onOpen={(it) => setChunk(it.id)} />
      </div>
    );
  }
  return (
    <Load state={state} loadingLabel="Loading the entry">
      {(details) => (
        <Shown
          details={details}
          projectId={projectId}
          onChanged={() => {
            if (state.status === 'ready') state.reload();
            onChanged();
          }}
          onGone={() => {
            onChanged();
            onOpen(null);
          }}
          onOpen={onOpen}
          onChunk={setChunk}
        />
      )}
    </Load>
  );
}

function Shown(props: {
  details: Details;
  projectId: string;
  onChanged: () => void;
  onGone: () => void;
  onOpen: (entry: Entry) => void;
  onChunk: (id: string) => void;
}) {
  const { details, projectId, onChanged, onGone, onOpen, onChunk } = props;
  const { entry, passages, names, links } = details;
  const [doing, setDoing] = useState<Doing | null>(null);
  const { busy, problem, run } = useOne(onChanged);
  const isTerm = entry.kind === 'term';
  const set = (state: State, words: string) =>
    void run(state, () => decide(projectId, [entry.id], state), words);
  const finished = () => {
    setDoing(null);
    onChanged();
  };
  return (
    <div className="nx-stack">
      <div className="cur-copy-head">
        <StateLabel state={entry.state} />
        <span>
          {entry.confidence !== null && `The app is ${formatShare(entry.confidence)} sure. `}
          {originText(entry)}
        </span>
      </div>
      {entry.reason && (
        <Notice tone="warn" title={reasonText(entry) ?? ''}>
          Nobody uses this entry until you confirm it again.
        </Notice>
      )}
      {entry.same_name && (
        <Notice tone="info" title="Another term has the same name with another meaning.">
          If both mean the same, choose “It is the same as another term”.
        </Notice>
      )}
      {isTerm && <p>{entry.definition || 'It has no definition yet.'}</p>}
      {entry.identifier && (
        <p className="nx-hint cur-address">{`Identifier: ${entry.identifier}`}</p>
      )}
      {entry.decided_by && entry.decided_at && (
        <p className="nx-hint">{`Decided by ${entry.decided_by}, ${formatDateTime(entry.decided_at)}`}</p>
      )}
      {problem && <ErrorState problem={problem} compact />}
      <div className="cur-put">
        {entry.state !== 'confirmed' && (
          <Button
            variant="primary"
            busy={busy === 'confirmed'}
            onClick={() => set('confirmed', 'The entry is confirmed.')}
          >
            Confirm
          </Button>
        )}
        {entry.state !== 'rejected' && (
          <Button
            busy={busy === 'rejected'}
            onClick={() => set('rejected', 'The entry is rejected.')}
          >
            Reject
          </Button>
        )}
        <Button icon="edit" onClick={() => setDoing('edit')}>
          Correct
        </Button>
        {isTerm && (
          <Button onClick={() => setDoing('merge')}>It is the same as another term</Button>
        )}
      </div>
      {doing === 'edit' && (
        <Correct
          entry={entry}
          projectId={projectId}
          onCancel={() => setDoing(null)}
          onDone={finished}
        />
      )}
      {doing === 'merge' && (
        <Merge
          entry={entry}
          projectId={projectId}
          onCancel={() => setDoing(null)}
          onDone={onGone}
        />
      )}
      <Passages entry={entry} passages={passages} onChunk={onChunk} />
      {isTerm && (
        <>
          <Around
            title="Other names"
            entries={names}
            empty="No other name is known."
            text={(it) => it.text}
            onOpen={onOpen}
            add={
              <Button size="small" icon="add" onClick={() => setDoing('name')}>
                Add a name
              </Button>
            }
          />
          {doing === 'name' && (
            <AddName
              entry={entry}
              projectId={projectId}
              onCancel={() => setDoing(null)}
              onDone={finished}
            />
          )}
          <Around
            title="Links"
            entries={links}
            empty="No link is known."
            text={entryText}
            onOpen={onOpen}
            add={
              <Button size="small" icon="add" onClick={() => setDoing('link')}>
                Add a link
              </Button>
            }
          />
          {doing === 'link' && (
            <AddLink
              entry={entry}
              projectId={projectId}
              onCancel={() => setDoing(null)}
              onDone={finished}
            />
          )}
        </>
      )}
    </div>
  );
}

function Passages(props: { entry: Entry; passages: Passage[]; onChunk: (id: string) => void }) {
  const { entry, passages, onChunk } = props;
  return (
    <section className="nx-stack">
      <h3>{entry.origin === 'model' ? 'Where it comes from' : 'Where it stands'}</h3>
      {passages.length === 0 ? (
        <p>
          {entry.chunks === null ? 'The app has not looked for it yet.' : `${foundText(entry)}.`}
        </p>
      ) : (
        <ul className="cur-plain" aria-label="Passages">
          {passages.map((it) => (
            <li key={it.chunk_id + it.quote} className="cur-copy">
              <div className="cur-copy-head">
                <strong>{it.document_name ?? 'A document that is not here any more'}</strong>
                {it.gone && <StatusLabel tone="warn">Not in the document any more</StatusLabel>}
              </div>
              <blockquote className="cur-text">
                {it.quote || 'Hidden, because the rules for personal data have changed since.'}
              </blockquote>
              <div>
                <Button
                  size="small"
                  aria-label={`Open the chunk of ${it.document_name ?? 'the document'}`}
                  onClick={() => onChunk(it.chunk_id)}
                >
                  Open the chunk
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function Around(props: {
  title: string;
  entries: Entry[];
  empty: string;
  text: (entry: Entry) => string;
  onOpen: (entry: Entry) => void;
  add: ReactNode;
}) {
  return (
    <section className="nx-stack">
      <div className="cur-copy-head">
        <h3>{props.title}</h3>
        {props.add}
      </div>
      {props.entries.length === 0 ? (
        <p>{props.empty}</p>
      ) : (
        <ul className="cur-plain" aria-label={props.title}>
          {props.entries.map((it) => (
            <li key={it.id} className="cur-step">
              <Button variant="quiet" size="small" onClick={() => props.onOpen(it)}>
                {props.text(it)}
              </Button>
              <StateLabel state={it.state} />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

// ---- Change ------------------------------------------------------------------------------

interface ChangeProps {
  entry: Entry;
  projectId: string;
  onCancel: () => void;
  onDone: () => void;
}

function Correct(props: ChangeProps) {
  return props.entry.kind === 'link' ? <CorrectLink {...props} /> : <CorrectText {...props} />;
}

function CorrectText({ entry, projectId, onCancel, onDone }: ChangeProps) {
  const isTerm = entry.kind === 'term';
  const form = useForm({
    initial: { text: entry.text, definition: entry.definition },
    validate: ({ text }) => ({ text: text.trim() ? null : 'Type a name.' }),
    onSubmit: async ({ text, definition }) => {
      await change(entry, projectId, { text, definition: isTerm ? definition : null });
      onDone();
    },
  });
  return (
    <Form form={form} submitLabel="Save and confirm" onCancel={onCancel}>
      <TextField label="Name" {...form.field('text')} />
      {isTerm && (
        <TextAreaField label="What it means" rows={3} optional {...form.field('definition')} />
      )}
    </Form>
  );
}

function CorrectLink({ entry, projectId, onCancel, onDone }: ChangeProps) {
  const [one, two] = [entry.term?.text ?? '', entry.target?.text ?? ''];
  const form = useForm<{ kind: LinkKind; turned: 'no' | 'yes' }>({
    initial: { kind: entry.link_kind ?? 'related', turned: 'no' },
    onSubmit: async ({ kind, turned }) => {
      await change(entry, projectId, { link_kind: kind, turn: turned === 'yes' });
      onDone();
    },
  });
  return (
    <Form form={form} submitLabel="Save and confirm" onCancel={onCancel}>
      <RadioField<'no' | 'yes'>
        label="From which term to which"
        options={[
          { value: 'no', label: `From “${one}” to “${two}”` },
          { value: 'yes', label: `From “${two}” to “${one}”` },
        ]}
        {...form.field('turned')}
      />
      <SelectField<LinkKind> label="The first one" options={LINK_OPTIONS} {...form.field('kind')} />
    </Form>
  );
}

function change(
  entry: Entry,
  projectId: string,
  body: Partial<Omit<Schemas['ConceptEntryChange'], 'project_id'>>,
): Promise<unknown> {
  return unwrap(
    engine.PUT('/api/v1/curation/map/entries/{entry_id}', {
      params: { path: { entry_id: entry.id } },
      body: { project_id: projectId, turn: false, ...body },
    }),
  );
}

function AddName({ entry, projectId, onCancel, onDone }: ChangeProps) {
  const form = useForm({
    initial: { text: '' },
    validate: ({ text }) => ({ text: text.trim() ? null : 'Type a name.' }),
    onSubmit: async ({ text }) => {
      await unwrap(
        engine.POST('/api/v1/curation/map/terms/{term_id}/names', {
          params: { path: { term_id: entry.id } },
          body: { project_id: projectId, text },
        }),
      );
      onDone();
    },
  });
  return (
    <Form form={form} submitLabel="Add the name" onCancel={onCancel}>
      <TextField label={`Another name for “${entry.text}”`} {...form.field('text')} />
    </Form>
  );
}

function AddLink({ entry, projectId, onCancel, onDone }: ChangeProps) {
  const [kind, setKind] = useState<LinkKind>('is_a');
  const [target, setTarget] = useState<string | null>(null);
  const { busy, problem, run } = useOne(onDone);
  return (
    <section className="nx-stack" aria-label="Add a link">
      <SelectField<LinkKind>
        label={`“${entry.text}”`}
        value={kind}
        onChange={setKind}
        options={LINK_OPTIONS}
      />
      <TermChoice projectId={projectId} without={entry.id} value={target} onChange={setTarget} />
      {problem && <ErrorState problem={problem} compact />}
      <div className="cur-put">
        <Button
          variant="primary"
          busy={busy !== null}
          blockedReason={target === null ? 'Choose the other term first.' : null}
          onClick={() =>
            void run(
              'link',
              () =>
                unwrap(
                  engine.POST('/api/v1/curation/map/links', {
                    body: {
                      project_id: projectId,
                      source_id: entry.id,
                      kind,
                      target_id: target ?? '',
                    },
                  }),
                ),
              'The link is added and confirmed.',
            )
          }
        >
          Add the link
        </Button>
        <Button onClick={onCancel}>Cancel</Button>
      </div>
    </section>
  );
}

function Merge({ entry, projectId, onCancel, onDone }: ChangeProps) {
  const [into, setInto] = useState<string | null>(null);
  const { busy, problem, run } = useOne(onDone);
  return (
    <section className="nx-stack" aria-label="Make two terms one">
      <p>
        {`“${entry.text}” becomes another name of the term that you choose. Its names, links and passages go there too. This cannot be undone.`}
      </p>
      <TermChoice projectId={projectId} without={entry.id} value={into} onChange={setInto} />
      {problem && <ErrorState problem={problem} compact />}
      <div className="cur-put">
        <Button
          variant="primary"
          busy={busy !== null}
          blockedReason={into === null ? 'Choose the other term first.' : null}
          onClick={() =>
            void run(
              'merge',
              () =>
                unwrap(
                  engine.POST('/api/v1/curation/map/terms/{term_id}/merge', {
                    params: { path: { term_id: entry.id } },
                    body: { project_id: projectId, into_id: into ?? '' },
                  }),
                ),
              'The two terms are one now.',
            )
          }
        >
          Make them one term
        </Button>
        <Button onClick={onCancel}>Cancel</Button>
      </div>
    </section>
  );
}

const SHOWN = 8;

/** Finds another term by a part of its name. */
function TermChoice(props: {
  projectId: string;
  without: string;
  value: string | null;
  onChange: (id: string) => void;
}) {
  const { projectId, without, value, onChange } = props;
  const [typed, setTyped] = useState('');
  const text = useDeferredValue(typed.trim());
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/curation/map/entries', {
          params: {
            query: {
              project_id: projectId,
              kind: ['term'],
              state: ['draft', 'confirmed'],
              text,
              limit: SHOWN + 1,
            },
          },
          signal,
        }),
      ),
    [projectId, text],
  );
  return (
    <>
      <TextField label="Find the other term" value={typed} onChange={setTyped} />
      <Load state={state} loadingLabel="Looking for terms">
        {({ items, next_cursor }) => {
          const others = items.filter((it) => it.id !== without).slice(0, SHOWN);
          if (others.length === 0) return <EmptyState title="No other term matches" />;
          return (
            <>
              <RadioField
                label="The other term"
                value={value ?? ''}
                onChange={onChange}
                options={others.map((it) => ({
                  value: it.id,
                  label: it.text,
                  ...(it.definition ? { hint: it.definition } : {}),
                }))}
              />
              {next_cursor && <p className="nx-hint">There are more. Type a part of the name.</p>}
            </>
          );
        }}
      </Load>
    </>
  );
}
