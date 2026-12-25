/** Why one model answers and the others do not. For the test field and for the log. */
import type { Schemas } from '@nexgile/api-client';
import { DataTable, formatMoney, NO_VALUE, StatusLabel, type Tone } from '@nexgile/ui';
import { KINDS } from './words';

export type Candidate = Schemas['CandidateView'];

const VERDICTS: Record<Candidate['verdict'], { tone: Tone; words: string }> = {
  chosen: { tone: 'good', words: 'Answers' },
  not_needed: { tone: 'quiet', words: 'Next in line' },
  refused: { tone: 'bad', words: 'Not allowed' },
  failed: { tone: 'warn', words: 'Failed' },
};

export function CandidatesTable({ candidates }: { candidates: readonly Candidate[] }) {
  return (
    <DataTable
      label="Models that were looked at"
      layout="fit"
      rows={candidates}
      rowId={(row) => row.target_id}
      columns={[
        { id: 'name', header: 'Model', cell: (row) => row.name, grow: 2 },
        { id: 'kind', header: 'Kind', cell: (row) => KINDS[row.kind] },
        {
          id: 'verdict',
          header: 'Result',
          cell: (row) => (
            <StatusLabel tone={VERDICTS[row.verdict].tone}>
              {VERDICTS[row.verdict].words}
            </StatusLabel>
          ),
        },
        { id: 'reason', header: 'Why', cell: (row) => row.reason, grow: 3, minWidth: 14 },
        {
          id: 'cost',
          header: 'Expected cost',
          align: 'end',
          cell: (row) => expectedCost(row),
        },
      ]}
    />
  );
}

/** What the decision went by, for a `KeyValueList`. */
export function decisionFacts(decision: {
  task: string | null;
  unknown_task: boolean;
  limit_names: string[];
  rule_names: string[];
}) {
  return [
    {
      label: 'Task',
      value:
        decision.task ??
        (decision.unknown_task ? 'The policy does not know this task' : 'Not recognised'),
    },
    {
      label: 'Hard limits that count',
      value: decision.limit_names.join(', ') || 'None',
    },
    {
      label: 'Rules that fit',
      value:
        decision.rule_names.length > 1
          ? `${decision.rule_names.join(', ')}. The first one decided.`
          : (decision.rule_names[0] ?? 'None'),
    },
  ];
}

function expectedCost({ estimated_cost: cost }: Candidate): string {
  return cost ? formatMoney(Number(cost.amount_micros), cost.currency) : NO_VALUE;
}
