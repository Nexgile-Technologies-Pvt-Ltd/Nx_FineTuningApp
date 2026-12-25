/** What a person can do about the answers: pause, go on, raise the budget, or use what is there. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Dialog,
  ErrorState,
  Form,
  formatMoney,
  formatNumber,
  NumberField,
  plural,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { useFirstOpenPath } from '../../app/open-paths';
import { type AnswersView, type Run, useAction } from './data';
import { toAmount } from './values';

const GO_ON: Record<string, string> = {
  many_rejected: 'Go on in spite of it',
  paused: 'Go on',
  training_ended: 'Train again',
  check_stopped: 'Go on with the check',
};

export function WhatNow(props: { run: Run; answers: AnswersView; onChanged: () => void }) {
  const { run, answers, onChanged } = props;
  const action = useAction();
  const [raising, setRaising] = useState(false);
  const gates = useFirstOpenPath()('/registry/gates');
  const params = { path: { run_id: run.id } };
  const act = (change: () => Promise<unknown>) =>
    void action.run(async () => {
      await change();
      onChanged();
    });
  const code = run.code ?? '';
  const noMoney = code === 'llm.budget_refused';
  const asksForDecision = code === 'registry.gate_open';

  const buttons = [
    run.state === 'running' && run.step === 'answers' && answers.there < answers.total && (
      <Button
        key="pause"
        icon="pause"
        busy={action.busy}
        onClick={() =>
          act(() => unwrap(engine.POST('/api/v1/distill/runs/{run_id}/pause', { params })))
        }
      >
        Pause
      </Button>
    ),
    asksForDecision && gates && (
      <Link key="gate" to={gates}>
        Open the decisions that are waiting
      </Link>
    ),
    answers.can_go_on && noMoney && (
      <Button key="budget" variant="primary" onClick={() => setRaising(true)}>
        Raise the budget
      </Button>
    ),
    answers.can_go_on && !noMoney && !asksForDecision && (
      <Button
        key="go-on"
        variant="primary"
        icon="play"
        busy={action.busy}
        onClick={() =>
          act(() =>
            unwrap(engine.POST('/api/v1/distill/runs/{run_id}/go-on', { params, body: {} })),
          )
        }
      >
        {GO_ON[code] ?? 'Try again'}
      </Button>
    ),
    answers.can_use_answers_so_far && (
      <Button
        key="use"
        busy={action.busy}
        onClick={() =>
          act(() =>
            unwrap(engine.POST('/api/v1/distill/runs/{run_id}/use-answers-so-far', { params })),
          )
        }
      >
        Train with the {plural(answers.kept, 'answer', 'answers')} so far
      </Button>
    ),
  ].filter(Boolean);

  // The report has its own buttons.
  if (buttons.length === 0 || run.step === 'report') return null;
  return (
    <>
      <div className="ds-actions">{buttons}</div>
      {action.problem && <ErrorState problem={action.problem} compact />}
      <Dialog
        open={raising}
        title="Raise the budget"
        size="small"
        onClose={() => setRaising(false)}
      >
        <BudgetForm
          run={run}
          answers={answers}
          onCancel={() => setRaising(false)}
          onSaved={() => {
            setRaising(false);
            onChanged();
          }}
        />
      </Dialog>
    </>
  );
}

function BudgetForm(props: {
  run: Run;
  answers: AnswersView;
  onCancel: () => void;
  onSaved: () => void;
}) {
  const { run, answers } = props;
  const { budget } = run.estimate;
  const now = Number(budget.amount_micros);
  const form = useForm({
    initial: { amount: '' },
    validate: ({ amount }) => {
      const value = toAmount(amount);
      return {
        amount:
          value === null || Number(value) * 1e6 <= now
            ? `Enter more than ${formatMoney(now, budget.currency)}.`
            : null,
      };
    },
    onSubmit: async ({ amount }) => {
      await unwrap(
        engine.POST('/api/v1/distill/runs/{run_id}/go-on', {
          params: { path: { run_id: run.id } },
          body: { budget: toAmount(amount) },
        }),
      );
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Raise it and go on" onCancel={props.onCancel}>
      <p>
        The budget is {formatMoney(now, budget.currency)} now, and{' '}
        {formatNumber(answers.total - answers.there)} of {formatNumber(answers.total)} answers are
        still to come. The training is paid from it too.
      </p>
      <NumberField
        label="New budget for the whole distillation"
        unit={budget.currency}
        hint="All of it together, with what was spent already."
        {...form.field('amount')}
      />
    </Form>
  );
}
