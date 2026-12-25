/** One question with answers that do not agree, and what a person decides about it. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  CheckboxField,
  ErrorState,
  Form,
  Notice,
  plural,
  RadioField,
  StatusLabel,
  TextAreaField,
  TextField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { saveFile } from '../../app/save-file';
import { engine } from '../../app/engine';
import { type GroupAnswer, type RowGroup, type Ruling, useAction } from './api';
import { answer, pagesOf, question } from './labels';

type Source = GroupAnswer['rows'][number]['sources'][number];

/** Each source once, although several rows of an answer can cite it. */
function sourcesOf(it: GroupAnswer): Source[] {
  const found = new Map(
    it.rows
      .flatMap((row) => row.sources)
      .map((source) => [
        `${source.document_id} ${source.version} ${source.page} ${source.heading}`,
        source,
      ]),
  );
  return [...found.values()];
}

function sourceLink(source: Source): string {
  const query = new URLSearchParams({
    version: source.version,
    ...(source.page !== null && { page: String(source.page) }),
  });
  return `/sources/documents/${encodeURIComponent(source.document_id)}?${query}`;
}

/** The questions of a group, each wording once. Capitals and punctuation make no difference. */
export function questionsOf(answers: readonly GroupAnswer[]): string[] {
  const found = new Map<string, string>();
  for (const { row } of answers.flatMap((it) => it.rows)) {
    const text = question(row);
    const words = text
      .toLowerCase()
      .replace(/[^\p{L}\p{N}]+/gu, ' ')
      .trim();
    if (!found.has(words)) found.set(words, text);
  }
  return [...found.values()];
}

export function AnswerText({ it }: { it: GroupAnswer }) {
  const [first] = it.rows;
  const sources = sourcesOf(it);
  return (
    <div className="nx-stack">
      <blockquote className="ds-text ds-quote" dir="auto">
        {first ? answer(first.row) || 'This answer cannot be shown.' : 'These rows are gone.'}
      </blockquote>
      {sources.length === 0 ? (
        <p>No document is named.</p>
      ) : (
        <ul className="ds-plain">
          {sources.map((source) => (
            <li key={`${source.document_id} ${source.version} ${source.page} ${source.heading}`}>
              <Link to={sourceLink(source)} dir="auto">
                {source.name}
              </Link>
              {[pagesOf(source), source.heading].filter(Boolean).map((part) => `, ${part}`)}
            </li>
          ))}
        </ul>
      )}
      {it.row_count > 1 && <p>{plural(it.row_count, 'row says', 'rows say')} this.</p>}
    </div>
  );
}

/** Saves a text for the people who own the documents. */
export async function saveNote(
  versionId: string,
  about: { names?: string[] | null; decisions?: string[] },
): Promise<void> {
  const { text } = await unwrap(
    engine.POST('/api/v1/datasets/versions/{version_id}/copies/note', {
      params: { path: { version_id: versionId } },
      body: { names: null, decisions: [], ...about },
    }),
  );
  const saved = await saveFile(
    'documents-that-do-not-agree.md',
    new Blob([text], { type: 'text/markdown' }),
  );
  if (saved) announce('The note is saved.');
}

const STAYS = [
  { value: 'keep', label: 'Right, keep it' },
  { value: 'drop', label: 'Wrong, leave it out' },
] as const;

type Say = (typeof STAYS)[number]['value'] | '';

interface Values {
  comment: string;
  sendBack: boolean;
  /** For each answer, by its number. */
  says: Record<number, Say>;
  conditions: Record<number, string>;
}

