/** Keep a question of the test chat: as a test case, or as an example to learn from. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Dialog,
  EmptyState,
  Form,
  Load,
  Notice,
  RadioField,
  SelectField,
  TextAreaField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { type Chat, type ChatTurn, SIDES, type Side } from './words';

interface SaveProps {
  chat: Chat;
  turn: ChatTurn;
  number: number;
  onClose: () => void;
}

/** What was said before, as the tuned version saw it. */
function historyOf(chat: Chat, number: number): { role: 'user' | 'assistant'; content: string }[] {
  return chat.turns
    .slice(0, number)
    .filter((turn) => turn.tuned.text)
    .flatMap((turn) => [
      { role: 'user', content: turn.question },
      { role: 'assistant', content: turn.tuned.text },
    ]);
}

// --- a test case ---

interface SavedCase {
  id: string;
  name: string;
  /** Cases of the set that are also in the training data. Null means: not compared. */
  overlaps: number | null;
}

function overlapWords(overlaps: number | null): string {
  if (overlaps === null) return 'It was not compared with the training data yet.';
  if (overlaps === 0) return 'The training data does not have this question.';
  const cases = overlaps === 1 ? 'one case' : `${overlaps} cases`;
  return `The training data has the same text as ${cases} of this test set. A model can know such an answer by heart, so the case proves nothing. Take it out of one of the two.`;
}

export function SaveCase(props: SaveProps) {
  const { chat, onClose } = props;
  const [saved, setSaved] = useState<SavedCase | null>(null);
  const sets = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/test-sets', {
          params: { query: { line_id: chat.line_id } },
          signal,
        }),
      ),
    [chat.line_id],
  );
  return (
    <Dialog open title="Save as test case" onClose={onClose}>
      {saved ? (
        <>
          <Notice
            tone={saved.overlaps ? 'warn' : 'good'}
            title={`Saved in “${saved.name}”, in a new version of the test set.`}
          >
            {overlapWords(saved.overlaps)}
          </Notice>
          <div className="sv-foot sv-after">
            <Button onClick={onClose}>Close</Button>
            <Link to={`/evaluation/test-sets/${saved.id}`}>Open the test set</Link>
          </div>
        </>
      ) : (
        <Load
          state={sets}
          loadingLabel="Loading test sets"
          isEmpty={({ items }) => items.every((it) => it.test_set.kind === 'safety')}
          whenEmpty={
            <EmptyState title="This model line has no test set yet">
              Make one under <Link to="/evaluation">Evaluation</Link>, then come back.
            </EmptyState>
          }
        >
          {({ items }) => (
            <CaseForm
              {...props}
              sets={items.map((it) => it.test_set).filter((it) => it.kind !== 'safety')}
              onSaved={setSaved}
            />
          )}
        </Load>
      )}
    </Dialog>
  );
}

function CaseForm(
  props: SaveProps & {
    sets: { id: string; name: string; version: number }[];
    onSaved: (saved: SavedCase) => void;
  },
) {
  const { chat, turn, number, sets, onSaved, onClose } = props;
  const form = useForm({
    initial: { set: sets[0]?.id ?? '', question: turn.question, reference: '' },
    validate: (values) => ({
      question: values.question.trim() ? null : 'Enter the question.',
    }),
    onSubmit: async (values) => {
      const set = sets.find((it) => it.id === values.set);
      if (!set) return;
      const params = { path: { test_set_id: set.id } };
      await unwrap(
        engine.POST('/api/v1/evaluation/test-sets/{test_set_id}/versions', {
          params,
          body: {
            base_version: set.version,
            reason: `One case from a test chat with ${chat.tuned.name}`,
            put_in_use: true,
            drop_blind: false,
            clear_system_prompt: false,
            add: [
              {
                question: values.question,
                reference: values.reference.trim() || null,
                history: historyOf(chat, number),
                slice: 'not assigned',
                importance: 'normal',
                critical: false,
                blind: false,
              },
            ],
          },
        }),
      );
      const info = await unwrap(
        engine.GET('/api/v1/evaluation/test-sets/{test_set_id}', { params }),
      );
      announce('The test case was saved.');
      onSaved({ id: set.id, name: set.name, overlaps: info.overlapping_cases });
    },
  });
  return (
    <Form form={form} submitLabel="Save test case" onCancel={onClose}>
      <SelectField
        label="Test set"
        options={sets.map((it) => ({ value: it.id, label: it.name }))}
        {...form.field('set')}
      />
      <TextAreaField label="Question" {...form.field('question')} />
      <TextAreaField
        label="Right answer"
        optional
        hint="Take it from your source, and not from one of the two models."
        {...form.field('reference')}
      />
    </Form>
  );
}

