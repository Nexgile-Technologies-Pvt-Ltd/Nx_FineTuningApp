/** Speed, errors and use of the versions of one model line (SRV-5). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  DataTable,
  EmptyState,
  formatDateTime,
  formatNumber,
  formatShare,
  Load,
  SelectField,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useEffect, useState } from 'react';
import { engine } from '../../app/engine';

type Figures = Schemas['LineFigures'];
type VersionFigures = Schemas['VersionFigures'];
type CopyFigures = Schemas['CopyFigures'];
/** One computer that answers: the model server here, or a copy at another place. */
type Row = VersionFigures | CopyFigures;

const rowId = (it: Row) => ('copy_id' in it ? it.copy_id : it.version_id);
const placeOf = (it: Row) =>
  'copy_id' in it && `At “${it.place_name}”${it.region ? `, ${it.region}` : ''}`;

const HOUR = 3_600_000;
export const PERIODS = [
  { value: '1', label: 'The last hour' },
  { value: '24', label: 'The last 24 hours' },
  { value: '168', label: 'The last 7 days' },
  { value: '720', label: 'The last 30 days' },
  { value: '2160', label: 'The last 90 days' },
];
/** From so many hours ago until now. */
export function periodOf(hours: string): { since: string; until: string } {
  const until = Date.now();
  return {
    since: new Date(until - Number(hours) * HOUR).toISOString(),
    until: new Date(until).toISOString(),
  };
}

/** A long period needs a second to calculate, and a new request hardly changes it. */
const lookEvery = (hours: number) => (hours > 24 ? 60_000 : 10_000);

export function LineFigures({ lineId }: { lineId: string }) {
  const [hours, setHours] = useState('24');
  const figures = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/serving/lines/{line_id}/figures', {
          params: { path: { line_id: lineId }, query: periodOf(hours) },
          signal,
        }),
      ),
    [lineId, hours],
  );
  const { reload } = figures;
  useEffect(() => {
    const timer = setInterval(reload, lookEvery(Number(hours)));
    return () => clearInterval(timer);
  }, [hours, reload]);

  return (
    <Card title="Speed, errors and use">
      <SelectField label="Period" value={hours} onChange={setHours} options={PERIODS} />
      <Load state={figures} loadingLabel="Calculating the figures">
        {(data) => <Tables figures={data} />}
      </Load>
    </Card>
  );
}

