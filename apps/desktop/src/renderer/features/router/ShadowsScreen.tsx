/** Models that answer in shadow: agents never get these answers (RTR-12). */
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
import { percent } from './hard';
import { errorWords, timeWords } from './log';
import { money } from './prices';
import { projectOf, RouterFrame, useEvery } from './RouterFrame';
import { NewShadowDialog, StopShadowDialog } from './ShadowForms';
import {
  costWords,
  differenceWords,
  type Shadow,
  skippedWords,
  stateOf,
  verdictOf,
} from './shadows';

export function ShadowsScreen(props: ScreenProps) {
  const [adding, setAdding] = useState(false);
  const [stopping, setStopping] = useState<Shadow | null>(null);
  const shadows = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/shadows', { signal })),
    [],
  );
  const reload = shadows.status === 'ready' ? shadows.reload : null;
  useEvery(5, reload);
  const add = (
    <Button variant="primary" icon="add" onClick={() => setAdding(true)}>
      Start a shadow
    </Button>
  );
  return (
    <RouterFrame active="/router/shadow" projectId={projectOf(props)} actions={add}>
      <Load
        state={shadows}
        loadingLabel="Loading the shadows"
        isEmpty={(list) => list.length === 0}
        whenEmpty={
          <EmptyState title="No model has worked in shadow yet">
            Let another model answer a share of the real requests of a task, too. No agent gets
            these answers and none waits for them. You see what they cost, how long they take and if
            they are as good.
          </EmptyState>
        }
      >
        {(list) => {
          const active = list.filter((shadow) => shadow.is_active);
          return (
            <>
              {active.map((shadow) => (
                <ShadowCard key={shadow.id} shadow={shadow} onStop={() => setStopping(shadow)} />
              ))}
              {active.length === 0 && (
                <Notice tone="info" title="No model works in shadow now.">
                  No request is answered a second time for a comparison.
                </Notice>
              )}
              <Ended shadows={list.filter((shadow) => !shadow.is_active)} />
            </>
          );
        }}
      </Load>
      <NewShadowDialog
        open={adding}
        onClose={() => setAdding(false)}
        onSaved={() => {
          setAdding(false);
          reload?.();
        }}
      />
      <StopShadowDialog
        shadow={stopping}
        onClose={() => setStopping(null)}
        onSaved={() => {
          setStopping(null);
          reload?.();
        }}
      />
    </RouterFrame>
  );
}

function ShadowCard({ shadow, onStop }: { shadow: Shadow; onStop: () => void }) {
  const state = stateOf(shadow);
  return (
    <Card title={shadow.task} actions={<Button onClick={onStop}>End the shadow</Button>}>
      <div className="nx-stack">
        {shadow.problem !== null && (
          <Notice tone="warn" title={`“${shadow.target_name}” gives no answers now.`}>
            {shadow.problem} The real answers go on as before.
          </Notice>
        )}
        <KeyValueList
          items={[
            {
              label: 'State',
              value: (
                <>
                  <StatusLabel tone={state.tone}>{state.words}</StatusLabel>
                  <p className="nx-hint">
                    “{shadow.reason}” {shadow.started_by}, {formatDateTime(shadow.started_at)}
                  </p>
                </>
              ),
            },
            { label: 'Model in shadow', value: shadow.target_name },
            { label: 'Share of the requests', value: `${shadow.percent}%` },
            { label: 'Ends', value: `${formatDateTime(shadow.ends_at)}, or when you end it` },
            { label: 'Answers in shadow', value: answersOf(shadow) },
          ]}
        />
        <Compared shadow={shadow} />
        <Quality shadow={shadow} />
        {shadow.limit && (
          <Progress
            label="Used of the limit"
            value={Number(shadow.spent?.amount_micros ?? 0) / Number(shadow.limit.amount_micros)}
            detail={`${money(shadow.spent)} of ${money(shadow.limit)}${shadow.is_scored ? ', with the scores' : ''}`}
          />
        )}
        <LeftOut shadow={shadow} />
      </div>
    </Card>
  );
}

function answersOf(shadow: Shadow): string {
  const failed = shadow.failed.reduce((sum, one) => sum + one.count, 0);
  const answered = formatNumber(shadow.answers);
  return failed > 0 ? `${answered}, and ${formatNumber(failed)} failed` : answered;
}

