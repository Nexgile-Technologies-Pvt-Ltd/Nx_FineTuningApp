import type { Schemas } from '@nexgile/api-client';
import { Button, EmptyState, formatNumber } from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { confidenceWords, passageWords } from './words';

export type Passage = Schemas['DocumentPage']['passages'][number];
type Table = NonNullable<Passage['table']>;

const FIRST_ROWS = 30;

/** The text of a page, passage by passage, in reading order. */
export function Passages(props: {
  page: Schemas['DocumentPage'];
  chosen: readonly Passage[];
  /** Null when the file has no places to show. */
  onChoose: ((passage: Passage) => void) | null;
  goTo: (page: number) => void;
}) {
  const { page, chosen, onChoose, goTo } = props;
  const first = useRef<HTMLLIElement>(null);
  const firstId = chosen[0]?.id;
  useEffect(() => {
    if (firstId) first.current?.scrollIntoView({ block: 'nearest' });
  }, [firstId]);
  if (page.passages.length === 0) {
    return (
      <EmptyState title="No text on this page">
        The page can be empty, or hold only a picture.
      </EmptyState>
    );
  }
  return (
    <ol className="sources-passages">
      {page.passages.map((passage) => {
        const isChosen = chosen.some(({ id }) => id === passage.id);
        const other = passage.positions.find((position) => position.page !== page.number);
        return (
          <li
            key={passage.id}
            ref={passage.id === firstId ? first : undefined}
            className="sources-passage"
            data-kind={passage.kind}
            data-chosen={isChosen || undefined}
          >
            {onChoose ? (
              <Button
                size="small"
                variant="quiet"
                aria-pressed={isChosen}
                aria-label={`Show passage ${passage.index + 1} on the page`}
                onClick={() => onChoose(passage)}
              >
                {passage.index + 1}
              </Button>
            ) : (
              <span className="sources-passage-note">{passage.index + 1}</span>
            )}
            {/* biome-ignore lint/a11y/noStaticElementInteractions: the button beside it does the same with the keyboard */}
            {/* biome-ignore lint/a11y/useKeyWithClickEvents: the button beside it does the same with the keyboard */}
            <div
              onClick={({ target }) => {
                // Text that someone selects to copy is not a click, and a button does its own work.
                const isSelecting = window.getSelection()?.isCollapsed === false;
                if (isSelecting || (target as Element).closest('button')) return;
                onChoose?.(passage);
              }}
            >
              <p className="sources-passage-note">
                {[passageWords(passage), confidenceWords(passage.confidence)]
                  .filter(Boolean)
                  .join(', ')}
              </p>
              <Content passage={passage} />
              {other && (
                <Button size="small" variant="quiet" onClick={() => goTo(other.page)}>
                  {`Also on page ${formatNumber(other.page)}`}
                </Button>
              )}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

export function Content({ passage }: { passage: Passage }) {
  if (passage.table) return <TableContent table={passage.table} />;
  if (passage.form_field) {
    const { name, value } = passage.form_field;
    return (
      <p className="sources-passage-text" dir="auto">
        <strong>{name}:</strong> {value || '(empty)'}
      </p>
    );
  }
  return (
    <p className="sources-passage-text" dir="auto">
      {passage.text}
    </p>
  );
}

function TableContent({ table }: { table: Table }) {
  const [all, setAll] = useState(false);
  const shown = all ? table.rows : Math.min(table.rows, FIRST_ROWS);
  const rows: Table['cells'][] = Array.from({ length: shown }, () => []);
  for (const cell of table.cells) rows[cell.row]?.push(cell);
  return (
    <div className="nx-stack">
      <div className="sources-table">
        <table dir="auto">
          <tbody>
            {rows.map((cells, row) => (
              <tr key={row}>
                {cells.map((cell) => {
                  const Cell = cell.is_header ? 'th' : 'td';
                  return (
                    <Cell
                      key={cell.column}
                      colSpan={cell.column_span}
                      rowSpan={Math.min(cell.row_span, shown - row)}
                      dir="auto"
                    >
                      {cell.text}
                    </Cell>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {shown < table.rows && (
        <div>
          <Button size="small" onClick={() => setAll(true)}>
            {`Show all ${formatNumber(table.rows)} rows`}
          </Button>
        </div>
      )}
    </div>
  );
}
