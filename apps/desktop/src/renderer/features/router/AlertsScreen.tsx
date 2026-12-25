/** Alerts when more requests than usual go to expensive models, and what is expected (RTR-17). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatNumber,
  Load,
  NO_VALUE,
  Notice,
  type Problem,
  plural,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useRights } from '../../app/rights';
import {
  type Alert,
  type AlertKey,
  type Alerts,
  causesOf,
  keyName,
  keyToLimit,
  logPath,
  numbersOf,
  percent,
  STATES,
  subjectOf,
  timeOf,
  titleOf,
} from './alerts';
import { KeyForm } from './KeysCard';
import { AlertsOfAllMoves } from './MoveAlerts';
import { projectOf, RouterFrame, useEvery } from './RouterFrame';

const useAlerts = () =>
  useRequest((signal) => unwrap(engine.GET('/api/v1/router/share-alerts', { signal })), []);

export function AlertsScreen(props: ScreenProps) {
  const alerts = useAlerts();
  useEvery(30, alerts.status === 'ready' ? alerts.reload : null);
  return (
    <RouterFrame active="/router/alerts" projectId={projectOf(props)}>
      <AlertsOfAllMoves />
      <Load state={alerts} loadingLabel="Loading the alerts">
        {(found) => (
          <>
            <Open found={found} onChanged={alerts.reload} />
            <Exceptions found={found.exceptions} onChanged={alerts.reload} />
            <Decided found={found.decided} />
          </>
        )}
      </Load>
    </RouterFrame>
  );
}

function Open({ found, onChanged }: { found: Alerts; onChanged: () => void }) {
  return (
    <Card title="More requests than usual to expensive models">
      <div className="nx-stack">
        <p className="nx-hint">
          Expensive are all frontier models, and the models that get the hard cases. The app
          compares the last minutes, the last hour and the last day with the {found.days} days
          before: for each key, for each task, and for all requests. An alert only tells you. It
          stops no request.
        </p>
        {found.requests_seen < found.requests_needed && (
          <Notice tone="info" title="The app still learns what is usual.">
            It has seen {formatNumber(found.requests_seen)} of the{' '}
            {formatNumber(found.requests_needed)} requests that it needs for that.
          </Notice>
        )}
        {found.open.length === 0 ? (
          <EmptyState title="Nothing unusual">No alert waits for you.</EmptyState>
        ) : (
          found.open.map((alert) => <One key={alert.id} alert={alert} onChanged={onChanged} />)
        )}
      </div>
    </Card>
  );
}

function One({ alert, onChanged }: { alert: Alert; onChanged: () => void }) {
  const can = useRights();
  const [problem, setProblem] = useState<Problem | null>(null);
  const [limiting, setLimiting] = useState(false);
  const causes = causesOf(alert);
  const key = keyToLimit(alert);
  const blocked = can('build', null) ? null : 'You need the right to build for every project.';

  async function decide(what: 'expected' | 'misuse') {
    setProblem(null);
    const params = { path: { alert_id: alert.id } };
    try {
      await unwrap(
        what === 'misuse'
          ? engine.POST('/api/v1/router/share-alerts/{alert_id}/misuse', { params })
          : engine.POST('/api/v1/router/share-alerts/{alert_id}/expected', { params }),
      );
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  return (
    <article className="nx-stack" aria-label={titleOf(alert)}>
      <Notice tone="warn" title={titleOf(alert)}>
        <div className="nx-stack">
          <p>
            {numbersOf(alert)} {timeOf(alert)}
          </p>
          {alert.kind === 'passage' && (
            <p>
              Somebody may add it to get the expensive model each time. The app keeps no text of it.
              The owner of the agent can look into its own requests. If it belongs there, such as a
              form that all questions share, say that it is expected.
            </p>
          )}
          {alert.causes.looked_at === 0 && (
            <p>The log does not have these requests any more, so nothing more is known.</p>
          )}
          {causes.length > 0 && (
            <ul>
              {causes.map((cause) => (
                <li key={cause}>{cause}</li>
              ))}
            </ul>
          )}
          {key?.expensive_per_hour != null && (
            <p>
              The {keyName(key)} already has a limit:{' '}
              {plural(key.expensive_per_hour, 'request', 'requests')} an hour to expensive models.
            </p>
          )}
        </div>
      </Notice>
      {problem && <ErrorState problem={problem} compact />}
      <div className="nx-row">
        <Button blockedReason={blocked} onClick={() => decide('expected')}>
          This is expected
        </Button>
        <Button blockedReason={blocked} onClick={() => decide('misuse')}>
          It was misuse
        </Button>
        {key && (
          <Button blockedReason={blocked} onClick={() => setLimiting(true)}>
            Limit the key…
          </Button>
        )}
        <Link to={logPath(alert)}>See the requests in the log</Link>
      </div>
      {key && (
        <Dialog open={limiting} title={`Limit: ${keyName(key)}`} onClose={() => setLimiting(false)}>
          <Limit
            alertKey={key}
            usual={alert.key && alert.usual_per_hour > 0 ? alert.usual_per_hour : null}
            onCancel={() => setLimiting(false)}
            onDone={() => {
              setLimiting(false);
              onChanged();
            }}
          />
        </Dialog>
      )}
    </article>
  );
}

/** The whole form of the key, because its other limits stay as they are. */
function Limit(props: {
  alertKey: AlertKey;
  usual: number | null;
  onDone: () => void;
  onCancel: () => void;
}) {
  const { alertKey, usual, onDone, onCancel } = props;
  const agents = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/agents', { signal })),
    [],
  );
  return (
    <Load state={agents} loadingLabel="Loading the key">
      {(list) => {
        const agent = list.find((one) => one.agent.id === alertKey.agent_id);
        const key = agent?.keys.find((one) => one.id === alertKey.id);
        if (!key) return <Notice tone="info" title="This key is not there any more." />;
        return (
          <div className="nx-stack">
            <p>
              Above the limit, a cheaper model that may do the task answers. Without one, the agent
              gets the answer 429.
              {usual !== null &&
                ` Before the alert, this key never sent more than ${plural(usual, 'request', 'requests')} an hour to expensive models.`}
            </p>
            <KeyForm agentId={alertKey.agent_id} value={key} onDone={onDone} onCancel={onCancel} />
          </div>
        );
      }}
    </Load>
  );
}

