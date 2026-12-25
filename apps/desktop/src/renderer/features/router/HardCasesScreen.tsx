/** How often a stronger model had to answer, why, at what cost, and if the signs are any good (RTR-14). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ConfirmDialog,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  NO_VALUE,
  Notice,
  plural,
  SelectField,
  SidePanel,
  StatusLabel,
  Toolbar,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useRights } from '../../app/rights';
import {
  type Checked,
  type Confidence,
  type HardCases,
  othersOf,
  percentOf,
  resultOf,
  signsOf,
  type TaskShare,
} from './confidence';
import { money } from './prices';
import { projectOf, RouterFrame, useEvery } from './RouterFrame';

const DAYS = [7, 30, 90, 365];

export function HardCasesScreen(props: ScreenProps) {
  const [days, setDays] = useState(30);
  const shares = useRequest(
    (signal) =>
      unwrap(engine.GET('/api/v1/router/hard-cases', { params: { query: { days } }, signal })),
    [days],
  );
  const confidence = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/confidence', { signal })),
    [],
  );
  const runs =
    confidence.status === 'ready' &&
    confidence.data.tasks.some((task) => task.models.some((one) => one.test?.state === 'running'));
  useEvery(2, runs ? confidence.reload : null);

  return (
    <RouterFrame active="/router/hard-cases" projectId={projectOf(props)}>
      <Card title="Requests that a stronger model answered">
        <div className="nx-stack">
          <Toolbar label="Which time to look at">
            <SelectField
              label="Time"
              value={String(days)}
              options={DAYS.map((count) => ({
                value: String(count),
                label: `The last ${formatNumber(count)} days`,
              }))}
              onChange={(value) => setDays(Number(value))}
            />
          </Toolbar>
          <Load
            state={shares}
            loadingLabel="Counting the hard cases"
            isEmpty={(data) => data.tasks.length === 0}
            whenEmpty={
              <EmptyState title="No requests in this time">
                When agents ask the router, this table says how many of their requests were a hard
                case. A rule in the <Link to="/router/policy">policy</Link> says what counts as one.
              </EmptyState>
            }
          >
            {(data) => <Shares found={data} />}
          </Load>
        </div>
      </Card>
      <Card title="Is the model less sure when it is wrong?">
        <div className="nx-stack">
          <p className="nx-hint">
            Some models say how sure they are of each word. For many of them this says little about
            mistakes. A test asks the model the open questions of the test set, and compares.
          </p>
          <Load
            state={confidence}
            loadingLabel="Loading the tests"
            isEmpty={(data) => data.tasks.length === 0}
            whenEmpty={
              <EmptyState title="The policy has no tasks yet">
                Add a task with its model line to the <Link to="/router/policy">policy</Link>. Its
                test set then says which answers are right.
              </EmptyState>
            }
          >
            {(data) => <Tests found={data} onStarted={confidence.reload} />}
          </Load>
        </div>
      </Card>
      {confidence.status === 'ready' && <Training found={confidence.data} />}
    </RouterFrame>
  );
}

function Shares({ found }: { found: HardCases }) {
  const taskName = (share: TaskShare) => share.task ?? 'Without a known task';
  return (
    <div className="nx-stack">
      {found.tasks
        .filter((share) => share.is_too_many)
        .map((share) => (
          <TooMany key={taskName(share)} share={share} />
        ))}
      <DataTable
        label="Hard cases by task"
        layout="fit"
        rows={found.tasks}
        rowId={taskName}
        columns={[
          {
            id: 'task',
            header: 'Task',
            grow: 2,
            cell: (share) => (
              <>
                {taskName(share)}
                <p className="nx-hint">
                  {share.rule_name
                    ? `Rule “${share.rule_name}”, to ${share.model_name}`
                    : 'No rule for hard cases'}
                </p>
              </>
            ),
          },
          { id: 'requests', header: 'Requests', cell: (share) => formatNumber(share.requests) },
          {
            id: 'share',
            header: 'Went to the stronger model',
            grow: 2,
            cell: (share) => (
              <>
                {formatNumber(share.raised)} ({percentOf(share.share_percent)})
                {share.is_too_many ? (
                  <p>
                    <StatusLabel tone="warn">
                      Above the limit of {percentOf(share.warn_above_percent ?? 0)}
                    </StatusLabel>
                  </p>
                ) : (
                  share.warn_above_percent !== null && (
                    <p className="nx-hint">
                      {share.requests < found.least_requests
                        ? `The limit of ${percentOf(share.warn_above_percent)} counts from ${formatNumber(found.least_requests)} requests on`
                        : `The limit is ${percentOf(share.warn_above_percent)}`}
                    </p>
                  )
                )}
              </>
            ),
          },
          {
            id: 'signs',
            header: 'Signs that were found',
            grow: 3,
            cell: (share) => <Signs share={share} />,
          },
          {
            id: 'cost',
            header: 'Cost',
            grow: 2,
            cell: (share) => <Costs share={share} />,
          },
        ]}
      />
    </div>
  );
}

export function TooMany({ share }: { share: TaskShare }) {
  return (
    <Notice
      tone="warn"
      title={`“${share.task ?? 'Without a known task'}”: ${percentOf(share.share_percent)} of the requests went to the stronger model.`}
    >
      The rule “{share.rule_name}” warns above {percentOf(share.warn_above_percent ?? 0)}. Each such
      request can cost two answers. Look at its signs. If they are right, the first model may need
      more training, or this task belongs to the stronger model.
    </Notice>
  );
}

function Signs({ share }: { share: TaskShare }) {
  const signs = signsOf(share);
  const others = othersOf(share);
  return (
    <>
      {signs.length === 0 ? 'None' : signs.map((words) => <div key={words}>{words}</div>)}
      {others.length > 0 && <p className="nx-hint">{others.join(' ')}</p>}
      {share.without_confidence > 0 && (
        <p className="nx-hint">
          {plural(share.without_confidence, 'answer', 'answers')} came without a value for how sure
          the model was.
        </p>
      )}
    </>
  );
}

function Costs({ share }: { share: TaskShare }) {
  const add = (amounts: TaskShare['cost']) => amounts.map(money).join(' + ');
  if (share.cost.length === 0) return share.cost_is_complete ? formatNumber(0) : NO_VALUE;
  return (
    <>
      {add(share.cost)}
      {share.cost_of_stronger.length > 0 && (
        <p className="nx-hint">Of this, the stronger model: {add(share.cost_of_stronger)}</p>
      )}
      {share.cost_of_unused.length > 0 && (
        <p className="nx-hint">First answers that nobody got: {add(share.cost_of_unused)}</p>
      )}
      {!share.cost_is_complete && (
        <p className="nx-hint">Some requests have no price, so this is not all.</p>
      )}
    </>
  );
}

function Tests({ found, onStarted }: { found: Confidence; onStarted: () => void }) {
  const can = useRights();
  const [asking, setAsking] = useState<Checked | null>(null);
  const [opened, setOpened] = useState<Checked | null>(null);
  const rows = found.tasks.flatMap((task) =>
    task.models.map((model) => ({ task: task.task, least: task.least_confidence, model })),
  );
  const without = found.tasks.filter((task) => task.models.length === 0);

  async function start({ task, model }: Checked) {
    await unwrap(
      engine.POST('/api/v1/router/confidence/tests', {
        body: { task, target_id: model.target_id },
      }),
    );
    onStarted();
  }

  return (
    <div className="nx-stack">
      {without.length > 0 && (
        <Notice tone="info" title="Some tasks have no model that can be tested.">
          {without.map((task) => `“${task.task}”`).join(', ')}: no agent has a model for it now, or
          no model is allowed. The test field of the policy says why.
        </Notice>
      )}
      {rows.length > 0 && (
        <DataTable
          label="Tests of how sure the models are"
          layout="fit"
          rows={rows}
          rowId={(row) => `${row.task} ${row.model.target_id}`}
          columns={[
            { id: 'task', header: 'Task', grow: 2, cell: (row) => row.task },
            { id: 'model', header: 'Model', grow: 2, cell: (row) => row.model.name },
            {
              id: 'result',
              header: 'Result',
              grow: 4,
              cell: (row) => <Result row={row} mayTest={can('build', null)} />,
            },
            {
              id: 'actions',
              header: 'Actions',
              minWidth: 14,
              grow: 2,
              cell: (row) => (
                <span className="nx-card-actions">
                  {row.model.test?.numbers && (
                    <Button
                      size="small"
                      aria-label={`Limits for ${row.model.name}, ${row.task}`}
                      onClick={() => setOpened(row)}
                    >
                      Limits
                    </Button>
                  )}
                  {can('build', null) && (
                    <Button
                      size="small"
                      aria-label={`Test ${row.model.name}, ${row.task}`}
                      blockedReason={
                        row.model.test?.state === 'running'
                          ? 'A test of this model runs already.'
                          : row.model.problem
                      }
                      onClick={() => setAsking(row)}
                    >
                      {row.model.test ? 'Test again' : 'Test'}
                    </Button>
                  )}
                </span>
              ),
            },
          ]}
        />
      )}
      {asking && (
        <ConfirmDialog
          open
          title={`Test how sure “${asking.model.name}” is?`}
          confirmLabel="Start the test"
          onConfirm={() => start(asking)}
          onClose={() => setAsking(null)}
        >
          <p>
            The model answers up to {formatNumber(found.most_questions)} questions of the test set
            for “{asking.task}”. You pay for its answers, and for the judge if the test set has one.
            The budgets count for both.
          </p>
        </ConfirmDialog>
      )}
      <SidePanel
        open={opened !== null}
        title={`Limits for “${opened?.model.name ?? ''}”`}
        onClose={() => setOpened(null)}
      >
        {opened && <Limits row={opened} />}
      </SidePanel>
    </div>
  );
}

/** The button says itself why it is blocked. */
function Result({ row: { model }, mayTest }: { row: Checked; mayTest: boolean }) {
  if (model.test === null) {
    return (
      <>
        <StatusLabel tone="quiet">Not tested yet</StatusLabel>
        {model.problem && !mayTest && <p className="nx-hint">{model.problem}</p>}
      </>
    );
  }
  const { tone, words, why } = resultOf(model.test);
  return (
    <>
      <StatusLabel tone={tone}>{words}</StatusLabel>
      <p className="nx-hint">{why}</p>
      {model.test.finished_at && (
        <p className="nx-hint">Tested on {formatDateTime(model.test.finished_at)}</p>
      )}
    </>
  );
}

