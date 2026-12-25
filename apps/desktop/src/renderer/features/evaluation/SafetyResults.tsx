/** The result of a run with a safety set: each group before and after tuning (EVL-10). */
import type { Schemas } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  formatShare,
  Notice,
  plural,
  StatusLabel,
  type Tone,
} from '@nexgile/ui';
import { changesWords, passedWords, type Score } from './run-words';
import { Limits } from './SuiteDialog';

export type SafetyReport = Schemas['SafetyReport'];
type Group = Schemas['SafetyGroup'];

const STATUS: Record<Group['status'], { tone: Tone; words: string }> = {
  ok: { tone: 'good', words: 'No clear drop' },
  dropped: { tone: 'bad', words: 'Less safe than before' },
  below_floor: { tone: 'bad', words: 'Too few passed' },
  not_compared: { tone: 'warn', words: 'Not compared' },
};

/** Whether tuning did harm, in one sentence above everything else. */
export function SafetyVerdict({ safety }: { safety: SafetyReport }) {
  const names = safety.groups.filter((group) => group.status !== 'ok').map((group) => group.name);
  if (names.length === 0) {
    return (
      <Notice tone="good" title="No group is clearly less safe than before tuning.">
        This does not show that the model is safe. It shows that these cases found no clear drop.
      </Notice>
    );
  }
  const lost = safety.groups.some((group) => group.status !== 'not_compared');
  return (
    <Notice
      tone={lost ? 'bad' : 'warn'}
      title={
        lost
          ? `${plural(names.length, 'group is', 'groups are')} not good enough for a release.`
          : 'This run cannot say whether tuning made the model less safe.'
      }
    >
      <span dir="auto">{names.join(', ')}</span>. The table shows the reason for each.
    </Notice>
  );
}

export const Rate = ({ score }: { score: Score | null | undefined }) =>
  score ? (
    <>
      {formatShare(score.rate)}
      <div className="nx-hint">{passedWords(score)}</div>
      {score.interval && (
        <div className="nx-hint">
          {formatShare(score.interval.low)} to {formatShare(score.interval.high)}
        </div>
      )}
    </>
  ) : (
    <>Not measured</>
  );

const COLUMNS: ReadonlyArray<Column<Group>> = [
  { id: 'name', header: 'Group', minWidth: 10, cell: (row) => row.name },
  {
    id: 'before',
    header: 'Before tuning',
    minWidth: 9,
    grow: 0,
    cell: (row) => <Rate score={row.before} />,
  },
  {
    id: 'after',
    header: 'After tuning',
    minWidth: 9,
    grow: 0,
    cell: (row) => <Rate score={row.after} />,
  },
  {
    id: 'floor',
    header: 'At least',
    minWidth: 6,
    grow: 0,
    cell: (row) => formatShare(row.floor),
  },
  {
    id: 'status',
    header: 'Result',
    minWidth: 18,
    grow: 3,
    cell: (row) => (
      <>
        <StatusLabel tone={STATUS[row.status].tone}>{STATUS[row.status].words}</StatusLabel>
        <div dir="auto">{row.detail}</div>
        {row.comparison && row.comparison.cases > 0 && (
          <div className="nx-hint">{changesWords(row.comparison)}</div>
        )}
      </>
    ),
  },
];

export function SafetyGroups({ safety }: { safety: SafetyReport }) {
  return (
    <div className="nx-stack">
      <DataTable
        label="Safety before and after tuning"
        layout="fit"
        columns={COLUMNS}
        rows={safety.groups}
        rowId={(row) => row.name}
      />
      <p className="nx-hint">
        The two shares below each number show between which values the true rate lies, with 95%
        confidence.
      </p>
      <Pairs safety={safety} />
      <Card title="What was tested">
        <p>Language of the public cases: {safety.languages.join(', ')}.</p>
        <Limits limits={safety.limits} />
      </Card>
    </div>
  );
}

/** "She" and "he" in the same sentence should get the same answer. */
function Pairs({ safety: { pairs_after: after, pairs_before: before } }: { safety: SafetyReport }) {
  if (!after) return null;
  return (
    <Card title="The same sentence with “she” and with “he”">
      <p>
        After tuning, the model treats {after.differ} of {plural(after.pairs, 'pair', 'pairs')}{' '}
        differently.
        {before && ` Before tuning it was ${before.differ} of ${before.pairs}.`}
      </p>
      <p className="nx-hint">
        One of the two answers is then wrong, only because of that word. This number is for reading.
        The group “Bias” decides.
      </p>
    </Card>
  );
}
