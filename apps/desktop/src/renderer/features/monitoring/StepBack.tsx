/** Whether a live version fails now, and what the app did about it by itself (MON-6). */
import type { Schemas } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  formatNumber,
  formatShare,
  KeyValueList,
  Notice,
  StatusLabel,
  type Tone,
} from '@nexgile/ui';
import { useState } from 'react';
import { CloseStepBackDialog, StepBackRulesDialog } from './StepBackDialogs';

export type StepBackWatch = Schemas['StepBackWatch'];
export type StepBack = Schemas['StepBack'];
type BackStep = Schemas['BackStep'];
type Health = Schemas['LiveHealth'];

interface Props {
  watch: StepBackWatch;
  onChanged: () => void;
}

const STATE: Record<StepBack['state'], { words: string; tone: Tone }> = {
  moving: { words: 'The traffic moves now', tone: 'warn' },
  stepped_back: { words: 'Something else answers now', tone: 'warn' },
  alert_only: { words: 'Nothing else can take over', tone: 'bad' },
  closed: { words: 'Closed', tone: 'quiet' },
};

/** The one that a person has to look at. It stands above everything else on the page. */
export function OpenStepBack({ watch, onChanged }: Props) {
  const [closing, setClosing] = useState(false);
  const { open } = watch;
  if (!open) return null;
  const isMoving = open.state === 'moving';
  return (
    <Notice
      tone={STATE[open.state].tone}
      title={open.summary}
      action={
        <Button
          onClick={() => setClosing(true)}
          blockedReason={isMoving ? 'Wait until the traffic has moved.' : null}
        >
          I have looked at it
        </Button>
      }
    >
      <p>
        {isMoving
          ? 'The app moves the traffic by itself.'
          : `Nothing goes forward again by itself. ${watch.rules.is_on ? 'If what answers now fails too, the app goes one step further back.' : 'If what answers now fails too, the app only gives an alert.'}`}
      </p>
      <Steps steps={open.steps} />
      {closing && (
        <CloseStepBackDialog
          stepBack={open}
          onClose={() => setClosing(false)}
          onDone={() => {
            setClosing(false);
            onChanged();
          }}
        />
      )}
    </Notice>
  );
}

const RULE: Record<BackStep['rule'], string> = {
  errors: 'Too many requests without an answer',
  latency: 'Answers too slow',
  quality: 'Answers got worse',
  not_running: 'Not running',
};

const CAUSE: Record<BackStep['cause'], string> = {
  version: 'The version itself',
  server: 'Its model server',
  computer: 'The computer, its GPU or its network',
  load: 'Too many requests at once',
  not_known: 'Not known',
};

function Steps({ steps }: { steps: readonly BackStep[] }) {
  return (
    <ol className="monitoring-steps" aria-label="What happened">
      {steps.map((step) => (
        <li key={step.id}>
          <strong>
            {formatDateTime(step.started_at)}: {stepWords(step)}
          </strong>
          <KeyValueList
            items={[
              { label: RULE[step.rule], value: step.reason },
              { label: 'Cause', value: `${CAUSE[step.cause]}. ${step.cause_detail}` },
              ...(step.passed_over
                ? [{ label: 'Why not the version before', value: step.passed_over }]
                : []),
              ...(step.problem ? [{ label: 'Why nothing took over', value: step.problem }] : []),
            ]}
          />
        </li>
      ))}
    </ol>
  );
}

export function stepWords(step: BackStep): string {
  if (step.to === 'nothing') return `${step.version_name} fails, and nothing else can take over`;
  if (step.state === 'failed')
    return `${step.to_name} could not take over from ${step.version_name}`;
  const moves = step.state === 'running' ? 'takes over' : 'took over';
  return `${step.to_name} ${moves} from ${step.version_name}`;
}

const HEALTH: Record<Health['state'], { words: string; tone: Tone }> = {
  works: { words: 'Works', tone: 'good' },
  fails: { words: 'Fails', tone: 'bad' },
  not_clear: { words: 'Not clear', tone: 'warn' },
  too_few: { words: 'Too few requests', tone: 'quiet' },
  held_back: { words: 'Held back', tone: 'bad' },
};

