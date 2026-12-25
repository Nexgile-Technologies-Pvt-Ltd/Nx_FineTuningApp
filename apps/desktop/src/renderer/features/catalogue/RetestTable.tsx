/** The numbers of a test: each new model without tuning, and the candidate that was tuned on it. */
import { DataTable, formatNumber, StatusLabel, type Tone } from '@nexgile/ui';
import { Link } from 'react-router';
import { money, tokenWords } from './retestWords';
import type { Retest, RetestModel } from './words';

type Numbers = NonNullable<RetestModel['untuned']>;

const AGAINST: Record<NonNullable<Numbers['difference']>, { tone: Tone; words: string }> = {
  better: { tone: 'good', words: 'Better than the live version' },
  worse: { tone: 'bad', words: 'Worse than the live version' },
  no_clear_difference: { tone: 'info', words: 'No clear difference to the live version' },
  not_enough_cases: { tone: 'quiet', words: 'Too few cases to compare' },
  not_comparable: { tone: 'quiet', words: 'Not compared with the live version' },
};

export function RetestTable({ test }: { test: Retest }) {
  return (
    <DataTable
      label="New models in this test"
      layout="fit"
      rows={test.models}
      rowId={(one) => one.model_id}
      columns={[
        {
          id: 'model',
          header: 'New model',
          minWidth: 11,
          cell: (one) => (
            <div>
              <Link to={`/catalogue/models/${one.model_id}`}>{one.model_name}</Link>
              {test.tune && one.tokens && <div className="nx-hint">{tokenWords(one.tokens)}</div>}
            </div>
          ),
        },
        {
          id: 'untuned',
          header: 'Without tuning',
          grow: 2,
          minWidth: 14,
          cell: (one) => (
            <Side
              found={one.untuned}
              without="Not tested"
              reason={one.not_tested}
              waits={one.step === 'loading' || one.step === 'untuned'}
            />
          ),
        },
        {
          id: 'tuned',
          header: 'Tuned on your data',
          grow: 2,
          minWidth: 14,
          cell: (one) =>
            test.tune ? (
              <>
                {one.version_id && (
                  <Link to={`/registry/versions/${one.version_id}`}>{one.version_name}</Link>
                )}
                <Side
                  found={one.tuned}
                  without="No candidate"
                  reason={one.not_tuned}
                  waits={one.step !== 'done'}
                />
              </>
            ) : (
              'Not asked for'
            ),
        },
        {
          id: 'cost',
          header: 'Cost of 1,000 answers',
          minWidth: 11,
          cell: (one) => <Costs one={one} />,
        },
      ]}
    />
  );
}

function Side(props: {
  found: Numbers | null | undefined;
  without: string;
  reason: string | null | undefined;
  waits: boolean;
}) {
  const { found, without, reason, waits } = props;
  if (!found) {
    if (reason) {
      return (
        <div>
          <StatusLabel tone="quiet">{without}</StatusLabel>
          <div className="nx-hint">{reason}</div>
        </div>
      );
    }
    return waits ? 'Not finished yet' : 'no data';
  }
  const against = found.difference ? AGAINST[found.difference] : AGAINST.not_comparable;
  return (
    <div>
      <Link to={`/evaluation/runs/${found.run_id}`}>
        {formatNumber(found.passed)} of {formatNumber(found.cases)} cases passed
      </Link>
      <div>
        <StatusLabel tone={against.tone}>
          {against.words}
          {found.change !== null && ` (${signed(found.change)})`}
        </StatusLabel>
      </div>
      <div className="nx-hint">
        {found.passes === true
          ? 'It meets the release rules.'
          : found.passes === false
            ? `It does not meet the release rules. ${found.why}`
            : found.why}
      </div>
      {reason && <div className="nx-hint">{reason}</div>}
    </div>
  );
}

function signed(change: number): string {
  const points = Math.round(change * 1000) / 10;
  return `${points > 0 ? '+' : ''}${formatNumber(points)} points`;
}

function Costs({ one }: { one: RetestModel }) {
  const found = one.tuned ?? one.untuned;
  if (!found) return 'no data';
  return (
    <div>
      {money(found.cost_per_1000)}
      <div className="nx-hint">Live version: {money(one.live_cost)}</div>
    </div>
  );
}
