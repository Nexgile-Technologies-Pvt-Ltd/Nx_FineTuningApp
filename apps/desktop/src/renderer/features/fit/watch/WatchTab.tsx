/**
 * What the answer rests on, then and now: the frozen baseline, the comparison with today, the advice
 * for a tuned model that is live, and every check so far.
 */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  Load,
  Notice,
  SidePanel,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import { useLiveReload } from '../../../app/live';
import { ReviewCard } from '../review/ReviewCard';
import { VERDICTS } from '../verdict/words';
import type { Line } from '../WithLine';
import { AdviceCard, AdviceView } from './AdviceView';
import { Baselines } from './Baselines';
import { LimitButton } from './LimitButton';
import { useWork } from './useWork';
import { type Check, moved, TOPICS, type Watch, type Watched } from './words';

export function WatchTab(props: {
  line: Line;
  projectId: string;
  /** The newest answer. */
  verdictId: string | undefined;
  onChanged: () => void;
}) {
  const { line, projectId, verdictId, onChanged } = props;
  const params = { query: { line_id: line.id } };
  const found = useRequest(
    async (signal) => {
      const [watch, checks, baselines] = await Promise.all([
        unwrap(engine.GET('/api/v1/fit/watch', { params, signal })),
        unwrap(engine.GET('/api/v1/fit/checks', { params, signal })),
        unwrap(engine.GET('/api/v1/fit/baselines', { params, signal })),
      ]);
      return { watch, checks, baselines };
    },
    [line.id],
  );
  useLiveReload(TOPICS, found.reload);
  return (
    <Load state={found} loadingLabel="Comparing the answer with today">
      {({ watch, checks, baselines }) => {
        const advice = checks[0]?.advice;
        return (
          <div className="nx-stack">
            {advice && <AdviceCard advice={advice} checkedAt={checks[0]?.checked_at} />}
            <Compared
              line={line}
              projectId={projectId}
              watch={watch}
              onChanged={() => {
                found.reload();
                onChanged();
              }}
              onLimit={found.reload}
            />
            <Baselines line={line} baselines={baselines} onFrozen={found.reload} />
            <History checks={checks} />
            {verdictId && <ReviewCard verdictId={verdictId} projectId={projectId} />}
          </div>
        );
      }}
    </Load>
  );
}

const VALUES: ReadonlyArray<Column<Watched>> = [
  { id: 'name', header: 'Looked at', grow: 2, cell: (it) => it.name },
  { id: 'before', header: 'When it was decided', grow: 2, cell: (it) => it.before },
  { id: 'now', header: 'Today', grow: 2, cell: (it) => it.now },
  { id: 'moved', header: 'Change', cell: (it) => moved(it.percent) },
  {
    id: 'counts',
    header: 'Result',
    grow: 2,
    cell: (it) =>
      it.counts ? (
        <StatusLabel tone="warn">Needs a new check</StatusLabel>
      ) : (
        <StatusLabel tone={it.now === 'not measured' ? 'quiet' : 'good'}>
          {it.now === 'not measured' ? 'Not followed' : 'No new check needed'}
        </StatusLabel>
      ),
  },
];

function Compared(props: {
  line: Line;
  projectId: string;
  watch: Watch;
  onChanged: () => void;
  onLimit: () => void;
}) {
  const { line, projectId, watch, onChanged, onLimit } = props;
  const check = useWork(async () => {
    await unwrap(engine.POST('/api/v1/fit/checks', { body: { line_id: line.id } }));
    onChanged();
  });
  if (!watch.has_answer)
    return (
      <Card title="What has changed since the answer">
        <EmptyState title="There is no answer yet">
          Answer the questions on the tab “Answer”. From then on the app compares prices, the volume
          and the models with what the answer rests on.
        </EmptyState>
      </Card>
    );
  return (
    <Card
      title="What has changed since the answer"
      actions={
        <>
          <LimitButton projectId={projectId} percent={watch.limit_percent} onDone={onLimit} />
          <Button
            busy={check.busy}
            blockedReason={
              line.is_archived ? 'This model line is archived. Restore it first.' : null
            }
            onClick={() => void check.run()}
          >
            Check again now
          </Button>
        </>
      }
    >
      <p>
        The app compares these once an hour while it is open, and at once when a price changes. A
        change by more than {watch.limit_percent}% gives a new answer.{' '}
        {watch.looked_at && `It last looked at ${formatDateTime(watch.looked_at)}.`}
      </p>
      {check.problem && <ErrorState problem={check.problem} compact />}
      {watch.values.length > 0 ? (
        <DataTable
          label="What the answer rests on"
          layout="fit"
          columns={VALUES}
          rows={watch.values}
          rowId={(it) => `${it.about} ${it.name}`}
        />
      ) : (
        <p>
          The answer rests on no estimate, so there is no price and no volume to compare. Save an
          estimate on the tab “Cost and payback”, and answer the questions again.
        </p>
      )}
      {watch.volume_note && <p className="nx-hint">{watch.volume_note}</p>}
    </Card>
  );
}