// --- a training example ---

const NEW = 'new';

export function SaveExample(props: SaveProps) {
  const { chat, onClose } = props;
  const [saved, setSaved] = useState<string | null>(null);
  const versions = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions', {
          params: { query: { line_id: chat.line_id, limit: 200 } },
          signal,
        }),
      ),
    [chat.line_id],
  );
  return (
    <Dialog open title="Save as training example" onClose={onClose}>
      {saved ? (
        <>
          <Notice tone="good" title="Saved in the draft of the dataset.">
            A model learns from it after you freeze the draft and start a training run.
          </Notice>
          <div className="sv-foot sv-after">
            <Button onClick={onClose}>Close</Button>
            <Link to={`/datasets/versions/${saved}`}>Open the draft</Link>
          </div>
        </>
      ) : (
        <Load state={versions} loadingLabel="Loading datasets">
          {({ items }) => (
            <ExampleForm
              {...props}
              drafts={items.filter(
                (it) => it.state === 'draft' && !it.kinds.includes('preference'),
              )}
              onSaved={setSaved}
            />
          )}
        </Load>
      )}
    </Dialog>
  );
}

function ExampleForm(
  props: SaveProps & {
    drafts: { id: string; dataset_name: string; number: number }[];
    onSaved: (versionId: string) => void;
  },
) {
  const { chat, turn, number, drafts, onSaved, onClose } = props;
  const form = useForm<{
    draft: string;
    name: string;
    source: Side | 'own';
    answer: string;
  }>({
    initial: { draft: drafts[0]?.id ?? NEW, name: '', source: 'own', answer: '' },
    validate: (values) => ({
      name: values.draft === NEW && !values.name.trim() ? 'Enter a name.' : null,
      answer: values.answer.trim() ? null : 'Enter the answer that the model should give.',
    }),
    onSubmit: async (values) => {
      let draft = values.draft;
      if (draft === NEW) {
        const made = await unwrap(
          engine.POST('/api/v1/datasets/versions', {
            body: { project_id: chat.project_id, line_id: chat.line_id, name: values.name },
          }),
        );
        draft = made.id;
      }
      await unwrap(
        engine.POST('/api/v1/serving/chats/{chat_id}/turns/{number}/example', {
          params: { path: { chat_id: chat.id, number } },
          body: {
            dataset_version_id: draft,
            answer: values.answer,
            source: values.source === 'own' ? null : values.source,
          },
        }),
      );
      announce('The training example was saved.');
      onSaved(draft);
    },
  });

  function choose(source: Side | 'own') {
    form.set('source', source);
    form.set('answer', source === 'own' ? '' : turn[source].text);
  }

  const missing = (side: Side) => (turn[side].text ? {} : { blockedReason: 'It gave no answer.' });
  return (
    <Form form={form} submitLabel="Save training example" onCancel={onClose}>
      <SelectField
        label="Dataset"
        hint="Only drafts can still change."
        options={[
          ...drafts.map((it) => ({
            value: it.id,
            label: `${it.dataset_name}, version ${it.number}`,
          })),
          { value: NEW, label: 'A new dataset' },
        ]}
        {...form.field('draft')}
      />
      {form.values.draft === NEW && (
        <TextField label="Name of the new dataset" {...form.field('name')} />
      )}
      <RadioField<Side | 'own'>
        label="Start from"
        value={form.values.source}
        onChange={choose}
        options={[
          { value: 'own', label: 'My own answer' },
          {
            value: 'tuned',
            label: `The answer of the ${SIDES.tuned.toLowerCase()}`,
            ...missing('tuned'),
          },
          {
            value: 'base',
            label: `The answer of the ${SIDES.base.toLowerCase()}`,
            ...missing('base'),
          },
        ]}
        hint="An answer of a model is noted as such, also after you correct it."
      />
      <TextAreaField
        label="Good answer"
        hint="The model learns to answer like this. Read every word."
        rows={8}
        {...form.field('answer')}
      />
    </Form>
  );
}
