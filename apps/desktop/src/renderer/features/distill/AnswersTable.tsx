/** Answers of the teacher, a page at a time, with the whole text of the one that is open. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  type Column,
  DataTable,
  EmptyState,
  formatNumber,
  KeyValueList,
  useCursorRows,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import type { AnswerItem, Run, Why } from './data';
import { WHY } from './words';

export interface AnswerFilter {
  kept?: boolean;
  why?: Why;
  /** Only answers to these prompts, by number. */
  first?: number;
  last?: number;
}

const columnsOf = (run: Run): ReadonlyArray<Column<AnswerItem>> => [
  { id: 'number', header: 'Prompt', minWidth: 5, grow: 0, cell: (it) => formatNumber(it.number) },
  { id: 'prompt', header: 'Question', minWidth: 14, grow: 2, cell: (it) => it.prompt },
  { id: 'answer', header: 'Answer', minWidth: 16, grow: 3, cell: (it) => it.answer || 'None' },
  ...(run.teachers.length > 1
    ? [
        {
          id: 'teacher',
          header: 'Teacher',
          minWidth: 9,
          cell: (it: AnswerItem) => teacherOf(run, it),
        },
      ]
    : []),
  {
    id: 'characters',
    header: 'Characters',
    minWidth: 7,
    grow: 0,
    align: 'end',
    cell: (it) => formatNumber(it.characters),
  },
  {
    id: 'why',
    header: 'Result',
    minWidth: 9,
    cell: (it) => (it.why ? WHY[it.why].name : 'Kept'),
  },
];

/** Nobody was asked when there is none. */
function teacherOf(run: Run, answer: AnswerItem): string {
  if (answer.teacher_id === null) return 'nobody';
  return run.teachers.find((it) => it.id === answer.teacher_id)?.name ?? answer.teacher_id;
}

export function AnswersTable({ run, filter }: { run: Run; filter: AnswerFilter }) {
  const [opened, setOpened] = useState<AnswerItem | null>(null);
  const rows = useCursorRows<AnswerItem>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/distill/runs/{run_id}/answers/list', {
          params: {
            path: { run_id: run.id },
            query: { ...filter, limit, ...(cursor ? { after: Number(cursor) } : {}) },
          },
          signal,
        }),
      );
      return { items: page.items, nextCursor: page.next_after };
    },
    [run.id, filter.kept, filter.why, filter.first, filter.last],
  );
  if (opened)
    return (
      <div className="nx-stack">
        <div>
          <Button size="small" icon="chevronLeft" onClick={() => setOpened(null)}>
            Back to the list
          </Button>
        </div>
        <KeyValueList
          items={[
            { label: 'Prompt', value: `${formatNumber(opened.number)}, answer ${opened.sample}` },
            { label: 'Teacher', value: teacherOf(run, opened) },
            { label: 'Result', value: opened.why ? WHY[opened.why].name : 'Kept' },
            ...(opened.detail ? [{ label: 'Why', value: opened.detail }] : []),
          ]}
        />
        <h3>Question</h3>
        <p className="ds-text" dir="auto">
          {opened.prompt}
        </p>
        <h3>Answer</h3>
        <p className="ds-text" dir="auto">
          {opened.answer || 'There is no text.'}
        </p>
      </div>
    );
  return (
    <DataTable
      label="Answers of the teacher"
      columns={columnsOf(run)}
      rows={rows}
      rowId={(it) => it.key}
      onOpenRow={setOpened}
      whenEmpty={<EmptyState title="There is no such answer">Nothing was found.</EmptyState>}
    />
  );
}
