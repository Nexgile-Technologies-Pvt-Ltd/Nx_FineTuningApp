import { type Column, DataTable, EmptyState, formatDateTime, type RowSource } from '@nexgile/ui';
import type { ReactNode } from 'react';
import { useNavigate } from 'react-router';
import type { Failure } from './failures';
import { address } from './project';
import { whyFailed } from './themeWords';
import { SideLabel } from './words';

const columns: Array<Column<Failure>> = [
  {
    id: 'question',
    header: 'Question',
    cell: (row) => <span dir="auto">{row.question || 'No text'}</span>,
    minWidth: 11,
    grow: 3,
  },
  {
    id: 'answer',
    header: 'Answer',
    cell: (row) => <span dir="auto">{row.answer}</span>,
    minWidth: 9,
    grow: 3,
  },
  { id: 'why', header: 'Why it is here', cell: whyFailed, minWidth: 12, grow: 2 },
  { id: 'side', header: 'Use', cell: (row) => <SideLabel side={row.side} />, minWidth: 8 },
  { id: 'at', header: 'When', cell: (row) => formatDateTime(row.at), minWidth: 12 },
];

/** Answers that went wrong. A row opens the whole request. */
export function FailureTable(props: {
  label: string;
  projectId: string;
  rows: RowSource<Failure>;
  selected?: ReadonlySet<string>;
  onSelectedChange?: (selected: ReadonlySet<string>) => void;
  selectionActions?: ReactNode;
}) {
  const { label, projectId, rows, selected, onSelectedChange, selectionActions } = props;
  const navigate = useNavigate();
  return (
    <DataTable
      label={label}
      columns={columns}
      rows={rows}
      rowId={(row) => row.id}
      onOpenRow={(row) => navigate(address(`/items/${row.id}`, projectId))}
      {...(selected && onSelectedChange ? { selected, onSelectedChange, selectionActions } : {})}
      whenEmpty={
        <EmptyState title="No answer went wrong">
          That is what the app knows. People say so with their feedback, graders look at a sample,
          and the app itself sees cut answers and requests without one.
        </EmptyState>
      }
    />
  );
}
