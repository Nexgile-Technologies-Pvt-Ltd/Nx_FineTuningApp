/** One test case, or one new rule, with both passages and what a person can decide (MON-7). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ErrorState,
  formatNumber,
  KeyValueList,
  Notice,
  type Problem,
  StatusLabel,
  TextAreaField,
  toProblem,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { type Decision, type PassagePair, pieces, RANK, type Suggestion } from './cases';

export function CaseCard(props: {
  suggestion: Suggestion;
  mayDecide: boolean;
  /** Leaves out the button when no model can be asked. */
  onAskModel: (suggestion: Suggestion) => void;
  onDecided: () => void;
}) {
  const { suggestion, mayDecide, onAskModel, onDecided } = props;
  const isNew = suggestion.kind === 'add';
  const rank = RANK[suggestion.rank];
  return (
    <Card title={isNew ? `New rule in “${documentOf(suggestion)}”` : (suggestion.question ?? '')}>
      <p>
        {isNew ? (
          <StatusLabel tone="info">No case asks for it</StatusLabel>
        ) : (
          <StatusLabel tone={rank.tone}>{rank.words}</StatusLabel>
        )}{' '}
        {suggestion.is_critical && <StatusLabel tone="warn">Critical case</StatusLabel>}
      </p>
      <ul className="monitoring-why" aria-label="Why">
        {suggestion.why.map((it) => (
          <li key={it}>{it}</li>
        ))}
      </ul>
      {suggestion.passages.map((it) => (
        <Passages key={`${it.document_id} ${it.old_text}`} pair={it} />
      ))}
      {!isNew && (
        <KeyValueList
          items={[
            { label: 'Answer now', value: suggestion.reference || 'None' },
            {
              label: 'Test set',
              value: [suggestion.test_set_name, suggestion.slice].filter(Boolean).join(', '),
            },
          ]}
        />
      )}
      {mayDecide && (
        // A new draft of a model fills the fields anew.
        <Decide
          key={`${suggestion.draft?.suggested_by} ${suggestion.draft?.question} ${suggestion.draft?.reference}`}
          suggestion={suggestion}
          onAskModel={onAskModel}
          onDecided={onDecided}
        />
      )}
    </Card>
  );
}

const documentOf = (suggestion: Suggestion) => suggestion.passages[0]?.document_name ?? '';

function Passages({ pair }: { pair: PassagePair }) {
  const page = pair.page ? `, page ${formatNumber(pair.page)}` : '';
  return (
    <div className="monitoring-passages">
      {pair.old_text && (
        <Passage
          title={`Before, in “${pair.document_name}”`}
          text={pair.old_text}
          marked={pair.old_sentences ?? []}
          isBefore
        />
      )}
      {pair.new_text ? (
        <Passage
          title={
            pair.old_text
              ? `Now${page}`
              : `In “${pair.document_name}”${page}. The new part is marked`
          }
          text={pair.new_text}
          marked={pair.new_sentences ?? []}
        />
      ) : (
        <figure className="monitoring-passage">
          <figcaption>Now</figcaption>
          <p>{pair.detail || 'Nothing took its place.'}</p>
        </figure>
      )}
    </div>
  );
}

function Passage(props: {
  title: string;
  text: string;
  marked: readonly string[];
  isBefore?: boolean;
}) {
  return (
    <figure className="monitoring-passage">
      <figcaption>{props.title}</figcaption>
      <blockquote dir="auto">
        {pieces(props.text, props.marked).map((it) =>
          it.isMarked ? (
            <mark key={it.at} className={props.isBefore ? 'monitoring-before' : undefined}>
              <span className="nx-sr">{props.isBefore ? 'Old: ' : 'New: '}</span>
              {it.text}
            </mark>
          ) : (
            it.text
          ),
        )}
      </blockquote>
    </figure>
  );
}