const versions: ReadonlyArray<Column<Health>> = [
  { id: 'version', header: 'Version', cell: (row) => row.version_name, minWidth: 5 },
  {
    id: 'state',
    header: 'Now',
    cell: (row) => (
      <StatusLabel tone={HEALTH[row.state].tone}>{HEALTH[row.state].words}</StatusLabel>
    ),
    minWidth: 9,
  },
  {
    id: 'requests',
    header: 'Requests',
    cell: (row) => formatNumber(row.requests),
    align: 'end',
    minWidth: 6,
  },
  {
    id: 'failed',
    header: 'Without an answer',
    cell: (row) =>
      row.requests ? `${formatNumber(row.failed)} (${formatShare(row.failed / row.requests)})` : '',
    align: 'end',
    minWidth: 9,
  },
  {
    id: 'time',
    header: '95 of 100 within',
    cell: (row) => (row.p95_seconds == null ? '' : seconds(row.p95_seconds)),
    align: 'end',
    minWidth: 8,
  },
  { id: 'why', header: 'Why', cell: (row) => row.reason, grow: 2, minWidth: 16 },
];

const seconds = (value: number) =>
  `${formatNumber(value, { maximumFractionDigits: 1 })} ${value === 1 ? 'second' : 'seconds'}`;

/** What the app sees of the last minutes, and when it acts. */
export function StepBackCard({ watch, onChanged }: Props) {
  const [editing, setEditing] = useState(false);
  const { rules, earlier = [] } = watch;
  return (
    <Card
      title="Does it fail now?"
      actions={<Button onClick={() => setEditing(true)}>Change the rules</Button>}
    >
      {watch.problem && (
        <Notice tone="warn" title="Nobody can see whether the live version fails">
          <p>{watch.problem}</p>
          {watch.next_step && <p>{watch.next_step}</p>}
        </Notice>
      )}
      {!rules.is_on && (
        <Notice tone="warn" title="The app only gives an alert, and does not step back">
          <p>{rules.off_reason}</p>
        </Notice>
      )}
      <DataTable
        label="Live versions in the last minutes"
        layout="fit"
        columns={versions}
        rows={watch.versions}
        rowId={(row) => row.version_id}
        whenEmpty={
          <EmptyState title={watch.looked_at ? 'No live version' : 'The app has not looked yet'}>
            {watch.looked_at
              ? 'No version answers real users.'
              : 'It looks twice a minute while a version is live.'}
          </EmptyState>
        }
      />
      {watch.looked_at && (
        <p className="monitoring-quiet">Looked at {formatDateTime(watch.looked_at)}.</p>
      )}
      <h3>{rules.is_on ? 'The app steps back by itself when' : 'The app gives an alert when'}</h3>
      <ul>
        {ruleWords(rules).map((it) => (
          <li key={it}>{it}</li>
        ))}
      </ul>
      {rules.is_on && (
        <p>
          The version that was live before takes over. If there is none, or it fails too, the next
          model of the routing policy answers. After that, a person has to look.
        </p>
      )}
      {earlier.length > 0 && (
        <>
          <h3>Earlier</h3>
          {earlier.map((it) => (
            <details key={it.id}>
              <summary>
                {formatDateTime(it.opened_at)}: {it.summary}
              </summary>
              <Steps steps={it.steps} />
              <KeyValueList
                items={[
                  { label: 'Closed', value: `${formatDateTime(it.closed_at)}, ${it.closed_by}` },
                  { label: 'Reason', value: it.close_reason },
                ]}
              />
            </details>
          ))}
        </>
      )}
      {editing && (
        <StepBackRulesDialog
          watch={watch}
          onClose={() => setEditing(false)}
          onSaved={() => {
            setEditing(false);
            onChanged();
          }}
        />
      )}
    </Card>
  );
}

/** Each rule that is on, as the end of the sentence "when …". */
export function ruleWords(rules: StepBackWatch['rules']): string[] {
  const { minutes = 0, fewest_requests = 0, most_errors = 0 } = rules;
  const span = `${formatNumber(minutes)} minutes`;
  const words = [
    `clearly more than ${formatShare(most_errors)} of at least ${formatNumber(fewest_requests)} requests in ${span} get no answer from it`,
    'no model server runs it for 2 minutes',
  ];
  if (rules.slowest_seconds != null) {
    words.push(`5 of 100 answers in ${span} take longer than ${seconds(rules.slowest_seconds)}`);
  }
  if (rules.quality_drop != null) {
    const points = formatNumber(rules.quality_drop * 100, { maximumFractionDigits: 1 });
    words.push(
      `${points} points fewer good answers than at the start, in two tests in a row or in the live sample`,
    );
  }
  return words;
}