function Limits({ row: { task, least, model } }: { row: Checked }) {
  const { test } = model;
  if (!test?.numbers) return null;
  const { right, wrong, at_limits, ranks_right_low_percent } = test.numbers;
  return (
    <div className="nx-stack">
      <KeyValueList
        items={[
          { label: 'Task', value: task },
          { label: 'Wrong answers', value: formatNumber(wrong) },
          { label: 'Right answers', value: formatNumber(right) },
          ...(test.without_answer > 0
            ? [{ label: 'Questions that do not count', value: formatNumber(test.without_answer) }]
            : []),
          {
            label: 'Less sure of the wrong one',
            value:
              test.numbers.ranks_right_percent === null
                ? NO_VALUE
                : `${percentOf(test.numbers.ranks_right_percent)}, at least ${percentOf(ranks_right_low_percent ?? 0)} with 95% certainty`,
          },
        ]}
      />
      <DataTable
        label="What each limit would have done"
        layout="fit"
        rows={at_limits}
        rowId={(at) => String(at.limit)}
        columns={[
          {
            id: 'limit',
            header: 'Limit',
            cell: (at) => (
              <>
                {percentOf(at.limit * 100)}
                {at.limit === least && <p className="nx-hint">Your rule</p>}
              </>
            ),
          },
          {
            id: 'caught',
            header: 'Mistakes caught',
            cell: (at) => `${formatNumber(at.caught)} of ${formatNumber(wrong)}`,
          },
          {
            id: 'needless',
            header: 'Right answers asked twice',
            cell: (at) => `${formatNumber(at.needless)} of ${formatNumber(right)}`,
          },
          { id: 'sent', header: 'Goes up', cell: (at) => percentOf(at.sent_percent) },
        ]}
      />
      <p className="nx-hint">
        A higher limit catches more mistakes, and more right answers cost twice. The questions are
        those of the test set, so real requests can differ.
      </p>
    </div>
  );
}

