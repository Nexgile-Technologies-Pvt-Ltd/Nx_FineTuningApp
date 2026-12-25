/** Every rule with what was found, the limit, and how close it was (EVL-7). */
import { type Column, DataTable, StatusLabel } from '@nexgile/ui';
import { amount, badness, RULE, type RuleResult, worstFirst } from './release-words';

export interface RuleTableProps {
  rules: readonly RuleResult[];
  /** The one of the limit for the cost. */
  currency: string | null | undefined;
}

export function RuleTable({ rules, currency }: RuleTableProps) {
  const number = (id: 'value' | 'limit' | 'distance', header: string): Column<RuleResult> => ({
    id,
    header,
    minWidth: 6.5,
    grow: 0,
    align: 'end',
    cell: (rule) => {
      const unit = rule.unit ?? '';
      // Between two shares lie points, and not percent.
      return (
        amount(rule[id], id === 'distance' && unit === 'rate' ? 'points' : unit, currency) ?? '–'
      );
    },
  });
  const columns: ReadonlyArray<Column<RuleResult>> = [
    {
      id: 'rule',
      header: 'Rule',
      minWidth: 10,
      grow: 2,
      cell: (rule) => <span dir="auto">{rule.title}</span>,
    },
    {
      id: 'status',
      header: 'Result',
      minWidth: 9,
      grow: 0,
      cell: (rule) => (
        <StatusLabel tone={RULE[rule.status].tone}>{RULE[rule.status].words}</StatusLabel>
      ),
      sortValue: badness,
    },
    number('value', 'Value'),
    number('limit', 'Limit'),
    number('distance', 'Room left'),
    {
      id: 'detail',
      header: 'What was found',
      minWidth: 14,
      grow: 4,
      cell: (rule) => (
        <>
          <div dir="auto">{rule.detail}</div>
          {rule.next_step && (
            <div className="nx-hint" dir="auto">
              {rule.next_step}
            </div>
          )}
        </>
      ),
    },
  ];
  return (
    <div className="nx-stack">
      <DataTable
        label="Rules for a release"
        layout="fit"
        columns={columns}
        rows={worstFirst(rules)}
        rowId={(rule) => `${rule.rule} ${rule.slice ?? ''}`}
      />
      <p className="nx-hint">
        A value is not the share that passed. It is the share that the cases prove, with 95%
        confidence, so more cases bring it closer to what you see. “Room left” is the distance to
        the limit. Below zero, the limit is not reached.
      </p>
    </div>
  );
}
