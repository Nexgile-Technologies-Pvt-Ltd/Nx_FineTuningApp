import {
  announce,
  Button,
  Card,
  CheckboxField,
  Dialog,
  ErrorState,
  Form,
  formatDateTime,
  formatNumber,
  type Problem,
  StatusLabel,
  TextAreaField,
  TextField,
  toProblem,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { type BetterAnswer, type Decision, decideAnswer, writeAnswer } from './answers';
import { useModelName } from './models';
import { DecisionLabel } from './opinionWords';
import { address } from './project';
import { RewriteDialog } from './RewriteForm';
import type { TraceDetails } from './requests';
import './traces.css';

interface Props {
  trace: TraceDetails;
  projectId: string;
  answers: readonly BetterAnswer[];
  mayBuild: boolean;
  onChanged: () => void;
}

/** The first answer, which never changes, and the new ones beside it. */
export function BetterAnswers({ trace, projectId, answers, mayBuild, onChanged }: Props) {
  const navigate = useNavigate();
  const modelName = useModelName(
    projectId,
    answers.some((it) => it.scores),
  );
  const [open, setOpen] = useState<'write' | 'teacher' | null>(null);
  const first = (trace.full_answer?.parts ?? [])
    .flatMap((part) => (part.kind === 'text' ? [part.text] : []))
    .join('\n');
  const close = () => setOpen(null);
  return (
    <Card title="Better answers">
      {trace.side !== 'free' && trace.side !== 'training' && (
        <p className="nx-hint">
          This conversation is {trace.side === 'testing' ? 'for testing' : 'kept out'}, so nothing
          of it goes into a dataset for training.
        </p>
      )}
      {answers.length === 0 ? (
        <p>There is none yet. The first answer stays as it is, also when you write a better one.</p>
      ) : (
        <div className="traces-beside">
          <section aria-label="First answer">
            <h3>First answer</h3>
            <p className="traces-text" dir="auto">
              {first || 'This request got no answer in words.'}
            </p>
          </section>
          <ul className="traces-better">
            {answers.map((it) => (
              <li key={it.id}>
                <One
                  answer={it}
                  projectId={projectId}
                  modelName={modelName}
                  mayBuild={mayBuild}
                  onChanged={onChanged}
                />
              </li>
            ))}
          </ul>
        </div>
      )}
      {mayBuild && (
        <div className="traces-buttons">
          <Button onClick={() => setOpen('write')}>Write a better answer</Button>
          <Button onClick={() => setOpen('teacher')}>Ask a teacher</Button>
        </div>
      )}
      <Dialog open={open === 'write'} title="Write a better answer" onClose={close}>
        <WriteForm
          traceId={trace.id}
          first={first}
          onCancel={close}
          onDone={() => {
            close();
            onChanged();
          }}
        />
      </Dialog>
      <RewriteDialog
        open={open === 'teacher'}
        projectId={projectId}
        chosen={{ trace_ids: [trace.id] }}
        count={1}
        onClose={close}
        onStarted={(run) => navigate(address(`/rewrites/${run.id}`, projectId))}
      />
    </Card>
  );
}

function writerOf({ writer, written_by }: BetterAnswer): string {
  if (writer === 'teacher') return `Written by the teacher ${written_by}`;
  return writer === 'feedback' ? `Sent by ${written_by}` : `Written by ${written_by}`;
}

function One(props: {
  answer: BetterAnswer;
  projectId: string;
  modelName: (modelId: string) => string;
  mayBuild: boolean;
  onChanged: () => void;
}) {
  const { answer, projectId, modelName, mayBuild, onChanged } = props;
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState<Decision | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const isUsed = answer.dataset_version_id !== null;

  async function decide(state: Decision) {
    setBusy(state);
    setProblem(null);
    try {
      await decideAnswer(answer.id, state);
      announce(SAID[state]);
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    }
    setBusy(null);
  }

  return (
    <article className="nx-stack" aria-label={writerOf(answer)}>
      <h3>
        {writerOf(answer)} <DecisionLabel state={answer.state} />{' '}
        {answer.is_worse && <StatusLabel tone="warn">Worse than the first</StatusLabel>}
      </h3>
      <p className="traces-text" dir="auto">
        {answer.text}
      </p>
      {answer.scores && (
        <p>
          The judge {modelName(answer.scores.judge)} gave the first answer{' '}
          {formatNumber(answer.scores.first)} and this one {formatNumber(answer.scores.new)}, of 10.
        </p>
      )}
      <p className="nx-hint">
        {formatDateTime(answer.made_at)}
        {answer.decided_by &&
          answer.decided_at &&
          `. ${answer.decided_by} decided on ${formatDateTime(answer.decided_at)}`}
        {answer.reason && `, because: ${answer.reason}`}
      </p>
      {isUsed && (
        <p>
          In the dataset{' '}
          <Link to={`/datasets/versions/${answer.dataset_version_id}?project=${projectId}`}>
            {answer.dataset_name}
          </Link>
        </p>
      )}
      {problem && <ErrorState problem={problem} compact />}
      {mayBuild && !isUsed && (
        <div className="traces-buttons">
          {answer.state !== 'accepted' && (
            <Button
              size="small"
              busy={busy === 'accepted'}
              onClick={() => (answer.is_worse ? setAsking(true) : void decide('accepted'))}
            >
              Accept
            </Button>
          )}
          {answer.state !== 'rejected' && (
            <Button size="small" busy={busy === 'rejected'} onClick={() => void decide('rejected')}>
              Reject
            </Button>
          )}
        </div>
      )}
      <Dialog
        open={asking}
        title="Accept an answer that the judge found worse"
        size="small"
        onClose={() => setAsking(false)}
      >
        <WhyForm
          answerId={answer.id}
          onCancel={() => setAsking(false)}
          onDone={() => {
            setAsking(false);
            onChanged();
          }}
        />
      </Dialog>
    </article>
  );
}

const SAID: Record<Decision, string> = {
  accepted: 'The answer was accepted.',
  rejected: 'The answer was rejected.',
  waiting: 'The answer waits again.',
};

function WhyForm(props: { answerId: string; onDone: () => void; onCancel: () => void }) {
  const { answerId, onDone, onCancel } = props;
  const form = useForm({
    initial: { reason: '' },
    validate: ({ reason }) => ({ reason: reason.trim() ? null : 'Say why it is better.' }),
    onSubmit: async ({ reason }) => {
      await decideAnswer(answerId, 'accepted', reason.trim());
      announce(SAID.accepted);
      onDone();
    },
  });
  return (
    <Form form={form} submitLabel="Accept it" onCancel={onCancel}>
      <TextField
        label="Why it is better"
        hint="A judge can be wrong. Your reason stays with the answer."
        maxLength={200}
        {...form.field('reason')}
      />
    </Form>
  );
}

function WriteForm(props: {
  traceId: string;
  first: string;
  onDone: () => void;
  onCancel: () => void;
}) {
  const { traceId, first, onDone, onCancel } = props;
  const form = useForm({
    initial: { text: first, accept: true },
    validate: ({ text }) => ({
      text: !text.trim()
        ? 'Write the answer.'
        : text.trim() === first.trim()
          ? 'This is still the first answer. Change it.'
          : null,
    }),
    onSubmit: async ({ text, accept }) => {
      await writeAnswer(traceId, text.trim(), accept);
      announce('The new answer was saved.');
      onDone();
    },
  });
  return (
    <Form form={form} submitLabel="Save the answer" onCancel={onCancel}>
      <TextAreaField
        label="Better answer"
        hint="The app removes the personal data that it finds before it stores the answer."
        rows={10}
        {...form.field('text')}
      />
      <CheckboxField
        label="Accept it at once"
        hint="Then it can go into a dataset. Otherwise it waits for a second person."
        {...form.check('accept')}
      />
    </Form>
  );
}