function DecideForm(props: {
  versionId: string;
  group: RowGroup;
  canSendBack: boolean;
  onDecided: () => void;
  onCancel: () => void;
}) {
  const { versionId, group, canSendBack } = props;
  const form = useForm<Values>({
    initial: { comment: '', sendBack: false, says: {}, conditions: {} },
    validate: ({ says, conditions, sendBack }) => {
      const kept = group.answers.filter((it) => says[it.number] === 'keep');
      const free = kept.filter((it) => !conditions[it.number]?.trim());
      return {
        says: group.answers.some((it) => !says[it.number])
          ? 'Say for each answer whether it stays.'
          : null,
        conditions:
          free.length > 1 ? 'More than one answer stays, so say when each one is right.' : null,
        sendBack:
          sendBack && kept.length === group.answers.length
            ? 'Leave out the answer of the document that was read badly.'
            : null,
      };
    },
    onSubmit: async ({ says, conditions, comment, sendBack }) => {
      const decided = await unwrap(
        engine.POST('/api/v1/datasets/versions/{version_id}/copies/groups/{name}/decide', {
          params: { path: { version_id: versionId, name: group.name } },
          body: {
            answers: group.answers.map((it) => ({
              answer: it.number,
              keep: says[it.number] === 'keep',
              condition: says[it.number] === 'keep' ? conditions[it.number]?.trim() || null : null,
            })),
            comment: comment.trim(),
            send_back: sendBack,
          },
        }),
      );
      const out = decided.answers
        .filter((it) => !it.keep)
        .reduce((sum, it) => sum + it.row_count, 0);
      announce(`The decision is saved. ${plural(out, 'row is', 'rows are')} left out.`);
      props.onDecided();
    },
  });
  const says = form.field('says');
  const conditions = form.field('conditions');
  const several = group.answers.filter((it) => says.value[it.number] === 'keep').length > 1;
  return (
    <Form form={form} submitLabel="Save decision" onCancel={props.onCancel}>
      <div className="ds-side-by-side">
        {group.answers.map((it) => (
          <section key={it.number} className="nx-stack" aria-label={`Answer ${it.number}`}>
            <h4>Answer {it.number}</h4>
            <AnswerText it={it} />
            <RadioField<Say>
              label={`Is answer ${it.number} right?`}
              inline
              value={says.value[it.number] ?? ''}
              options={STAYS}
              error={says.value[it.number] ? null : says.error}
              onChange={(value) => says.onChange({ ...says.value, [it.number]: value })}
            />
            {several && says.value[it.number] === 'keep' && (
              <TextField
                label={`When is answer ${it.number} right?`}
                hint="For example “in Bavaria” or “before 2025”. It is written behind the question."
                maxLength={300}
                error={conditions.value[it.number]?.trim() ? null : conditions.error}
                value={conditions.value[it.number] ?? ''}
                onChange={(value) =>
                  conditions.onChange({ ...conditions.value, [it.number]: value })
                }
              />
            )}
          </section>
        ))}
      </div>
      <TextAreaField
        label="Why"
        optional
        hint="The note for the owners of the documents shows it."
        maxLength={2000}
        {...form.field('comment')}
      />
      {canSendBack ? (
        <CheckboxField
          label="The wrong answer comes from a document that was read badly"
          hint="Its documents go back to the documents that a person has to check. When the text is corrected, this question opens again."
          checked={form.field('sendBack').value}
          error={form.field('sendBack').error}
          onChange={form.field('sendBack').onChange}
        />
      ) : (
        <p>
          Was a document read badly? Open it above, and correct its text there. This question then
          opens again.
        </p>
      )}
    </Form>
  );
}

