/** The result of a run about general skills: each skill before and after tuning (EVL-12). */
import type { Schemas } from '@nexgile/api-client';
import { Card, type Column, DataTable, Notice, StatusLabel, type Tone } from '@nexgile/ui';
import { pointsWords } from './release-words';
import { Rate } from './SafetyResults';
import { Limits } from './SuiteDialog';

type GeneralReport = Schemas['GeneralReport'];
type Group = Schemas['GeneralGroup'];

const STATUS: Record<Group['status'], { tone: Tone; words: string; title: string }> = {
  ok: {
    tone: 'good',
    words: 'No drop above the limit',
    title: 'Tuning cost the model no general skills that these tests can see.',
  },
  dropped: {
    tone: 'bad',
    words: 'Clearly worse',
    title: 'Tuning cost the model general skills.',
  },
  not_compared: {
    tone: 'warn',
    words: 'Not compared',
    title: 'This run cannot say whether tuning cost the model general skills.',
  },
};

export function GeneralVerdict({ general }: { general: GeneralReport }) {
  const { tone, title } = STATUS[general.status];
  return (
    <>
      <Notice tone={tone} title={title}>
        <span dir="auto">{general.detail}</span>
      </Notice>
      {general.notes.map((note) => (
        <Notice key={note} tone="info">
          <span dir="auto">{note}</span>
        </Notice>
      ))}
    </>
  );
}

const COLUMNS: ReadonlyArray<Column<Group>> = [
  { id: 'name', header: 'Skill', minWidth: 10, cell: (row) => row.name },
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
    id: 'status',
    header: 'Result',
    minWidth: 20,
    grow: 3,
    cell: (row) => (
      <>
        <StatusLabel tone={STATUS[row.status].tone}>{STATUS[row.status].words}</StatusLabel>
        <div dir="auto">{row.detail}</div>
      </>
    ),
  },
];

export function GeneralGroups({ general }: { general: GeneralReport }) {
  return (
    <div className="nx-stack">
      <DataTable
        label="General skills before and after tuning"
        layout="fit"
        columns={COLUMNS}
        rows={general.groups}
        rowId={(row) => row.name}
      />
      <p className="nx-hint">
        The two shares below each number show between which values the true rate lies, with 95%
        confidence. A drop counts when it is clear and larger than {pointsWords(general.limit)}. The
        rules for a release set this limit. For following instructions the form of an answer counts,
        because the question asks for it. For the other skills only the content counts.
      </p>
      <Card title="What was tested">
        <Limits limits={general.limits} />
      </Card>
    </div>
  );
}