const reasonOf = (it: Check): string => {
  const found = [...(it.because ? [it.because] : []), ...it.changes.map((one) => one.text)];
  if (found.length > 0) return found.join(' ');
  return it.by_hand ? 'Somebody asked for it. Nothing had changed by more than the limit.' : '';
};

const answerOf = (it: Check): string => {
  if (it.problem) return 'No new answer';
  const now = VERDICTS[it.answer];
  return it.answer === it.answer_before ? `Still “${now}”` : `“${now}”`;
};

const CHECKS: ReadonlyArray<Column<Check>> = [
  { id: 'at', header: 'Checked', cell: (it) => formatDateTime(it.checked_at) },
  { id: 'why', header: 'Because', grow: 3, cell: reasonOf },
  { id: 'before', header: 'Answer before', cell: (it) => VERDICTS[it.answer_before] },
  { id: 'after', header: 'Answer after', cell: answerOf },
  {
    id: 'read',
    header: 'Read',
    cell: (it) => (it.seen_at ? formatDateTime(it.seen_at) : 'not yet'),
  },
];

function History({ checks }: { checks: Check[] }) {
  const [opened, setOpened] = useState<Check | null>(null);
  return (
    <Card title="Checks so far">
      {checks.length === 0 ? (
        <p>Nothing has changed enough for a new check. Every check will stay in this list.</p>
      ) : (
        <DataTable
          label="Checks so far"
          layout="fit"
          columns={CHECKS}
          rows={checks}
          rowId={(it) => it.id}
          onOpenRow={setOpened}
        />
      )}
      <SidePanel
        open={opened !== null}
        size="large"
        title={opened ? `Check of ${formatDateTime(opened.checked_at)}` : ''}
        onClose={() => setOpened(null)}
      >
        {opened && <CheckView check={opened} />}
      </SidePanel>
    </Card>
  );
}

const CHANGES: ReadonlyArray<Column<Watched>> = [
  { id: 'name', header: 'Looked at', grow: 2, cell: (it) => it.name },
  { id: 'before', header: 'Before', grow: 2, cell: (it) => it.before },
  { id: 'now', header: 'On that day', grow: 2, cell: (it) => it.now },
  { id: 'moved', header: 'Change', cell: (it) => moved(it.percent) },
];

function CheckView({ check }: { check: Check }) {
  return (
    <div className="nx-stack">
      {check.problem ? (
        <Notice tone="warn" title="The answer could not be worked out again">
          <p>{check.problem}</p>
          <p>The answer from before stays. Save a new estimate, then check again.</p>
        </Notice>
      ) : (
        <p>
          The answer was “{VERDICTS[check.answer_before]}” and is{' '}
          {check.answer === check.answer_before ? 'the same' : `“${VERDICTS[check.answer]}”`} after
          this check. {check.by_hand ? 'A person asked for it.' : 'The app did it by itself.'}
        </p>
      )}
      {check.because && <p dir="auto">{check.because}</p>}
      {check.changes.length > 0 && (
        <DataTable
          label="What had changed"
          layout="fit"
          columns={CHANGES}
          rows={check.changes}
          rowId={(it) => `${it.about} ${it.name}`}
        />
      )}
      {check.volume_note && <p>{check.volume_note}</p>}
      {check.advice && <AdviceView advice={check.advice} />}
    </div>
  );
}
