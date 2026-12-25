/** The part of the form for a move that sets its limits (RTR-13). */
import {
  CheckboxField,
  formatNumber,
  formatShare,
  Load,
  type Loadable,
  Notice,
  NumberField,
  plural,
  SelectField,
  Toolbar,
} from '@nexgile/ui';
import { ACTIONS, KINDS, type LimitProposal, type LimitRow, seconds, whyNoLimit } from './limits';
import { money } from './prices';

const LABELS: Record<LimitRow['kind'], { label: string; unit: (row: LimitRow) => string }> = {
  quality: { label: 'Good answers, at least', unit: () => '%' },
  errors: { label: 'Requests without an answer, at most', unit: () => '%' },
  time: { label: '95% of the answers within', unit: () => 'seconds' },
  cost: { label: 'Mean cost of a request, at most', unit: (row) => row.currency },
};

const HINTS: Record<LimitRow['kind'], string> = {
  quality:
    'The frontier model of the model line answers a part of the requests, too, and a judge says whether the new model is as good. This costs extra.',
  errors: 'Another model answers such a request, so the agent does not notice.',
  time: 'From the request to the end of the answer.',
  cost: 'With the stronger model that answers a hard case instead.',
};

const ACTION_OPTIONS = (Object.keys(ACTIONS) as LimitRow['action'][]).map((value) => ({
  value,
  label: ACTIONS[value],
}));

export function LimitFields(props: {
  proposal: Loadable<LimitProposal | null>;
  rows: LimitRow[];
  onChange: (rows: LimitRow[]) => void;
  goesOnAlone: boolean;
  onGoesOnAlone: (value: boolean) => void;
  error: string | null | undefined;
}) {
  const { proposal, rows, onChange, error } = props;
  const hasLimit = rows.some((row) => row.isOn);
  function change(kind: LimitRow['kind'], part: Partial<LimitRow>) {
    onChange(rows.map((row) => (row.kind === kind ? { ...row, ...part } : row)));
  }
  return (
    <fieldset className="nx-fieldset">
      <legend className="nx-label">Limits</legend>
      <div className="nx-stack">
        <p className="nx-hint">
          When the new model passes a limit, the app acts by itself and tells you. With too few
          requests it does nothing. When several limits are passed, the strongest action counts.
        </p>
        <Load state={proposal} loadingLabel="Working out limits from the old model">
          {(found) =>
            found === null ? (
              <p>Choose the new model first. Then the app proposes limits.</p>
            ) : (
              <>
                <Old found={found} />
                {rows.map((row) => (
                  <OneLimit
                    key={row.kind}
                    row={row}
                    problem={whyNoLimit(row.kind, found)}
                    onChange={(part) => change(row.kind, part)}
                  />
                ))}
                <CheckboxField
                  label="The app takes the next step by itself"
                  hint={
                    hasLimit
                      ? 'Only when the step had its minimum time and requests, and every limit was measured and kept. This counts for the end of the move, too.'
                      : 'This needs at least one limit.'
                  }
                  checked={hasLimit && props.goesOnAlone}
                  onChange={(checked) => props.onGoesOnAlone(checked && hasLimit)}
                />
              </>
            )
          }
        </Load>
        {error && <Notice tone="bad" title={error} />}
      </div>
    </fieldset>
  );
}

function Old({ found: { old } }: { found: LimitProposal }) {
  if (old === null || old.requests === 0) {
    return <p>Nothing is known about the old model, so these numbers are only a start.</p>;
  }
  const parts = [];
  if (old.error_percent !== null) {
    parts.push(`${formatShare(old.error_percent / 100)} of them without an answer`);
  }
  if (old.p95_ms !== null) parts.push(`95% within ${seconds(old.p95_ms)}`);
  if (old.cost !== null) parts.push(`${money(old.cost)} for each`);
  return (
    <p>
      “{old.name}” had {plural(old.requests, 'request', 'requests')} of this task in the last{' '}
      {formatNumber(old.days)} days: {parts.join(', ')}.
    </p>
  );
}

function OneLimit(props: {
  row: LimitRow;
  problem: string | null;
  onChange: (part: Partial<LimitRow>) => void;
}) {
  const { row, problem, onChange } = props;
  const name = KINDS[row.kind];
  const { label, unit } = LABELS[row.kind];
  const isQuality = row.kind === 'quality';
  return (
    <div className="nx-stack">
      <CheckboxField
        label={name}
        hint={problem ?? HINTS[row.kind]}
        checked={row.isOn}
        onChange={(checked) => onChange({ isOn: checked && problem === null })}
      />
      {row.isOn && (
        <Toolbar label={`Limit for the ${name.toLowerCase()}`}>
          <NumberField
            label={label}
            unit={unit(row)}
            value={row.value}
            onChange={(value) => onChange({ value })}
          />
          <SelectField
            label="Otherwise"
            options={ACTION_OPTIONS}
            value={row.action}
            onChange={(action) => onChange({ action: action as LimitRow['action'] })}
          />
          <NumberField
            label="Counted: the last"
            unit={isQuality ? 'scores' : 'requests'}
            value={row.requests}
            onChange={(requests) => onChange({ requests })}
          />
          <NumberField
            label="Passed for at least"
            unit="minutes"
            value={row.minutes}
            onChange={(minutes) => onChange({ minutes })}
          />
          {isQuality && (
            <>
              <NumberField
                label="Answers that get a score"
                unit="%"
                value={row.sample}
                onChange={(sample) => onChange({ sample })}
              />
              <NumberField
                label="The scores may cost, in all"
                unit={row.currency}
                value={row.budget}
                onChange={(budget) => onChange({ budget })}
              />
            </>
          )}
        </Toolbar>
      )}
    </div>
  );
}