function Exceptions({ found, onChanged }: { found: readonly Alert[]; onChanged: () => void }) {
  const can = useRights();
  const [chosen, setChosen] = useState<Alert | null>(null);
  if (found.length === 0) return null;
  return (
    <Card title="Expected, so no news">
      <DataTable
        label="What is expected"
        layout="fit"
        rows={found}
        rowId={(row) => row.id}
        columns={[
          { id: 'what', header: 'What', grow: 3, cell: subjectOf },
          {
            id: 'until',
            header: 'No alert up to',
            minWidth: 9,
            align: 'end',
            cell: (row) => (row.allowed_percent === null ? 'Always' : percent(row.allowed_percent)),
          },
          { id: 'who', header: 'Decided by', grow: 2, cell: (row) => row.decided_by ?? NO_VALUE },
          {
            id: 'when',
            header: 'On',
            grow: 2,
            cell: (row) => formatDateTime(row.decided_at),
          },
          {
            id: 'action',
            header: 'Action',
            minWidth: 9,
            cell: (row) => (
              <Button
                blockedReason={
                  can('build', null) ? null : 'You need the right to build for every project.'
                }
                aria-label={`Watch again: ${subjectOf(row)}`}
                onClick={() => setChosen(row)}
              >
                Watch again
              </Button>
            ),
          },
        ]}
      />
      <ConfirmDialog
        open={chosen !== null}
        title={`Watch this again: ${chosen ? subjectOf(chosen) : ''}?`}
        confirmLabel="Watch again"
        onClose={() => setChosen(null)}
        onConfirm={async () => {
          if (!chosen) return;
          const params = { path: { alert_id: chosen.id } };
          await unwrap(
            engine.POST('/api/v1/router/share-alerts/{alert_id}/watch-again', { params }),
          );
          setChosen(null);
          onChanged();
        }}
      >
        If it still goes on, you get a new alert.
      </ConfirmDialog>
    </Card>
  );
}

function Decided({ found }: { found: readonly Alert[] }) {
  if (found.length === 0) return null;
  return (
    <Card title="Earlier alerts">
      <DataTable
        label="Earlier alerts"
        layout="fit"
        rows={found}
        rowId={(row) => row.id}
        columns={[
          { id: 'found', header: 'Found', grow: 2, cell: (row) => formatDateTime(row.found_at) },
          { id: 'what', header: 'What', grow: 3, cell: subjectOf },
          {
            id: 'share',
            header: 'Share, and the usual one',
            minWidth: 11,
            align: 'end',
            cell: (row) =>
              row.kind === 'passage'
                ? NO_VALUE
                : `${percent(row.percent)}, usual ${percent(row.usual_percent)}`,
          },
          {
            id: 'state',
            header: 'Decision',
            grow: 2,
            cell: (row) => (
              <StatusLabel tone={STATES[row.state].tone}>{STATES[row.state].words}</StatusLabel>
            ),
          },
          { id: 'who', header: 'By', grow: 1, cell: (row) => row.decided_by ?? NO_VALUE },
        ]}
      />
    </Card>
  );
}

/** For the first screen of the router. It says nothing when nothing waits. */
export function AlertsNotice() {
  const can = useRights();
  if (!can('look', null)) return null;
  return <Waiting />;
}

function Waiting() {
  const alerts = useAlerts();
  if (alerts.status !== 'ready' || alerts.data.open.length === 0) return null;
  const count = alerts.data.open.length;
  return (
    <Notice
      tone="warn"
      title={`${plural(count, 'alert waits', 'alerts wait')} for you: more requests than usual go to expensive models.`}
    >
      <Link to="/router/alerts">See what happened</Link>
    </Notice>
  );
}