function Tables({ figures }: { figures: Figures }) {
  const rows: Row[] = [...figures.versions, ...figures.copies];
  const uses = rows.flatMap((row) =>
    row.agents.map((agent) => ({ ...agent, version: row.name, at: placeOf(row), of: rowId(row) })),
  );
  const isChecked = rows.some((it) => it.guardrails_total);
  const isRefused = rows.some((it) => it.refused > 0);
  const isSmall = rows.some((it) => it.total && it.total.requests < 20);
  return (
    <div className="nx-stack">
      <p>
        From {formatDateTime(figures.since)} to {formatDateTime(figures.until)}.
      </p>
      <DataTable
        label="Speed and errors of each version"
        layout="fit"
        rows={rows}
        rowId={rowId}
        whenEmpty={
          <EmptyState title="No requests in this period">
            The figures begin with the first request that an agent sends to this model line.
          </EmptyState>
        }
        columns={[
          {
            id: 'version',
            minWidth: 6,
            header: 'Version',
            cell: (it) => (
              <Lines
                first={it.name}
                second={it.is_live ? <StatusLabel tone="good">Live</StatusLabel> : placeOf(it)}
              />
            ),
          },
          {
            id: 'requests',
            minWidth: 7.5,
            header: 'Requests',
            cell: (it) => (
              <Lines
                first={it.requests ? formatNumber(it.requests) : 'no requests'}
                second={it.requests > 0 && `${rate(it.requests_per_minute)} a minute`}
              />
            ),
          },
          {
            id: 'first',
            minWidth: 7,
            header: 'First word',
            cell: (it) => <Speed of={it.first_token} in={it} />,
          },
          {
            id: 'total',
            minWidth: 7,
            header: 'Whole answer',
            cell: (it) => <Speed of={it.total} in={it} />,
          },
          ...(isChecked
            ? [
                {
                  id: 'guardrails',
                  minWidth: 9,
                  header: 'Of it guardrails',
                  cell: (it: VersionFigures) => <Guardrails in={it} />,
                },
              ]
            : []),
          {
            id: 'errors',
            minWidth: 5.5,
            header: 'Errors',
            cell: (it) => <Part of={it.errors} in={it} />,
          },
          ...(isRefused
            ? [
                {
                  id: 'refused',
                  minWidth: 6.5,
                  header: 'Refused',
                  cell: (it: VersionFigures) => <Part of={it.refused} in={it} />,
                },
              ]
            : []),
          {
            id: 'left',
            minWidth: 6.5,
            header: 'Cancelled',
            cell: (it) => <Part of={it.cancelled} in={it} />,
          },
          {
            id: 'tokens',
            minWidth: 8,
            header: 'Tokens a second',
            cell: (it) =>
              it.requests === 0
                ? ''
                : it.output_tokens_per_second == null
                  ? 'not available'
                  : rate(it.output_tokens_per_second),
          },
          {
            id: 'gpu',
            minWidth: 7.5,
            header: 'GPU use',
            cell: (it) =>
              it.gpu_use_percent == null ? 'not available' : formatShare(it.gpu_use_percent / 100),
          },
        ]}
      />
      {isSmall && (
        <p className="nx-hint">
          With fewer than 20 answers, p95 is simply the slowest one. One slow request changes it.
        </p>
      )}
      {uses.length > 0 && (
        <DataTable
          label="Agents that called"
          layout="fit"
          rows={uses}
          rowId={(it) => `${it.of} ${it.agent_id}`}
          columns={[
            { id: 'agent', header: 'Agent', cell: (it) => it.name, grow: 2 },
            {
              id: 'version',
              header: 'Version',
              cell: (it) => <Lines first={it.version} second={it.at} />,
            },
            { id: 'requests', header: 'Requests', cell: (it) => formatNumber(it.requests) },
            { id: 'errors', header: 'Errors', cell: (it) => <Part of={it.errors} in={it} /> },
            { id: 'left', header: 'Cancelled', cell: (it) => <Part of={it.cancelled} in={it} /> },
          ]}
        />
      )}
      <details>
        <summary>How this is measured</summary>
        <p>
          The gateway measures from the arrival of a request to the last word, with the time in the
          queue and in the guardrails. The app measures the time of the guardrails on its own, so
          that you can tell it from the time of the model. The speed counts complete answers only,
          and p50 and p95 come from the single values of the period. A copy at another place has a
          row of its own, because it is another computer: its times include the way there and back,
          and the app does not see its GPU. The time of the guardrails is measured for the whole
          version, so it stands only in the row of the version. A caller who hangs up is not an
          error, and neither is a request that was refused, because it was wrong or a guardrail
          stopped it. Per minute and per second mean the whole period, also the quiet hours. The GPU
          use is that of all programs on the GPU, and only NVIDIA GPUs report it. The app keeps the
          figures for {figures.kept_days} days.
        </p>
      </details>
    </div>
  );
}

function Lines({ first, second }: { first: ReactNode; second?: ReactNode }) {
  return (
    <>
      <div>{first}</div>
      {second && <div className="nx-hint">{second}</div>}
    </>
  );
}

/** p50 and p95, always with the number of answers behind them. */
function Speed({ of: speed, in: version }: { of?: Schemas['Speed'] | null; in: VersionFigures }) {
  if (!speed) return version.requests === 0 ? 'no requests' : 'not measured';
  return (
    <Lines
      first={
        <>
          <div>p50 {seconds(speed.p50_ms)}</div>
          <div>p95 {seconds(speed.p95_ms)}</div>
        </>
      }
      second={`of ${formatNumber(speed.requests)} ${speed.requests === 1 ? 'answer' : 'answers'}`}
    />
  );
}

/** What the guardrails added. It is a part of the times beside it. */
function Guardrails({ in: version }: { in: VersionFigures }) {
  const { guardrails_first: first, guardrails_total: total } = version;
  if (!total) return version.requests === 0 ? '' : 'not measured';
  return (
    <Lines
      first={
        <>
          {first && <div>First word: p95 {seconds(first.p95_ms)}</div>}
          <div>Whole: p95 {seconds(total.p95_ms)}</div>
        </>
      }
      second={`of ${formatNumber(total.requests)} ${total.requests === 1 ? 'answer' : 'answers'}`}
    />
  );
}

function Part({ of: count, in: whole }: { of: number; in: { requests: number } }) {
  if (whole.requests === 0) return '';
  return (
    <Lines first={formatNumber(count)} second={count > 0 && formatShare(count / whole.requests)} />
  );
}

/** “under 1 ms”, “4 ms”, “0.23 s” and “12.4 s”. */
export function seconds(ms: number): string {
  if (ms < 1) return 'under 1 ms';
  if (ms < 100) return `${formatNumber(Math.round(ms))} ms`;
  const value = ms / 1000;
  return `${formatNumber(value, { maximumFractionDigits: value < 10 ? 2 : 1 })} s`;
}

/** Small values keep two figures that count: a quiet line has 0.013 requests a minute. */
export function rate(value: number): string {
  return formatNumber(value, { maximumSignificantDigits: value < 10 ? 2 : 4 });
}
