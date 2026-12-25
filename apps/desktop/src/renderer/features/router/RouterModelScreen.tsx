/** A model that chooses the model, trained with your own test results (RTR-15). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ConfirmDialog,
  DataTable,
  EmptyState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  plural,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useRights } from '../../app/rights';
import { percentOf } from './confidence';
import { useDecision } from './Decision';
import { money } from './prices';
import { projectOf, RouterFrame, useEvery } from './RouterFrame';
import { QuestionField, TrainDialog } from './RouterModelForms';
import {
  changeWords,
  type Exam,
  type RouterModel,
  type RouterModels,
  type RouterModelTask,
  requestsOf,
  resultOf,
  rulesOf,
  sharesOf,
  stateOf,
  unseenBy,
  whyNotOn,
} from './routerModel';

/** What a person wants to do with a task. */
type Wish =
  { what: 'train'; task: RouterModelTask } | { what: 'on' | 'off'; model: RouterModel } | null;

export function RouterModelScreen(props: ScreenProps) {
  const [wish, setWish] = useState<Wish>(null);
  const found = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/router-models', { signal })),
    [],
  );
  const reload = found.status === 'ready' ? found.reload : null;
  const runs =
    found.status === 'ready' && found.data.tasks.some((task) => task.newest?.state === 'running');
  useEvery(runs ? 2 : 30, reload);
  const close = () => setWish(null);
  const { notice, orWait } = useDecision();

  return (
    <RouterFrame active="/router/router-model" projectId={projectOf(props)}>
      <Card title="Let your test results choose the model">
        <div className="nx-stack">
          <p>
            For a task with easy and hard questions, no single model is the best choice. A router
            model reads each question and guesses which model answers it well for the least money.
            It learns that from the test results of your models.
          </p>
          <p className="nx-hint">
            It runs on this computer and needs no GPU. The hard limits always count first, and a
            model that has not passed the tests of a task never gets it. The router model only
            decides where it beat the rule on cases that it had not seen.
          </p>
        </div>
      </Card>
      {notice}
      <Load
        state={found}
        loadingLabel="Loading the router models"
        isEmpty={(data) => data.tasks.length === 0}
        whenEmpty={
          <EmptyState title="The policy has no tasks yet">
            Add a task with its model line to the <Link to="/router/policy">policy</Link>. The
            router model learns from the test results of this line.
          </EmptyState>
        }
      >
        {(data) =>
          data.tasks.map((task) => (
            <TaskCard key={task.task} task={task} found={data} onWish={setWish} />
          ))
        }
      </Load>
      <TrainDialog
        task={wish?.what === 'train' ? wish.task : null}
        onClose={close}
        onStarted={() => {
          close();
          reload?.();
        }}
      />
      {wish !== null && wish.what !== 'train' && (
        <SwitchDialog
          model={wish.model}
          on={wish.what === 'on'}
          onClose={close}
          onSwitch={async (step) => {
            if (await orWait(step)) reload?.();
          }}
        />
      )}
    </RouterFrame>
  );
}

interface TaskProps {
  task: RouterModelTask;
  found: RouterModels;
  onWish: (wish: Wish) => void;
}

function TaskCard(props: TaskProps) {
  const { task } = props;
  const { newest, active } = task;
  const older = active !== null && active.id !== newest?.id ? active : null;
  return (
    <Card title={task.task} actions={<Actions {...props} />}>
      <div className="nx-stack">
        <Material {...props} />
        {newest && (
          <>
            {older && <h3>The newest training</h3>}
            <Trained model={newest} task={task} />
          </>
        )}
        {older && (
          <>
            <h3>The router model that is on</h3>
            <Trained model={older} task={task} />
          </>
        )}
      </div>
    </Card>
  );
}

function Actions({ task, onWish }: TaskProps) {
  const can = useRights();
  const { newest, active } = task;
  const running = newest?.state === 'running';
  return (
    <>
      {can('approve', null) && active && (
        <Button
          aria-label={`Turn off the router model for ${task.task}`}
          onClick={() => onWish({ what: 'off', model: active })}
        >
          Turn off
        </Button>
      )}
      {can('approve', null) && newest?.state === 'done' && !newest.is_on && (
        <Button
          variant="primary"
          aria-label={`Turn on the router model for ${task.task}`}
          blockedReason={whyNotOn(newest)}
          onClick={() => onWish({ what: 'on', model: newest })}
        >
          Turn on
        </Button>
      )}
      {can('build', null) && (
        <Button
          aria-label={`Train a router model for ${task.task}`}
          blockedReason={
            running
              ? 'A training of this task runs already.'
              : task.missing.length > 0
                ? 'Too few test results. The card says what is missing.'
                : null
          }
          onClick={() => onWish({ what: 'train', task })}
        >
          {newest ? 'Train again' : 'Train'}
        </Button>
      )}
    </>
  );
}

