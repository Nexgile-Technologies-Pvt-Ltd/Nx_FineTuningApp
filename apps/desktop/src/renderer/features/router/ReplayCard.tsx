/** What the draft would have done with the requests of the past (RTR-11). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  DataTable,
  EmptyState,
  formatDateTime,
  formatNumber,
  Load,
  Notice,
  plural,
  SelectField,
  Toolbar,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import {
  costChange,
  costLine,
  type Line,
  leftOut,
  qualityLine,
  type Replay,
  type ReplayTask,
  timeLine,
} from './replay';

const DAYS = [7, 30, 90];
type Prices = Replay['prices'];

interface Asked {
  revision: number;
  days: number;
  prices: Prices;
  /** Each press of the button is a new question, also with the same values. */
  time: number;
}

export function ReplayCard({ revision }: { revision: number }) {
  const [days, setDays] = useState(30);
  const [prices, setPrices] = useState<Prices>('then');
  const [asked, setAsked] = useState<Asked | null>(null);
  const isOld =
    asked !== null &&
    (asked.revision !== revision || asked.days !== days || asked.prices !== prices);
  return (
    <Card title="What the draft would have done with past requests">
      <div className="nx-stack">
        <p className="nx-hint">
          The app takes the requests from the decision log and lets the draft decide. No model is
          asked, and it costs nothing. Budgets and moves in steps do not count here.
        </p>
        <Toolbar label="What to replay">
          <SelectField
            label="Requests of"
            value={String(days)}
            options={DAYS.map((count) => ({
              value: String(count),
              label: `the last ${count} days`,
            }))}
            onChange={(value) => setDays(Number(value))}
          />
          <SelectField
            label="Prices"
            value={prices}
            options={[
              { value: 'then', label: 'Of the day of each request' },
              { value: 'today', label: 'Of today, for both sides' },
            ]}
            onChange={(value) => setPrices(value as Prices)}
          />
          <Button onClick={() => setAsked({ revision, days, prices, time: Date.now() })}>
            {asked === null ? 'Replay the draft' : 'Replay again'}
          </Button>
        </Toolbar>
        {isOld && (
          <Notice tone="info" title="These numbers are for what you chose before.">
            Press “Replay again” for the draft as it is now.
          </Notice>
        )}
        {asked && <Result key={JSON.stringify(asked)} asked={asked} />}
      </div>
    </Card>
  );
}

function Result({ asked: { days, prices } }: { asked: Asked }) {
  const replay = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/router/policy/draft/replay', {
          params: { query: { days, prices } },
          signal,
        }),
      ),
    [],
  );
  return (
    <Load
      state={replay}
      loadingLabel="Replaying the requests"
      isEmpty={(found) => found.replayed === 0}
      whenEmpty={
        <EmptyState title="No requests to replay">
          No model has answered a request in this time. Choose a longer time, or come back when
          agents use the router.
        </EmptyState>
      }
    >
      {(found) => <Found found={found} />}
    </Load>
  );
}

function Found({ found }: { found: Replay }) {
  const rows =
    found.tasks.length > 1 ? [...found.tasks, { ...found.total, isTotal: true }] : found.tasks;
  const nameOf = (row: ReplayTask & { isTotal?: boolean }) =>
    row.isTotal ? 'All tasks' : (row.task ?? 'Without a known task');
  return (
    <div className="nx-stack">
      <Notice tone="info" title="Quality and time were not measured on these requests.">
        {found.why_not}
      </Notice>
      {found.prices_changed && found.prices === 'then' && (
        <Notice tone="info" title="Some prices have changed since then.">
          The costs below use the price of the day of each request. Choose “Of today, for both
          sides” to see what the draft changes at the prices that you pay now.
        </Notice>
      )}
      {found.total.moved_anyway > 0 && (
        <Notice
          tone="warn"
          title={`${plural(found.total.moved_anyway, 'request', 'requests')} would go to another model today, also without the draft.`}
        >
          The active policy, the tests or the models have changed since then. So not all of the
          difference below comes from the draft.
        </Notice>
      )}
      <DataTable
        label="The past requests, then and with the draft"
        layout="fit"
        rows={rows}
        rowId={nameOf}
        columns={[
          {
            id: 'task',
            header: 'Task',
            grow: 2,
            cell: (row) => (
              <>
                {nameOf(row)}
                {row.hard_cases_unknown && !('isTotal' in row) && (
                  <p className="nx-hint">
                    The draft has another rule for hard cases. How many requests it would find is
                    not known, so they are not in these numbers.
                  </p>
                )}
              </>
            ),
          },
          {
            id: 'requests',
            header: 'Requests',
            grow: 3,
            cell: (row) => <Ways row={row} />,
          },
          {
            id: 'cost',
            header: 'Cost',
            grow: 3,
            cell: (row) => (
              <Both
                before={costLine(row.before, row.requests)}
                draft={costLine(row.draft, row.requests - row.refused)}
                change={costChange(row)}
              />
            ),
          },
          {
            id: 'time',
            header: 'Time: half, and 95% are faster than',
            grow: 3,
            cell: (row) => (
              <Both
                before={timeLine(row.before, row.requests)}
                draft={timeLine(row.draft, row.requests - row.refused)}
              />
            ),
          },
          {
            id: 'quality',
            header: 'Passed test cases of the models',
            grow: 2,
            cell: (row) => (
              <Both
                before={qualityLine(row.before, row.requests)}
                draft={qualityLine(row.draft, row.requests - row.refused)}
              />
            ),
          },
        ]}
      />
      <p className="nx-hint">
        {plural(found.replayed, 'request', 'requests')} from {formatDateTime(found.since)} to{' '}
        {formatDateTime(found.until)}. “Known” is what the log has, because the same model gets the
        request. “Estimated” takes the tokens of then with the price of the other model, and the
        times of other requests that this model has answered. {leftOut(found).join(' ')}
      </p>
    </div>
  );
}

function Ways({ row }: { row: ReplayTask }) {
  const others = row.moved + row.refused - row.ways.reduce((sum, way) => sum + way.requests, 0);
  return (
    <>
      {formatNumber(row.requests)}
      {row.moved + row.refused === 0 && <p className="nx-hint">All stay with their model.</p>}
      {row.ways.map((way) => (
        <p className="nx-hint" key={`${way.from_name} ${way.to_name}`}>
          {way.to_name === null
            ? `${formatNumber(way.requests)} get no model (now ${way.from_name})`
            : `${formatNumber(way.requests)} from ${way.from_name} to ${way.to_name}`}
        </p>
      ))}
      {others > 0 && <p className="nx-hint">{formatNumber(others)} in other ways</p>}
    </>
  );
}

function Both(props: { before: Line; draft: Line; change?: string | null }) {
  const { before, draft, change } = props;
  return (
    <>
      <One name="Then" line={before} />
      <One name="Draft" line={draft} />
      {change && <p className="nx-hint">Change: {change}</p>}
    </>
  );
}

function One({ name, line }: { name: string; line: Line }) {
  return (
    <p>
      {name}: {line.value}
      {line.from && <span className="nx-hint"> ({line.from})</span>}
    </p>
  );
}
