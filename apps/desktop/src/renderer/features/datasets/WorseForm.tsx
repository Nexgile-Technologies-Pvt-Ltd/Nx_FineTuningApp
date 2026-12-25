/** Make pairs of a better and a worse answer: a teacher writes the worse one, or a reviewer did. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  CheckboxField,
  ErrorState,
  Notice,
  plural,
  RadioField,
  SelectField,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import {
  type Mistake,
  useAction,
  type Version,
  type WorsePreview,
  type WorseSettings,
} from './api';
import { Estimate } from './Estimate';
import { MISTAKE, messageText, versionName } from './labels';
import { type ChosenModel, ModelField } from './ModelField';

const MISTAKES = Object.keys(MISTAKE) as Mistake[];
const COUNTS = ['1', '2', '3'] as const;

function PreviewAnswers({ preview }: { preview: WorsePreview }) {
  return (
    <ol className="ds-trail" aria-label="Answers of the preview">
      {preview.answers.map((answer) => (
        <li key={answer.row_id} className="nx-stack">
          {answer.messages.map((message, index) => (
            <p key={`${index}-${message.role}`} className="ds-text" dir="auto">
              {index === answer.messages.length - 1 ? (
                <>
                  <strong>Better answer:</strong> {messageText(message)}
                </>
              ) : (
                messageText(message)
              )}
            </p>
          ))}
          {answer.failure && <Notice tone="bad">{answer.failure}</Notice>}
          {!answer.failure && answer.worse.length === 0 && (
            <p>No worse answer. None of the chosen mistakes fits here, and that is fine.</p>
          )}
          {answer.worse.map((worse) => (
            <div key={worse.answer} className="ds-quote">
              <p className="ds-text" dir="auto">
                <strong>Worse answer:</strong> {worse.answer}
              </p>
              <p dir="auto">
                {worse.mistake && `${MISTAKE[worse.mistake]}. `}
                {worse.reason}
              </p>
            </div>
          ))}
        </li>
      ))}
    </ol>
  );
}

function ByTeacher(props: { version: Version; source: Version; onStarted: () => void }) {
  const { version, source, onStarted } = props;
  const [model, setModel] = useState<ChosenModel | null>(null);
  const [mistakes, setMistakes] = useState<ReadonlySet<Mistake>>(new Set(MISTAKES));
  const [count, setCount] = useState<(typeof COUNTS)[number]>('1');
  const [skipUsed, setSkipUsed] = useState(true);
  const [preview, setPreview] = useState<WorsePreview | null>(null);
  const action = useAction();
  const wrong = !model
    ? 'Choose a teacher first.'
    : model.allowed !== true
      ? 'The licence gate has not allowed this teacher.'
      : mistakes.size === 0
        ? 'Choose at least one kind of mistake.'
        : null;

  // A preview speaks for the settings that it was made with, and for no others.
  const change = <T,>(set: (value: T) => void) => {
    return (value: T) => {
      set(value);
      setPreview(null);
    };
  };
  const toggle = (kind: Mistake, on: boolean) =>
    change(setMistakes)(new Set(MISTAKES.filter((it) => (it === kind ? on : mistakes.has(it)))));
  const request = () => ({
    params: { path: { version_id: version.id } },
    body: {
      model_id: model?.id ?? '',
      source_version_id: source.id,
      mistakes: [...mistakes],
      per_prompt: Number(count),
      skip_used: skipUsed,
    } satisfies WorseSettings,
  });

  return (
    <div className="nx-stack">
      <ModelField
        label="Teacher"
        hint="The model that puts a mistake into each good answer. Its terms have to allow this."
        purpose="teacher"
        projectId={version.project_id}
        lineId={version.line_id}
        value={model}
        onChange={(next) => {
          if (next?.id !== model?.id) setPreview(null);
          setModel(next);
        }}
      />
      <fieldset className="nx-field nx-fieldset">
        <legend className="nx-label">Mistakes in the worse answers</legend>
        <div className="ds-choices">
          {MISTAKES.map((kind) => (
            <CheckboxField
              key={kind}
              label={MISTAKE[kind]}
              checked={mistakes.has(kind)}
              onChange={(on) => toggle(kind, on)}
            />
          ))}
        </div>
      </fieldset>
      <SelectField
        label="Worse answers for each question, at most"
        hint="More than three pairs for one question would teach the model that question by heart."
        options={COUNTS.map((value) => ({ value, label: value }))}
        value={count}
        onChange={change(setCount)}
      />
      <CheckboxField
        label="Leave out questions that already have a pair in this draft"
        checked={skipUsed}
        onChange={change(setSkipUsed)}
      />
      {action.problem && <ErrorState problem={action.problem} compact />}
      <div className="nx-row">
        <Button
          busy={action.busy}
          blockedReason={wrong}
          onClick={() =>
            void action.run(async () => {
              setPreview(
                await unwrap(
                  engine.POST(
                    '/api/v1/datasets/versions/{version_id}/worse-answers/preview',
                    request(),
                  ),
                ),
              );
              announce('The preview is ready.');
            })
          }
        >
          Try five answers
        </Button>
        <Button
          variant="primary"
          busy={action.busy}
          blockedReason={wrong ?? (preview ? null : 'Try five answers first, to see the cost.')}
          onClick={() =>
            void action.run(async () => {
              await unwrap(
                engine.POST('/api/v1/datasets/versions/{version_id}/worse-answers', request()),
              );
              setPreview(null);
              announce('The run has started.');
              onStarted();
            })
          }
        >
          {preview
            ? `Write worse answers for ${plural(preview.estimate.steps, 'question', 'questions')}`
            : 'Write worse answers'}
        </Button>
      </div>
      {preview && (
        <section className="nx-stack" aria-label="Preview of the worse answers">
          <Estimate
            estimate={preview.estimate}
            steps={{ title: 'Questions', one: 'question', many: 'questions' }}
            warnings={preview.warnings}
          />
          <PreviewAnswers preview={preview} />
        </section>
      )}
    </div>
  );
}

function ByReviewers(props: { version: Version; source: Version; onAdded: () => void }) {
  const { version, source, onAdded } = props;
  const [result, setResult] = useState<string | null>(null);
  const action = useAction();
  return (
    <div className="nx-stack">
      <p>
        When a reviewer edited an answer, the new answer becomes the better one and the original the
        worse one. The reason is what the reviewer said.
      </p>
      {action.problem && <ErrorState problem={action.problem} compact />}
      {result && <Notice tone="good">{result}</Notice>}
      <div className="nx-row">
        <Button
          variant="primary"
          busy={action.busy}
          onClick={() =>
            void action.run(async () => {
              setResult(null);
              const done = await unwrap(
                engine.POST('/api/v1/datasets/versions/{version_id}/edits-as-pairs', {
                  params: { path: { version_id: version.id } },
                  body: { source_version_id: source.id },
                }),
              );
              const words = [
                `${plural(done.added, 'pair was', 'pairs were')} added.`,
                done.already_there > 0 &&
                  `${plural(done.already_there, 'edit is', 'edits are')} there as a pair already.`,
                done.other_question > 0 &&
                  `${plural(done.other_question, 'edit', 'edits')} also changed the question, so the two answers do not belong together.`,
              ];
              const said = words.filter(Boolean).join(' ');
              setResult(said);
              announce(said);
              if (done.added > 0) onAdded();
            })
          }
        >
          Turn edits into pairs
        </Button>
      </div>
    </div>
  );
}

export function WorseForm(props: { version: Version; onStarted: () => void; onAdded: () => void }) {
  const { version } = props;
  const [from, setFrom] = useState<'teacher' | 'reviewers'>('teacher');
  const [sourceId, setSourceId] = useState(version.id);
  const versions = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions', {
          params: { query: { project_id: version.project_id, limit: 200 } },
          signal,
        }),
      ),
    [version.project_id],
  );
  const others =
    versions.status === 'ready'
      ? versions.data.items.filter((it) => it.id !== version.id && it.kinds.includes('chat'))
      : [];
  const source = others.find((it) => it.id === sourceId) ?? version;
  return (
    <div className="nx-stack">
      <p>
        Preference tuning shows a model two answers to the same question, and which one is better.
      </p>
      {versions.status === 'error' && <ErrorState problem={versions.problem} compact />}
      <SelectField
        label="Take the good answers from"
        hint="Only the training side is used, so that no test question comes back in training."
        options={[
          { value: version.id, label: 'This draft' },
          ...others.map((it) => ({ value: it.id, label: versionName(it) })),
        ]}
        value={source.id}
        onChange={setSourceId}
      />
      <RadioField
        label="Take the worse answers from"
        inline
        options={[
          { value: 'teacher', label: 'A teacher model' },
          { value: 'reviewers', label: 'What reviewers changed' },
        ]}
        value={from}
        onChange={setFrom}
      />
      {from === 'teacher' ? (
        <ByTeacher key={source.id} version={version} source={source} onStarted={props.onStarted} />
      ) : (
        <ByReviewers key={source.id} version={version} source={source} onAdded={props.onAdded} />
      )}
    </div>
  );
}