/** What there is to learn from, and what is missing. */
function Material({ task, found }: TaskProps) {
  const ready = task.models.filter((one) => one.problem === null);
  const waiting = task.models.filter((one) => one.problem !== null);
  return (
    <>
      <KeyValueList
        items={[
          { label: 'State', value: <State model={task.active ?? task.newest} /> },
          {
            label: 'Models with results',
            value: ready.map((one) => one.name).join(', ') || 'None',
          },
          ...(task.test_set_name !== null
            ? [
                {
                  label: 'Test set',
                  value: (
                    <>
                      “{task.test_set_name}”, version {task.test_set_version}
                      <p className="nx-hint">
                        {plural(task.cases, 'case', 'cases')} that all of these models have
                        answered. In {formatNumber(task.different)} of them, some models are right
                        and others are not. Only from these can it learn a difference.
                      </p>
                    </>
                  ),
                },
              ]
            : []),
        ]}
      />
      {task.missing.length > 0 && (
        <Notice
          tone="info"
          title={
            task.newest
              ? 'Another training is not possible now.'
              : 'There are too few test results for a router model.'
          }
          action={<Link to="/evaluation">Open the test sets</Link>}
        >
          <ul>
            {task.missing.map((words) => (
              <li key={words}>{words}</li>
            ))}
          </ul>
          A training needs {formatNumber(found.least_cases)} cases,{' '}
          {formatNumber(found.least_different)} of them with a difference, and{' '}
          {formatNumber(found.least_models)} models.
        </Notice>
      )}
      {waiting.length > 0 && (
        <DataTable
          label={`Models that do not take part in ${task.task}`}
          layout="fit"
          rows={waiting}
          rowId={(row) => row.target_id}
          columns={[
            { id: 'name', header: 'Does not take part yet', cell: (row) => row.name, grow: 2 },
            { id: 'why', header: 'Why', cell: (row) => row.problem, grow: 4 },
          ]}
        />
      )}
    </>
  );
}

function State({ model }: { model: RouterModel | null }) {
  const { tone, words } = stateOf(model);
  return (
    <>
      <StatusLabel tone={tone}>{words}</StatusLabel>
      {model?.is_on && (
        <p className="nx-hint">
          Since {formatDateTime(model.turned_on_at)}, by {model.turned_on_by}
        </p>
      )}
    </>
  );
}

/** One training: its exam, what it does now, and a field to try it. */
function Trained({ model, task }: { model: RouterModel; task: RouterModelTask }) {
  if (model.state === 'running') {
    return (
      <Notice tone="info" title="The router model learns now.">
        It takes a few minutes at most. The training asks no model, so it costs nothing. It is in
        the list of jobs, too.
      </Notice>
    );
  }
  if (model.state === 'failed') {
    return (
      <Notice tone="bad" title={model.problem ?? 'The training ended early.'}>
        {model.next_step}
      </Notice>
    );
  }
  const unseen = unseenBy(model, task);
  return (
    <>
      {model.is_on && model.moves_in_steps && (
        <Notice
          tone="info"
          title="It rests while this task moves to another model in steps."
          action={<Link to="/router/moves">Open the moves</Link>}
        >
          Each step needs its own share of the requests. When the move has ended, the router model
          decides again.
        </Notice>
      )}
      {model.use && <Changes model={model} />}
      {unseen.length > 0 && (
        <Notice tone="info" title={`It does not know ${unseen.map((n) => `“${n}”`).join(', ')}.`}>
          This model has its test results now, but it came after the training. While the router
          model is on, the new model only answers when the others cannot. Train again to let it take
          part.
        </Notice>
      )}
      <p className="nx-hint">
        Trained on {formatDateTime(model.finished_at)} by {model.started_by} with version{' '}
        {model.test_set_version} of the test set: {formatNumber(model.cases - model.exam_cases)}{' '}
        cases to learn from, and {formatNumber(model.exam_cases)} others for the exam. One wrong
        answer counts as {money(model.wrong)}.
      </p>
      {model.exams.length === 0 ? (
        <Notice tone="warn" title="No rule lets it choose now.">
          It chooses between the models of a rule. In the active policy, no rule of this task has
          two models that it knows and that have passed the tests.
        </Notice>
      ) : (
        model.exams.map((exam) => <ExamTable key={keyOf(exam)} exam={exam} />)
      )}
      {model.use && model.use.requests > 0 && <Use use={model.use} />}
      {model.exams.length > 0 && <QuestionField model={model} />}
    </>
  );
}

