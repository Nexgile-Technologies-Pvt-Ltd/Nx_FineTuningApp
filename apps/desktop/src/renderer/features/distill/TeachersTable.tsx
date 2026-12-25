/** Who teaches what, when a distillation has several teachers (DST-13). */
import { type Column, DataTable, formatNumber, StatusLabel } from '@nexgile/ui';
import type { Plan, Run, RunTeacher } from './data';
import { asTitle, costRange, partInWords } from './words';

interface Row {
  id: string;
  name: string;
  part: string;
  prompts: number;
  leftOut: string | null;
  testCases?: number;
  cost?: string;
}

const COLUMNS: ReadonlyArray<Column<Row>> = [
  {
    id: 'name',
    header: 'Teacher',
    minWidth: 12,
    grow: 2,
    cell: (it) => (
      <>
        <strong>{it.name}</strong>
        {it.leftOut !== null && (
          <>
            <div>
              <StatusLabel tone="warn">Locked, so it does nothing</StatusLabel>
            </div>
            <div className="nx-hint">{it.leftOut}</div>
          </>
        )}
      </>
    ),
  },
  { id: 'part', header: 'What it teaches', minWidth: 12, grow: 2, cell: (it) => it.part },
  {
    id: 'prompts',
    header: 'Prompts',
    align: 'end',
    minWidth: 5,
    cell: (it) => formatNumber(it.prompts),
  },
];

const OF_THE_PLAN: ReadonlyArray<Column<Row>> = [
  ...COLUMNS,
  {
    id: 'cases',
    header: 'Test cases about it',
    align: 'end',
    minWidth: 6,
    cell: (it) => formatNumber(it.testCases ?? 0),
  },
  { id: 'cost', header: 'Cost', align: 'end', minWidth: 9, cell: (it) => it.cost },
];

export function TeachersOfPlan({ plan, scores }: { plan: Plan; scores: boolean }) {
  return (
    <DataTable
      label="Teachers"
      layout="fit"
      columns={OF_THE_PLAN}
      rowId={(it) => it.id}
      rows={plan.teachers.map((it) => ({
        id: it.teacher.id,
        name: it.teacher.name,
        part: asTitle(partInWords(it)),
        prompts: it.prompts,
        leftOut: it.left_out?.detail ?? null,
        testCases: it.test_cases,
        cost: it.left_out ? 'nothing' : scores ? 'in the training' : costRange(it.cost),
      }))}
    />
  );
}

export function TeachersOfRun({ teachers }: { teachers: Run['teachers'] }) {
  return (
    <DataTable
      label="Teachers"
      layout="fit"
      columns={COLUMNS}
      rowId={(it) => it.id}
      rows={teachers.map((it: RunTeacher) => ({
        id: it.id,
        name: it.name,
        part: asTitle(partInWords(it)),
        prompts: it.prompts,
        leftOut: it.left_out,
      }))}
    />
  );
}
