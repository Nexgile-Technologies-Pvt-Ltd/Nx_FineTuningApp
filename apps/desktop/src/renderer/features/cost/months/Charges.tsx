/** The rows of the file for the finance system. */
import { type Column, DataTable, EmptyState, SelectField, Toolbar } from '@nexgile/ui';
import { ACTIVITIES } from '../text';
import {
  type Charge,
  chargeSum,
  inFile,
  isWanted,
  NOT_ASSIGNED,
  type Only,
  shortMonth,
} from './words';

const ALL = 'all';

interface Props {
  charges: Charge[];
  only: Only;
  onOnly: (only: Only) => void;
}

export function Charges({ charges, only, onOnly }: Props) {
  if (charges.length === 0) {
    return (
      <EmptyState title="No costs in this month">
        Costs appear here by themselves when a job runs or a model answers a request.
      </EmptyState>
    );
  }
  const shown = charges.filter((it) => isWanted(it, only));
  const choose = (name: keyof Only) => (value: string) => {
    const { [name]: _, ...rest } = only;
    // a value has a sign in front, so that "" and "all" stay apart
    onOnly(value === ALL ? rest : { ...rest, [name]: value.slice(1) });
  };
  const field = (name: keyof Only, label: string, all: string) => (
    <SelectField<string>
      label={label}
      value={only[name] === undefined ? ALL : `=${only[name]}`}
      onChange={choose(name)}
      options={[
        { value: ALL, label: all },
        ...[...new Set(charges.map((it) => it[name] ?? ''))]
          .sort()
          .map((value) => ({ value: `=${value}`, label: value || NOT_ASSIGNED })),
      ]}
    />
  );
  return (
    <div className="nx-stack">
      <Toolbar label="Filters">
        {field('business_unit', 'Business unit', 'All business units')}
        {field('cost_centre', 'Cost centre', 'All cost centres')}
      </Toolbar>
      <DataTable
        label="Costs in the file"
        columns={columns}
        rows={shown}
        rowId={rowId}
        whenEmpty={
          <EmptyState title="No costs for this choice">
            Choose another business unit or cost centre.
          </EmptyState>
        }
      />
    </div>
  );
}

const rowId = (row: Charge): string =>
  [
    row.original_month,
    row.business_unit,
    row.cost_centre,
    row.project?.id,
    row.line?.id,
    row.activity,
    row.currency,
  ].join('|');

const withCode = (name: string | null, code: string): string =>
  code ? `${inFile(name)} (${code})` : inFile(name);

const columns: Array<Column<Charge>> = [
  {
    id: 'original',
    header: 'From',
    cell: (row) => shortMonth(row.original_month),
    sortValue: (row) => row.original_month,
    minWidth: 6,
    grow: 0,
  },
  {
    id: 'unit',
    header: 'Business unit',
    cell: (row) => withCode(row.business_unit, row.business_unit_code),
    sortValue: (row) => row.business_unit,
    minWidth: 10,
    grow: 2,
  },
  {
    id: 'centre',
    header: 'Cost centre',
    cell: (row) => withCode(row.cost_centre, row.cost_centre_code),
    sortValue: (row) => row.cost_centre,
    minWidth: 11,
  },
  {
    id: 'line',
    header: 'Model line',
    cell: (row) => row.line?.label ?? row.project?.label ?? NOT_ASSIGNED,
    sortValue: (row) => row.line?.label ?? null,
    minWidth: 10,
    grow: 2,
  },
  {
    id: 'activity',
    header: 'Kind of work',
    cell: (row) => ACTIVITIES[row.activity],
    sortValue: (row) => ACTIVITIES[row.activity],
    minWidth: 11,
    grow: 0,
  },
  {
    id: 'amount',
    header: 'Cost',
    cell: chargeSum,
    // for the order only. Two currencies are never added up on the screen
    sortValue: (row) => (row.exact_amount === null ? null : Number(row.exact_amount)),
    align: 'end',
    minWidth: 8,
  },
];