function Training({ found }: { found: Confidence }) {
  const rows = found.tasks.flatMap((task) =>
    task.training.map((known) => ({ task: task.task, ...known })),
  );
  if (rows.length === 0) return null;
  return (
    <Card title="Does the app know what each model has learned?">
      <div className="nx-stack">
        <p className="nx-hint">
          A rule can send questions on that look different from the training data. For that, the app
          reads the training data of each version once.
        </p>
        <DataTable
          label="Training data that the rules know"
          layout="fit"
          rows={rows}
          rowId={(row) => `${row.task} ${row.name}`}
          columns={[
            { id: 'task', header: 'Task', grow: 2, cell: (row) => row.task },
            { id: 'model', header: 'Model', grow: 2, cell: (row) => row.name },
            {
              id: 'state',
              header: 'State',
              grow: 4,
              cell: (row) =>
                row.is_ready ? (
                  <StatusLabel tone="good">
                    Known from {plural(row.questions, 'question', 'questions')}
                  </StatusLabel>
                ) : row.problem ? (
                  <>
                    <StatusLabel tone="warn">Not known</StatusLabel>
                    <p className="nx-hint">{row.problem} No question counts as unfamiliar.</p>
                  </>
                ) : (
                  <StatusLabel tone="info">The app has not read it yet</StatusLabel>
                ),
            },
          ]}
        />
      </div>
    </Card>
  );
}

/** For the policy, where the limit of the warning stands. */
export function HardCaseWarnings() {
  const shares = useRequest(
    (signal) =>
      unwrap(engine.GET('/api/v1/router/hard-cases', { params: { query: { days: 30 } }, signal })),
    [],
  );
  if (shares.status === 'error') return <ErrorState problem={shares.problem} compact />;
  if (shares.status !== 'ready') return null;
  const tooMany = shares.data.tasks.filter((share) => share.is_too_many);
  return tooMany.map((share) => <TooMany key={share.task ?? ''} share={share} />);
}