/** The same requests, answered twice. */
function Compared({ shadow }: { shadow: Shadow }) {
  const { scores } = shadow;
  if (shadow.answers === 0) return <p>No answer in shadow yet, so there is nothing to compare.</p>;
  const rows = [
    ...(scores.pairs > 0
      ? [
          {
            what: 'Good answers',
            real: percent((scores.real_good_percent ?? 0) / 100),
            shadow: percent((scores.shadow_good_percent ?? 0) / 100),
            basis: plural(scores.pairs, 'scored pair', 'scored pairs'),
          },
        ]
      : []),
    ...shadow.costs.map((one) => ({
      what: 'Cost',
      real: money(one.real),
      shadow: money(one.shadow),
      basis: plural(one.requests, 'request', 'requests'),
    })),
    {
      what: 'Half of the answers are faster than',
      real: timeWords(shadow.real_p50_ms),
      shadow: timeWords(shadow.p50_ms),
      basis: plural(shadow.answers, 'request', 'requests'),
    },
    {
      what: '95% of the answers are faster than',
      real: timeWords(shadow.real_p95_ms),
      shadow: timeWords(shadow.p95_ms),
      basis: plural(shadow.answers, 'request', 'requests'),
    },
  ];
  return (
    <>
      <DataTable
        label={`The shadow of “${shadow.task}” beside the real answers`}
        layout="fit"
        rows={rows}
        rowId={(row) => `${row.what} ${row.real}`}
        columns={[
          { id: 'what', header: 'The same requests', grow: 2, cell: (row) => row.what },
          { id: 'real', header: 'Real answers', cell: (row) => row.real },
          { id: 'shadow', header: 'In shadow', cell: (row) => row.shadow },
          { id: 'basis', header: 'Measured with', cell: (row) => row.basis },
        ]}
      />
      {shadow.without_cost > 0 && (
        <p className="nx-hint">
          {plural(shadow.without_cost, 'answer', 'answers')} whose cost, or that of the real one, is
          not known yet.
        </p>
      )}
    </>
  );
}

function Quality({ shadow }: { shadow: Shadow }) {
  const { scores } = shadow;
  if (!shadow.is_scored) return <p>Nobody scores these answers.</p>;
  const verdict = verdictOf(scores);
  return (
    <div>
      <p>
        <StatusLabel tone={verdict.tone}>{verdict.words}</StatusLabel>
        {scores.pairs > 0 &&
          ` Only the shadow was good in ${formatNumber(scores.only_shadow)} of ${plural(scores.pairs, 'pair', 'pairs')}, only the real answer in ${formatNumber(scores.only_real)}. ${differenceWords(scores) ?? ''}`}
      </p>
      <p className="nx-hint">
        A judge compares both answers with that of the frontier model.
        {scores.waiting > 0 && ` ${plural(scores.waiting, 'pair waits', 'pairs wait')} for it.`}
        {scores.not_scored > 0 && ` ${plural(scores.not_scored, 'pair', 'pairs')} got no score.`}
        {shadow.calls_tools > 0 &&
          ` ${plural(shadow.calls_tools, 'answer', 'answers')} only asked for a tool, which cannot be scored.`}
      </p>
      {shadow.scoring_problem !== null && (
        <Notice tone="warn" title="The last pair could not be scored.">
          {shadow.scoring_problem}
        </Notice>
      )}
    </div>
  );
}

function LeftOut({ shadow }: { shadow: Shadow }) {
  const rows = [
    ...shadow.failed.map((one) => ({ ...one, what: 'Failed', why: errorWords(one.code) })),
    ...shadow.skipped.map((one) => ({ ...one, what: 'Not asked', why: skippedWords(one.code) })),
  ];
  if (rows.length === 0) return null;
  return (
    <DataTable
      label={`Requests of “${shadow.task}” without an answer in shadow`}
      layout="fit"
      rows={rows}
      rowId={(row) => `${row.what} ${row.code}`}
      columns={[
        { id: 'what', header: 'Without an answer in shadow', cell: (row) => row.what },
        { id: 'count', header: 'Requests', cell: (row) => formatNumber(row.count) },
        { id: 'why', header: 'Why', grow: 3, cell: (row) => row.why },
      ]}
    />
  );
}

function Ended({ shadows }: { shadows: Shadow[] }) {
  if (shadows.length === 0) return null;
  return (
    <Card title="Shadows that have ended">
      <DataTable
        label="Shadows that have ended"
        layout="fit"
        rows={shadows}
        rowId={(shadow) => shadow.id}
        columns={[
          {
            id: 'task',
            header: 'Task and model',
            grow: 2,
            cell: (shadow) => (
              <>
                {shadow.task}
                <p className="nx-hint">{shadow.target_name}</p>
              </>
            ),
          },
          {
            id: 'answers',
            header: 'Answers',
            cell: (shadow) => formatNumber(shadow.answers),
          },
          { id: 'quality', header: 'Quality', grow: 3, cell: (s) => <Quality shadow={s} /> },
          {
            id: 'cost',
            header: 'Cost',
            grow: 2,
            cell: (shadow) => (
              <>
                {shadow.spent ? money(shadow.spent) : 'Nothing for each answer'}
                {shadow.costs.map((one) => (
                  <p className="nx-hint" key={one.real.currency}>
                    {costWords(one)}
                  </p>
                ))}
              </>
            ),
          },
          {
            id: 'end',
            header: 'Ended',
            grow: 2,
            cell: (shadow) => (
              <>
                {formatDateTime(shadow.ended_at)}
                <p className="nx-hint">
                  {shadow.end_reason} ({shadow.ended_by})
                </p>
              </>
            ),
          },
        ]}
      />
    </Card>
  );
}
