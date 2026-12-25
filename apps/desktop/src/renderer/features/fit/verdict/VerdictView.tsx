/** Everything behind one answer: what is missing, what to watch out for, and every rule. */
import {
  Card,
  type Column,
  DataTable,
  formatDateTime,
  Notice,
  StatusLabel,
  type Tone,
} from '@nexgile/ui';
import type { Schemas } from '@nexgile/api-client';
import { type Finding, VERDICTS, type Verdict } from './words';

const OUTCOMES: Record<Finding['outcome'], { tone: Tone; text: string }> = {
  passed: { tone: 'good', text: 'Passed' },
  failed: { tone: 'bad', text: 'Failed' },
  unknown: { tone: 'warn', text: 'Not known' },
};

const RULES: ReadonlyArray<Column<Finding>> = [
  { id: 'rule', header: 'Rule', grow: 2, cell: (it) => it.title },
  {
    id: 'outcome',
    header: 'Result',
    cell: (it) => (
      <StatusLabel tone={OUTCOMES[it.outcome].tone}>{OUTCOMES[it.outcome].text}</StatusLabel>
    ),
  },
  { id: 'value', header: 'Found', cell: (it) => it.value ?? '' },
  { id: 'limit', header: 'Limit', cell: (it) => it.limit ?? '' },
  { id: 'detail', header: 'Why', grow: 3, cell: (it) => it.detail },
  {
    id: 'points',
    header: 'Points to',
    cell: (it) => (it.points_to ? VERDICTS[it.points_to] : ''),
  },
];

type Score = Schemas['FitScore'];
const POINTS = ['Speaks against tuning', 'Speaks partly for tuning', 'Speaks for tuning'];
const POINT_TONES: readonly Tone[] = ['bad', 'warn', 'good'];

const SCORES: ReadonlyArray<Column<Score>> = [
  { id: 'name', header: 'Looked at', cell: (it) => it.name },
  {
    id: 'points',
    header: 'Points',
    cell: (it) =>
      it.points === null ? (
        <StatusLabel tone="quiet">Not known</StatusLabel>
      ) : (
        <StatusLabel tone={POINT_TONES[it.points] ?? 'quiet'}>
          {`${it.points} of 2. ${POINTS[it.points] ?? ''}`}
        </StatusLabel>
      ),
  },
  { id: 'detail', header: 'Why', grow: 3, cell: (it) => it.detail },
];

export function VerdictView({ verdict }: { verdict: Verdict }) {
  const against = verdict.findings.filter((it) => it.points_to !== null).length;
  return (
    <>
      {verdict.missing.length > 0 && (
        <Card title="What is missing">
          <p>The answer can change when all of this is done.</p>
          <ul>
            {verdict.missing.map((it) => (
              <li key={it}>{it}</li>
            ))}
          </ul>
        </Card>
      )}
      {verdict.warnings.length > 0 && (
        <Notice tone="warn" title="Watch out">
          <ul>
            {verdict.warnings.map((it) => (
              <li key={it}>{it}</li>
            ))}
          </ul>
        </Notice>
      )}
      <Card title="Every rule and what it found">
        <p>
          Decided {formatDateTime(verdict.decided_at)} by written rules, version{' '}
          {verdict.rules_version}. No language model took part.{' '}
          {against > 1 &&
            `${against} rules speak against tuning. The first one that counts is “${verdict.decided_by.title}”.`}
        </p>
        <DataTable
          label="Every rule and what it found"
          layout="fit"
          columns={RULES}
          rows={verdict.findings}
          rowId={(it) => it.rule}
        />
      </Card>
      <Card title="How well the task suits tuning">
        <p>The points explain the answer. Only the rules decide it.</p>
        <DataTable
          label="How well the task suits tuning"
          layout="fit"
          columns={SCORES}
          rows={verdict.scores}
          rowId={(it) => it.name}
        />
      </Card>
    </>
  );
}