const keyOf = (exam: Exam) =>
  [exam.rule_name, exam.data_class, exam.region, exam.user_group, ...exam.models].join('|');

function ExamTable({ exam }: { exam: Exam }) {
  const { tone, words, why } = resultOf(exam);
  const requests = requestsOf(exam);
  const rows = [
    { who: `The rule “${exam.rule_name}”`, way: exam.rule },
    { who: `Always “${exam.best_name}”, the best model`, way: exam.best },
    { who: 'The router model', way: exam.router },
  ];
  return (
    <section className="nx-stack" aria-label={`Exam against the rule ${exam.rule_name}`}>
      <div>
        <StatusLabel tone={tone}>{words}</StatusLabel> <span>{why}</span>
        {requests && <p className="nx-hint">{requests}.</p>}
      </div>
      <DataTable
        label={`The rule “${exam.rule_name}” and the router model on ${plural(exam.cases, 'case', 'cases')}`}
        layout="fit"
        rows={rows}
        rowId={(row) => row.who}
        columns={[
          { id: 'who', header: 'Who chooses', grow: 3, cell: (row) => row.who },
          {
            id: 'right',
            header: 'Good answers',
            align: 'end',
            cell: (row) => percentOf(row.way.right_percent),
          },
          {
            id: 'cost',
            header: 'Price of 1,000',
            align: 'end',
            cell: (row) => money(row.way.answers_cost),
          },
          {
            id: 'whole',
            header: 'With mistakes',
            align: 'end',
            cell: (row) => money(row.way.whole_cost),
          },
          {
            id: 'models',
            header: 'Who answers',
            grow: 3,
            cell: (row) => sharesOf(row.way).map((share) => <div key={share}>{share}</div>),
          },
        ]}
      />
      <p className="nx-hint">
        On {plural(exam.cases, 'case', 'cases')} that it had not seen. “With mistakes” adds what the
        wrong ones of 1,000 answers cost you. The router model has several votes, each trained with
        another part of the cases. In {percentOf(exam.decided_percent)} of the cases enough of them
        agreed. The rule decides the others.
      </p>
    </section>
  );
}

function Changes({ model }: { model: RouterModel }) {
  const changes = model.use?.changes ?? [];
  if (changes.length === 0) return null;
  return (
    <Notice
      tone="warn"
      title="The questions have changed. Check this router model again."
      action={<Link to="/evaluation">Open the test sets</Link>}
    >
      <ul>
        {changes.map((change) => (
          <li key={`${change.kind} ${change.name}`}>{changeWords(change)}</li>
        ))}
      </ul>
      The exam says little about such questions. Add some of them to the test set, test the models
      with it, and train again.
    </Notice>
  );
}

function Use({ use }: { use: NonNullable<RouterModel['use']> }) {
  return (
    <KeyValueList
      items={[
        {
          label: 'Newest requests since it is on',
          value: `${formatNumber(use.requests)}. It was sure enough to decide ${percentOf(use.decided_percent)} of them, and ${percentOf(use.familiar_percent)} are like the test cases`,
        },
        {
          label: 'Models that it wanted',
          value: sharesOf({ models: use.wanted }).join(', '),
        },
      ]}
    />
  );
}

function SwitchDialog(props: {
  model: RouterModel;
  on: boolean;
  onClose: () => void;
  onSwitch: (step: Promise<RouterModel>) => Promise<void>;
}) {
  const { model, on, onClose, onSwitch } = props;
  async function confirm() {
    const params = { path: { learned_id: model.id } };
    const step = unwrap(
      on
        ? engine.POST('/api/v1/router/router-models/{learned_id}/on', { params })
        : engine.POST('/api/v1/router/router-models/{learned_id}/off', { params }),
    );
    await onSwitch(step);
  }
  return (
    <ConfirmDialog
      open
      title={`Turn ${on ? 'on' : 'off'} the router model for “${model.task}”?`}
      confirmLabel={on ? 'Turn it on' : 'Turn it off'}
      onConfirm={confirm}
      onClose={onClose}
    >
      {on ? (
        <>
          <p>
            From the next request on, it chooses the model where this rule decided until now:{' '}
            {rulesOf(model)}. When it is not sure, the rule decides as before.
          </p>
          <p>
            The hard limits, the budgets and the models for hard cases stay as they are. You can
            turn it off at any time.
          </p>
        </>
      ) : (
        <p>
          The rules decide alone again, from the next request on. The training and its exam stay.
        </p>
      )}
    </ConfirmDialog>
  );
}
