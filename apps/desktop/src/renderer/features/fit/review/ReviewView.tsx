/** What an answer expected beside what happened after it. */
import {
  type Column,
  DataTable,
  formatDateTime,
  KeyValueList,
  Notice,
  StatusLabel,
} from '@nexgile/ui';
import { VERDICTS } from '../verdict/words';
import { compared, type Details, GROUPS, OUTCOMES, type Review, WAITING } from './words';

export function Outcome({ review }: { review: Review }) {
  const { label, tone } = review.outcome ? OUTCOMES[review.outcome] : WAITING;
  return <StatusLabel tone={tone}>{label}</StatusLabel>;
}

type Row = ReturnType<typeof compared>[number];

function Lines({ lines }: { lines: string[] }) {
  const [first, ...more] = lines.filter(Boolean);
  return (
    <>
      <span>{first}</span>
      {more.map((it) => (
        <span key={it} className="nx-hint fit-hint">
          {it}
        </span>
      ))}
    </>
  );
}

const COLUMNS: ReadonlyArray<Column<Row>> = [
  { id: 'name', header: 'Compared', cell: (it) => it.name },
  { id: 'expected', header: 'Expected', grow: 3, cell: (it) => <Lines lines={it.expected} /> },
  { id: 'measured', header: 'Measured', grow: 3, cell: (it) => <Lines lines={it.measured} /> },
];

export function ReviewView({ details }: { details: Details }) {
  const { review, measured } = details;
  const again = review.again.length;
  return (
    <div className="nx-stack">
      <div className="nx-row">
        <Outcome review={review} />
        <span>{review.reason}</span>
      </div>
      <KeyValueList
        items={[
          { label: 'Answer', value: review.headline },
          {
            label: 'Given',
            value: [
              formatDateTime(review.decided_at),
              again > 0 && `The same answer came again ${again === 1 ? 'once' : `${again} times`}.`,
            ]
              .filter(Boolean)
              .join('. '),
          },
          review.checked_at
            ? { label: 'Checked', value: formatDateTime(review.checked_at) }
            : { label: 'Check date', value: formatDateTime(review.check_at) },
          ...(review.replaced_by
            ? [{ label: 'Ended by', value: `A newer answer: ${VERDICTS[review.replaced_by]}` }]
            : []),
          { label: 'Counted under', value: GROUPS[review.group].label },
        ]}
      />
      {measured.stopped && <Notice tone="info" title={measured.stopped} />}
      <DataTable
        label="Expected and measured"
        layout="fit"
        columns={COLUMNS}
        rows={compared(details)}
        rowId={(it) => it.id}
      />
      <p className="nx-hint">
        {review.checked_at
          ? `These numbers were kept on the day of the check. They count until ${formatDateTime(measured.until)}.`
          : 'These are the numbers of today. The app decides on the check date, and keeps them then.'}
      </p>
    </div>
  );
}