function Decide(props: {
  suggestion: Suggestion;
  onAskModel: (suggestion: Suggestion) => void;
  onDecided: () => void;
}) {
  const { suggestion, onAskModel, onDecided } = props;
  const { kind, draft, writing_with: writer } = suggestion;
  const isNew = kind === 'add';
  const [isWriting, setIsWriting] = useState(kind !== 'remove');
  const [question, setQuestion] = useState(draft?.question ?? suggestion.question ?? '');
  const [answer, setAnswer] = useState(draft?.reference ?? suggestion.reference ?? '');
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState<Decision>();
  const [problem, setProblem] = useState<Problem>();

  async function decide(decision: Decision) {
    setBusy(decision);
    setProblem(undefined);
    try {
      await unwrap(
        engine.POST('/api/v1/monitoring/test-cases/{suggestion_id}/decision', {
          params: { path: { suggestion_id: suggestion.id } },
          body: { decision, question, reference: answer, reason },
        }),
      );
      onDecided();
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(undefined);
    }
  }

  const isAsItWas = question === suggestion.question && answer === suggestion.reference;
  const isEmpty = !question.trim() || !answer.trim();
  let blocked: string | null = null;
  if (isEmpty) blocked = 'Write a question and an answer first.';
  const remove = (
    <Button
      variant={kind === 'remove' ? 'primary' : 'secondary'}
      busy={busy === 'remove'}
      onClick={() => decide('remove')}
    >
      Take the case out
    </Button>
  );

  return (
    <div className="nx-stack">
      {isWriting && (
        <>
          <Mark suggestion={suggestion} />
          <TextAreaField
            label={isNew ? 'Question' : 'New question'}
            rows={2}
            value={question}
            onChange={setQuestion}
          />
          <TextAreaField
            label={isNew ? 'Answer' : 'New answer'}
            rows={3}
            value={answer}
            onChange={setAnswer}
            {...(isAsItWas && {
              hint: 'This is the answer as it was. When it is still right, the case only gets its new passage.',
            })}
          />
        </>
      )}
      {suggestion.draft_problem && (
        <Notice tone="warn" title="The model wrote no draft">
          {suggestion.draft_problem}
        </Notice>
      )}
      <TextAreaField
        label="Why?"
        hint="It is kept with the decision."
        optional
        rows={1}
        maxLength={2000}
        value={reason}
        onChange={setReason}
      />
      {problem && <ErrorState problem={problem} compact />}
      <div className="monitoring-alert-actions">
        {kind === 'remove' && remove}
        {isWriting && (
          <Button
            variant={kind === 'remove' ? 'secondary' : 'primary'}
            blockedReason={blocked}
            busy={busy === 'take'}
            onClick={() => decide('take')}
          >
            {isNew ? 'Add this case' : 'Use this text'}
          </Button>
        )}
        {kind === 'change' && remove}
        <Button busy={busy === 'decline'} onClick={() => decide('decline')}>
          {isNew ? 'It needs no case' : 'Keep the case as it is'}
        </Button>
        {isWriting ? (
          <Button
            variant="quiet"
            blockedReason={writer ? `${writer} is writing one now.` : null}
            onClick={() => onAskModel(suggestion)}
          >
            Let a model write it
          </Button>
        ) : (
          <Button variant="quiet" onClick={() => setIsWriting(true)}>
            Write another question instead
          </Button>
        )}
      </div>
    </div>
  );
}

/** Says who wrote the text in the fields. Nobody may take a draft for a decision. */
function Mark({ suggestion }: { suggestion: Suggestion }) {
  const { draft, writing_with: writer } = suggestion;
  return (
    <>
      {writer && (
        <p role="status">
          <StatusLabel tone="info" icon="stateRunning">{`${writer} writes a draft`}</StatusLabel>
        </p>
      )}
      {draft && (
        <p>
          <StatusLabel tone="info">
            {draft.suggested_by
              ? `Suggested by the model ${draft.suggested_by}`
              : 'Draft of the app'}
          </StatusLabel>{' '}
          {draft.detail}
        </p>
      )}
    </>
  );
}
