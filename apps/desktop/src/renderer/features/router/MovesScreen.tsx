/** Tasks that move from one model to another in steps (RTR-6). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  DataTable,
  EmptyState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  Progress,
  plural,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { actionWords, KINDS, limitState, limitWords, measuredWords } from './limits';
import { MoveAlerts } from './MoveAlerts';
import { type Action, ActionDialog, NewMoveDialog } from './MoveForms';
import {
  isActive,
  type Move,
  minimumWords,
  missingWords,
  percentWords,
  STEP_STATES,
  stateOf,
} from './moves';
import { money } from './prices';
import { projectOf, RouterFrame, useEvery } from './RouterFrame';

export function MovesScreen(props: ScreenProps) {
  const [adding, setAdding] = useState(false);
  const [doing, setDoing] = useState<{ move: Move; action: Action } | null>(null);
  const moves = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/rollouts', { signal })),
    [],
  );
  // Requests arrive all the time, and a step can be put on hold at any moment.
  useEvery(5, moves.status === 'ready' ? moves.reload : null);
  const add = (
    <Button variant="primary" icon="add" onClick={() => setAdding(true)}>
      Move a task
    </Button>
  );
  return (
    <RouterFrame active="/router/moves" projectId={projectOf(props)} actions={add}>
      <Load
        state={moves}
        loadingLabel="Loading the moves"
        isEmpty={(list) => list.length === 0}
        whenEmpty={
          <EmptyState title="No task has moved yet">
            Give a new version a small share of one task first, such as 10%. Then more, step by
            step, while the old version answers the rest and helps out when the new one fails.
          </EmptyState>
        }
      >
        {(list) => (
          <>
            <MoveAlerts moves={list} onSeen={moves.reload} />
            {list.filter(isActive).map((move) => (
              <MoveCard key={move.id} move={move} onAct={(action) => setDoing({ move, action })} />
            ))}
            {!list.some(isActive) && (
              <Notice tone="info" title="No task moves now.">
                Each task goes where the policy sends it.
              </Notice>
            )}
            <Ended moves={list.filter((move) => !isActive(move))} />
          </>
        )}
      </Load>
      <NewMoveDialog
        open={adding}
        onClose={() => setAdding(false)}
        onSaved={() => {
          setAdding(false);
          moves.reload();
        }}
      />
      <ActionDialog
        move={doing?.move ?? null}
        action={doing?.action ?? 'next'}
        onClose={() => setDoing(null)}
        onSaved={() => {
          setDoing(null);
          moves.reload();
        }}
      />
    </RouterFrame>
  );
}

function MoveCard({ move, onAct }: { move: Move; onAct: (action: Action) => void }) {
  const state = stateOf(move);
  const now = move.steps.find((step) => step.state === 'now');
  const missing = missingWords(move);
  const least = now?.min_requests ?? 0;
  return (
    <Card
      title={move.task}
      actions={
        <>
          <Button onClick={() => onAct('back')}>Take back</Button>
          <Button
            blockedReason={move.state === 'held' ? 'This step is on hold already.' : null}
            onClick={() => onAct('hold')}
          >
            Hold
          </Button>
          <Button
            variant="primary"
            blockedReason={move.is_starting ? 'The new model is still starting.' : null}
            onClick={() => onAct('next')}
          >
            {move.next_percent === null ? 'End the move' : `Next step: ${move.next_percent}%`}
          </Button>
        </>
      }
    >
      <div className="nx-stack">
        {move.state === 'held' && (
          <Notice tone="warn" title="This step is on hold.">
            {move.state_reason !== move.alert && move.state_reason}
          </Notice>
        )}
        <KeyValueList
          items={[
            {
              label: 'State',
              value: (
                <>
                  <StatusLabel tone={state.tone}>{state.words}</StatusLabel>
                  {move.state !== 'held' && <p className="nx-hint">{move.state_reason}</p>}
                </>
              ),
            },
            { label: 'From', value: move.from_name },
            { label: 'To', value: move.to_name },
            {
              label: 'Share of the new model',
              value: `${move.percent}% planned, ${percentWords(now?.measured_percent)} measured`,
            },
            {
              label: 'Requests in this step',
              value: `${formatNumber(now?.requests)} for the new model, ${formatNumber(now?.old_requests)} for the old one`,
            },
            {
              label: 'Errors of the new model',
              value:
                (now?.errors ?? 0) > 0
                  ? `${formatNumber(now?.errors)}. Other models got these requests.`
                  : 'None',
            },
            {
              label: 'Next step',
              value:
                move.next_percent === null
                  ? 'There is no later step.'
                  : `${move.next_percent}%. ${missing ? `Still needed: ${missing}.` : `Everything the plan asks for is there. ${move.goes_on_alone ? 'The app goes on by itself.' : 'You decide.'}`}`,
            },
          ]}
        />
        {least > 0 && (
          <Progress
            label="Requests that the plan asks for"
            value={(now?.requests ?? 0) / least}
            detail={`${formatNumber(Math.min(now?.requests ?? 0, least))} of ${formatNumber(least)}`}
          />
        )}
        {(now?.without_conversation ?? 0) > 0 && (
          <Notice
            tone="info"
            title={`${plural(now?.without_conversation ?? 0, 'request', 'requests')} did not name a conversation.`}
          >
            The app then knows a conversation only by its texts. If the agent shortens them, the
            conversation could change its model. Let the agent send the header{' '}
            <code>x-nx-conversation</code> with a name of its own.
          </Notice>
        )}
        {move.limits.length > 0 && <LimitsTable move={move} />}
        <StepsTable move={move} />
      </div>
    </Card>
  );
}

function LimitsTable({ move }: { move: Move }) {
  const scores = move.limits.find((limit) => limit.budget !== null);
  return (
    <div className="nx-stack">
      <DataTable
        label={`Limits of “${move.task}”`}
        layout="fit"
        rows={move.limits}
        rowId={(limit) => limit.kind}
        columns={[
          { id: 'kind', header: 'Limit', cell: (limit) => KINDS[limit.kind] },
          { id: 'limit', header: 'Allowed', grow: 2, cell: limitWords },
          { id: 'measured', header: 'Measured', cell: measuredWords },
          {
            id: 'state',
            header: 'State',
            grow: 2,
            cell: (limit) => {
              const { tone, words } = limitState(limit);
              return <StatusLabel tone={tone}>{words}</StatusLabel>;
            },
          },
          { id: 'action', header: 'Otherwise', grow: 2, cell: actionWords },
        ]}
      />
      {scores && (
        <p className="nx-hint">
          The scores have cost {money(scores.spent)} of {money(scores.budget)}. The app scores{' '}
          {scores.sample_percent}% of the answers.
        </p>
      )}
    </div>
  );
}

function StepsTable({ move }: { move: Move }) {
  return (
    <DataTable
      label={`Steps of “${move.task}”`}
      layout="fit"
      rows={move.steps}
      rowId={(step) => String(step.percent)}
      columns={[
        { id: 'step', header: 'Step', cell: (step) => `${step.percent}%` },
        {
          id: 'state',
          header: 'State',
          cell: (step) => {
            const { tone, words } = STEP_STATES[step.state];
            return <StatusLabel tone={tone}>{words}</StatusLabel>;
          },
        },
        { id: 'least', header: 'Minimum', cell: minimumWords },
        {
          id: 'measured',
          header: 'Measured share',
          cell: (step) => percentWords(step.measured_percent),
        },
        { id: 'requests', header: 'Requests', cell: (step) => formatNumber(step.requests) },
        { id: 'errors', header: 'Errors', cell: (step) => formatNumber(step.errors) },
        {
          id: 'reason',
          header: 'Why',
          grow: 2,
          cell: (step) =>
            step.reason ? (
              <>
                {step.reason}
                <p className="nx-hint">
                  {step.author}, {formatDateTime(step.started_at)}
                </p>
              </>
            ) : (
              ''
            ),
        },
      ]}
    />
  );
}

function Ended({ moves }: { moves: Move[] }) {
  if (moves.length === 0) return null;
  return (
    <Card title="Moves that have ended">
      <DataTable
        label="Moves that have ended"
        layout="fit"
        rows={moves}
        rowId={(move) => move.id}
        columns={[
          { id: 'task', header: 'Task', cell: (move) => move.task },
          {
            id: 'models',
            header: 'From and to',
            grow: 2,
            cell: (move) => `“${move.from_name}” to “${move.to_name}”`,
          },
          {
            id: 'state',
            header: 'State',
            cell: (move) => {
              const { tone, words } = stateOf(move);
              return <StatusLabel tone={tone}>{words}</StatusLabel>;
            },
          },
          { id: 'reason', header: 'Why', grow: 2, cell: (move) => move.state_reason },
          { id: 'ended', header: 'Ended', cell: (move) => formatDateTime(move.ended_at) },
        ]}
      />
    </Card>
  );
}
