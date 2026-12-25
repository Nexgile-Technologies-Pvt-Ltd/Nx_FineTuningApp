/** The form for a training, and a field that shows what a router model says to a question. */
import { unwrap } from '@nexgile/api-client';
import {
  DataTable,
  Dialog,
  Form,
  formatNumber,
  Notice,
  NumberField,
  parseNumber,
  TextAreaField,
  UnsavedProvider,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { percentOf } from './confidence';
import { money } from './prices';
import { type Answer, answerWords, type RouterModel, type RouterModelTask } from './routerModel';

const MAX_QUESTION = 20_000;

export function TrainDialog(props: {
  task: RouterModelTask | null;
  onClose: () => void;
  onStarted: () => void;
}) {
  const { task } = props;
  return (
    <Dialog
      open={task !== null}
      title={`Train a router model for “${task?.task ?? ''}”`}
      onClose={props.onClose}
    >
      {task && <TrainForm {...props} task={task} />}
    </Dialog>
  );
}

function TrainForm(props: { task: RouterModelTask; onClose: () => void; onStarted: () => void }) {
  const { task, onClose, onStarted } = props;
  const before = task.newest?.wrong;
  const currency = task.currency ?? before?.currency ?? 'USD';
  const form = useForm({
    initial: { wrong: before ? String(Number(before.amount_micros) / 1_000_000) : '' },
    validate: ({ wrong }) => ({
      wrong: (parseNumber(wrong) ?? 0) > 0 ? null : 'Enter an amount above zero.',
    }),
    onSubmit: async ({ wrong }) => {
      const micros = Math.round((parseNumber(wrong) ?? 0) * 1_000_000);
      await unwrap(
        engine.POST('/api/v1/router/router-models', {
          body: { task: task.task, wrong: { amount_micros: String(micros), currency } },
        }),
      );
      onStarted();
    },
  });
  return (
    <Form form={form} submitLabel="Start the training" onCancel={onClose}>
      <p>
        It learns from {formatNumber(task.cases)} test cases. One in three is kept back for the
        exam. The training asks no model, so it costs nothing, and it changes no decision until you
        turn the router model on.
      </p>
      <NumberField
        label="What one wrong answer costs you"
        unit={currency}
        hint="For example the time that a person needs to repair it. An estimate is enough. The higher it is, the more often the router model takes a dear model that is right."
        {...form.field('wrong')}
      />
    </Form>
  );
}

/** What stands in this form is only tried. Leaving the screen needs no question. */
const NOTHING_TO_SAVE = { set: () => {} };

export function QuestionField({ model }: { model: RouterModel }) {
  return (
    <UnsavedProvider registry={NOTHING_TO_SAVE}>
      <Question model={model} />
    </UnsavedProvider>
  );
}

function Question({ model }: { model: RouterModel }) {
  const [answer, setAnswer] = useState<Answer | null>(null);
  const form = useForm({
    initial: { question: '' },
    validate: ({ question }) => ({
      question: !question.trim()
        ? 'Write a question.'
        : question.length > MAX_QUESTION
          ? `Use at most ${formatNumber(MAX_QUESTION)} characters.`
          : null,
    }),
    onSubmit: async ({ question }) => {
      setAnswer(null);
      setAnswer(
        await unwrap(
          engine.POST('/api/v1/router/router-models/{learned_id}/questions', {
            params: { path: { learned_id: model.id } },
            body: { question },
          }),
        ),
      );
    },
  });
  return (
    <section className="nx-stack" aria-label={`Try a question of ${model.task}`}>
      <Form form={form} submitLabel="Show who would answer">
        <TextAreaField
          label="Try a question"
          hint="No model gets it, and the app does not store it."
          rows={3}
          {...form.field('question')}
        />
      </Form>
      {answer && <AnswerView answer={answer} />}
    </section>
  );
}

function AnswerView({ answer }: { answer: Answer }) {
  const { title, why } = answerWords(answer);
  return (
    <>
      <Notice tone="info" title={title}>
        {why}
      </Notice>
      <DataTable
        label="What it expects of each model"
        layout="fit"
        rows={answer.guesses}
        rowId={(row) => row.target_id}
        columns={[
          { id: 'name', header: 'Model', cell: (row) => row.name, grow: 2 },
          {
            id: 'good',
            header: 'Chance of a good answer',
            align: 'end',
            cell: (row) => percentOf(row.good_percent),
          },
          {
            id: 'cost',
            header: 'Price of 1,000',
            align: 'end',
            cell: (row) => money(row.answers_cost),
          },
          {
            id: 'whole',
            header: 'With mistakes',
            align: 'end',
            cell: (row) => money(row.whole_cost),
          },
        ]}
      />
    </>
  );
}