export function Contradiction(props: {
  versionId: string;
  group: RowGroup;
  draft: boolean;
  canSendBack: boolean;
  onDecided: () => void;
}) {
  const { versionId, group, draft, onDecided } = props;
  const [deciding, setDeciding] = useState(false);
  const action = useAction();
  const [first, ...others] = questionsOf(group.answers);
  const certain = group.kind === 'contradiction';
  return (
    <article className="nx-stack ds-run" aria-label={first}>
      <h3 dir="auto">{first}</h3>
      {others.length > 0 && <p dir="auto">Also asked as: {others.join(' · ')}</p>}
      <p>
        {certain ? (
          <StatusLabel tone="bad">Contradiction</StatusLabel>
        ) : (
          <StatusLabel tone="warn">Not compared</StatusLabel>
        )}{' '}
        <span dir="auto">{group.reason}</span>
      </p>
      {deciding ? (
        <DecideForm {...props} onCancel={() => setDeciding(false)} />
      ) : (
        <div className="ds-side-by-side">
          {group.answers.map((it) => (
            <section key={it.number} aria-label={`Answer ${it.number}`}>
              <h4>Answer {it.number}</h4>
              <AnswerText it={it} />
            </section>
          ))}
        </div>
      )}
      {action.problem && <ErrorState problem={action.problem} compact />}
      <div className="nx-row">
        {draft && !deciding && (
          <Button variant="primary" onClick={() => setDeciding(true)}>
            Decide
          </Button>
        )}
        {draft && (
          <Button
            busy={action.busy}
            onClick={() =>
              void action.run(async () => {
                await unwrap(
                  engine.POST('/api/v1/datasets/versions/{version_id}/copies/dismiss', {
                    params: { path: { version_id: versionId } },
                    body: { names: [group.name], comment: '' },
                  }),
                );
                announce('Both answers stay. This does not come back.');
                onDecided();
              })
            }
          >
            Not a contradiction
          </Button>
        )}
        <Button
          icon="download"
          busy={action.busy}
          onClick={() => void action.run(() => saveNote(versionId, { names: [group.name] }))}
        >
          Save a note for the owners
        </Button>
      </div>
    </article>
  );
}

const ENDED: Record<Exclude<Ruling['state'], 'active'>, string> = {
  undone: 'Taken back',
  replaced: 'Replaced',
  outdated: 'Document changed',
};

export function DecisionItem(props: {
  versionId: string;
  ruling: Ruling;
  draft: boolean;
  onUndone: () => void;
}) {
  const { versionId, ruling, draft, onUndone } = props;
  const action = useAction();
  const [first = 'This question is not in the version any more'] = questionsOf(ruling.answers);
  return (
    <article className="nx-stack ds-run" aria-label={first}>
      <h3 dir="auto">{first}</h3>
      <p>
        {ruling.state !== 'active' ? (
          <StatusLabel tone="quiet">{ENDED[ruling.state]}</StatusLabel>
        ) : ruling.dismissed ? (
          <StatusLabel tone="info">Not a contradiction</StatusLabel>
        ) : (
          <StatusLabel tone="good">Decided</StatusLabel>
        )}{' '}
        {ruling.decided_by}
        {ruling.comment && (
          <>
            : <span dir="auto">“{ruling.comment}”</span>
          </>
        )}
      </p>
      {ruling.ended && <p>{ruling.ended}</p>}
      {!ruling.dismissed && (
        <ul className="ds-plain">
          {ruling.answers.map((it) => (
            <li key={it.number}>
              <strong>{it.keep ? 'Kept' : 'Left out'}</strong>
              {it.condition && <span dir="auto"> ({it.condition})</span>}:{' '}
              <span dir="auto">{it.rows[0] ? answer(it.rows[0].row) : ''}</span>{' '}
              {it.row_count > 1 && `(${plural(it.row_count, 'row', 'rows')})`}
            </li>
          ))}
        </ul>
      )}
      {ruling.sent_back && (
        <Notice tone="info">The documents of the wrong answer went back to be checked.</Notice>
      )}
      {action.problem && <ErrorState problem={action.problem} compact />}
      <div className="nx-row">
        {draft && ruling.state === 'active' && (
          <Button
            busy={action.busy}
            onClick={() =>
              void action.run(async () => {
                await unwrap(
                  engine.POST(
                    '/api/v1/datasets/versions/{version_id}/copies/decisions/{ruling_id}/undo',
                    { params: { path: { version_id: versionId, ruling_id: ruling.id } } },
                  ),
                );
                announce('The decision is taken back. The question is open again.');
                onUndone();
              })
            }
          >
            Take back
          </Button>
        )}
        <Button
          icon="download"
          busy={action.busy}
          onClick={() =>
            void action.run(() => saveNote(versionId, { names: [], decisions: [ruling.id] }))
          }
        >
          Save a note for the owners
        </Button>
      </div>
    </article>
  );
}
