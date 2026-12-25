/** What the guardrails did in a period, and the time that they added to the answers. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  DataTable,
  EmptyState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  SelectField,
  StatusLabel,
  type Tone,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { PERIODS, periodOf, seconds } from './LineFigures';
import { ACTIONS, DIRECTIONS, type GuardAction } from './words';

type Activity = Schemas['GuardrailActivity'];
type Event = Pick<Schemas['GuardrailEvent'], 'action' | 'is_test' | 'failed'>;

const LOOK_MS = 10_000;

export function GuardrailActivity({ lineId }: { lineId: string }) {
  const [hours, setHours] = useState('24');
  const activity = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/serving/lines/{line_id}/guardrails/activity', {
          params: { path: { line_id: lineId }, query: periodOf(hours) },
          signal,
        }),
      ),
    [lineId, hours],
  );
  const { reload } = activity;
  useEffect(() => {
    const timer = setInterval(reload, LOOK_MS);
    return () => clearInterval(timer);
  }, [reload]);
  return (
    <Card title="What the rules did">
      <SelectField label="Period" value={hours} onChange={setHours} options={PERIODS} />
      <Load state={activity} loadingLabel="Loading what the rules did">
        {(data) => <Tables activity={data} lineId={lineId} />}
      </Load>
    </Card>
  );
}

function Tables({ activity, lineId }: { activity: Activity; lineId: string }) {
  const { rules, latest } = activity;
  return (
    <div className="nx-stack">
      <KeyValueList
        items={[
          { label: 'Added to the first word', value: added(activity.added_first) },
          { label: 'Added to the whole answer', value: added(activity.added_total) },
        ]}
      />
      <p className="nx-hint">
        This is the time of the checks alone. The time of the model stands apart from it, under{' '}
        <Link to={`/serving/live/${lineId}`}>Speed, errors and use</Link>.
      </p>
      <DataTable
        label="What each rule did"
        layout="fit"
        rows={rules}
        rowId={(it) => [it.rule_id, it.direction, it.action, it.is_test, it.failed].join(' ')}
        whenEmpty={
          <EmptyState title="No rule found anything in this period">
            Each request in which a rule finds something is listed here, with the rule and never
            with the text.
          </EmptyState>
        }
        columns={[
          { id: 'rule', header: 'Rule', cell: (it) => it.rule_name, grow: 2 },
          { id: 'where', header: 'Found in', cell: (it) => DIRECTIONS[it.direction] },
          { id: 'what', header: 'What happened', cell: (it) => <What of={it} />, grow: 2 },
          { id: 'requests', header: 'Requests', cell: (it) => formatNumber(it.requests) },
          { id: 'last', header: 'Last time', cell: (it) => formatDateTime(it.last_at) },
        ]}
      />
      {latest.length > 0 && (
        <DataTable
          label="The latest requests"
          rows={latest}
          rowId={(it) =>
            [it.at, it.request_id, it.rule_name, it.direction, it.failed, it.action].join(' ')
          }
          columns={[
            {
              id: 'at',
              header: 'When',
              cell: (it) => formatDateTime(it.at, { seconds: true }),
              minWidth: 11,
            },
            { id: 'rule', header: 'Rule', cell: (it) => it.rule_name, grow: 2 },
            { id: 'where', header: 'Found in', cell: (it) => DIRECTIONS[it.direction] },
            { id: 'what', header: 'What happened', cell: (it) => <What of={it} />, minWidth: 13 },
            { id: 'count', header: 'Times', cell: (it) => formatNumber(it.count), minWidth: 5 },
            { id: 'version', header: 'Version', cell: (it) => it.version_name, minWidth: 6 },
            { id: 'request', header: 'Request', cell: (it) => it.request_id ?? '', minWidth: 12 },
          ]}
        />
      )}
    </div>
  );
}

const TONES: Record<GuardAction, Tone> = {
  block: 'bad',
  redact: 'warn',
  warn: 'warn',
  log: 'quiet',
};

function What({ of: event }: { of: Event }) {
  const { action, is_test: isTest, failed } = event;
  if (failed) {
    const stopped = isTest ? 'would have been stopped' : 'and it was stopped';
    const then = action === 'block' ? stopped : 'let through';
    return <StatusLabel tone="bad">{`Not checked, ${then}`}</StatusLabel>;
  }
  const words = ACTIONS[action];
  return (
    <StatusLabel tone={isTest ? 'info' : TONES[action]}>
      {isTest ? words.would : words.did}
    </StatusLabel>
  );
}

function added(speed: Schemas['Speed'] | null | undefined): string {
  if (!speed) return 'not measured';
  const answers = `${formatNumber(speed.requests)} ${speed.requests === 1 ? 'answer' : 'answers'}`;
  return `p50 ${seconds(speed.p50_ms)}, p95 ${seconds(speed.p95_ms)}, of ${answers}`;
}
