import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
  type ReactNode,
} from 'react';

import { cx } from '../lib/cx';
import { formatNumber, plural } from '../lib/format';
import type { RowSource } from '../lib/rows';
import { Button } from './Button';
import { Icon } from './Icon';
import { EmptyState, ErrorState, LoadingState, Notice } from './states';

export interface Column<Row> {
  id: string;
  header: string;
  cell: (row: Row) => ReactNode;
  /** The narrowest the column may get, in rem. 8 when left out. */
  minWidth?: number;
  /** Its share of the space that is left. 1 when left out, 0 for a fixed width. */
  grow?: number;
  /** Numbers go to the end, so that their digits line up. */
  align?: 'start' | 'end';
  /** Makes the column sortable when `rows` is an array. Null goes last. */
  sortValue?: (row: Row) => string | number | null;
  /** Makes the column sortable when the engine sorts. Use it with `onSortChange`. */
  sortable?: boolean;
}

export interface Sort {
  column: string;
  direction: 'ascending' | 'descending';
}

export interface DataTableProps<Row> {
  /** What the table lists. Read aloud when the focus enters it. */
  label: string;
  columns: ReadonlyArray<Column<Row>>;
  /** An array, or a source from `useCursorRows` or `useIndexedRows`. */
  rows: readonly Row[] | RowSource<Row>;
  /** The ID of the item. Never use the position: a selection follows the ID. */
  rowId: (row: Row) => string;
  /** Enter, or a click on the row. */
  onOpenRow?: (row: Row) => void;
  selected?: ReadonlySet<string>;
  onSelectedChange?: (selected: ReadonlySet<string>) => void;
  /** What can be done with the selected rows. */
  selectionActions?: ReactNode;
  sort?: Sort | null;
  onSortChange?: (sort: Sort) => void;
  defaultSort?: Sort;
  /** An `EmptyState` that names the first step. */
  whenEmpty?: ReactNode;
  /**
   * `scroll` draws only the visible rows, one line each. Use it for anything
   * that can grow. `fit` shows every row and wraps long text. Use it for short,
   * fixed lists.
   */
  layout?: 'scroll' | 'fit';
  /** For `scroll`: how tall the table may get, as a CSS length. */
  maxHeight?: string;
}

/** A browser cannot scroll much further than this. The table then says so. */
export const MAX_ROWS = 400_000;
const ROW_REM = 2.5;
const EXTRA_ROWS = 6;

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });

function isSource<Row>(rows: readonly Row[] | RowSource<Row>): rows is RowSource<Row> {
  return !Array.isArray(rows);
}

function sortRows<Row>(
  rows: readonly Row[],
  columns: ReadonlyArray<Column<Row>>,
  sort: Sort | null,
): readonly Row[] {
  const value = columns.find((column) => column.id === sort?.column)?.sortValue;
  if (!sort || !value) return rows;
  const sign = sort.direction === 'ascending' ? 1 : -1;
  return rows
    .map((row) => ({ row, key: value(row) }))
    .sort((a, b) => {
      if (a.key === null || b.key === null) {
        return a.key === b.key ? 0 : a.key === null ? 1 : -1;
      }
      if (typeof a.key === 'number' && typeof b.key === 'number') return sign * (a.key - b.key);
      return sign * collator.compare(String(a.key), String(b.key));
    })
    .map(({ row }) => row);
}

export function DataTable<Row>(props: DataTableProps<Row>) {
  const {
    label,
    columns,
    rows,
    rowId,
    onOpenRow,
    selected,
    onSelectedChange,
    selectionActions,
    whenEmpty,
    layout = 'scroll',
    maxHeight = '32rem',
  } = props;
  const helpId = useId();
  const scroller = useRef<HTMLDivElement>(null);
  const head = useRef<HTMLDivElement>(null);
  const [ownSort, setOwnSort] = useState<Sort | null>(props.defaultSort ?? null);
  const sort = props.sort === undefined ? ownSort : props.sort;

  const source = isSource(rows) ? rows : null;
  const sorted = useMemo(
    () => (isSource(rows) ? [] : sortRows(rows, columns, sort)),
    [rows, columns, sort],
  );
  const sourceAt = source?.at;
  const at = useCallback(
    (index: number): Row | undefined => (sourceAt ? sourceAt(index) : sorted[index]),
    [sourceAt, sorted],
  );
  const available = source ? source.count : sorted.length;
  const count = Math.min(available, MAX_ROWS);
  const total = source ? source.total : sorted.length;

  // Where each item is now. Only known when all rows are in memory.
  const places = useMemo(() => {
    if (source) return null;
    const map = new Map<string, number>();
    sorted.forEach((row, index) => map.set(rowId(row), index));
    return map;
    // `rowId` is a plain function of the row, and often written inline.
  }, [source, sorted]);

  // The row that has, or will get, the focus. It follows the item, not the place.
  const [active, setActive] = useState<{ index: number; id: string | null }>({
    index: 0,
    id: null,
  });
  const moved = active.id === null ? undefined : places?.get(active.id);
  const activeIndex = Math.max(0, Math.min(moved ?? active.index, count - 1));

  const [rowHeight, setRowHeight] = useState(ROW_REM * 16);
  const [range, setRange] = useState({ first: 0, last: 24 });
  const scrolls = layout === 'scroll';

  const measure = useCallback(() => {
    const box = scroller.current;
    if (!box || !scrolls) return;
    const height =
      ROW_REM * (parseFloat(getComputedStyle(document.documentElement).fontSize) || 16);
    setRowHeight(height);
    const space = box.clientHeight || 600;
    const first = Math.max(0, Math.floor(box.scrollTop / height) - EXTRA_ROWS);
    const last = Math.ceil((box.scrollTop + space) / height) + EXTRA_ROWS;
    setRange((old) => (old.first === first && old.last === last ? old : { first, last }));
  }, [scrolls]);

  useLayoutEffect(() => {
    measure();
    const box = scroller.current;
    if (!box || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(box);
    return () => observer.disconnect();
  }, [measure, count === 0]);

  const first = scrolls ? Math.min(range.first, Math.max(0, count - 1)) : 0;
  const last = scrolls ? Math.min(range.last, count - 1) : count - 1;
  const onVisible = source?.onVisible;
  useEffect(() => {
    if (last >= first) onVisible?.(first, last);
  }, [onVisible, first, last]);

  const shown: number[] = [];
  for (let index = first; index <= last; index += 1) shown.push(index);
  // The focused row stays, even when the user scrolls away from it.
  if (count > 0 && (activeIndex < first || activeIndex > last)) shown.push(activeIndex);

  const hasFocus = useRef(false);
  const wantsFocus = useRef(false);
  useLayoutEffect(() => {
    const lost = hasFocus.current && document.activeElement === document.body;
    if (!wantsFocus.current && !lost) return;
    wantsFocus.current = false;
    scroller.current
      ?.querySelector<HTMLElement>(`[data-row="${activeIndex}"]`)
      ?.focus({ preventScroll: true });
  });

  function moveTo(index: number) {
    const target = Math.max(0, Math.min(index, count - 1));
    const row = at(target);
    setActive({ index: target, id: row === undefined ? null : rowId(row) });
    wantsFocus.current = true;
    const box = scroller.current;
    if (!box) return;
    if (!scrolls) {
      box.querySelector(`[data-row="${target}"]`)?.scrollIntoView({ block: 'nearest' });
      return;
    }
    const headHeight = head.current?.offsetHeight ?? 0;
    const top = target * rowHeight;
    const space = box.clientHeight - headHeight;
    if (top < box.scrollTop) box.scrollTop = top;
    else if (top + rowHeight > box.scrollTop + space) box.scrollTop = top + rowHeight - space;
    measure();
  }

  function toggle(row: Row) {
    if (!onSelectedChange) return;
    const next = new Set(selected);
    const id = rowId(row);
    if (!next.delete(id)) next.add(id);
    onSelectedChange(next);
  }

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>, index: number) {
    // Leave the keys to a button or a link inside the row.
    if (event.target !== event.currentTarget) return;
    const page = Math.max(1, Math.floor((scroller.current?.clientHeight ?? 400) / rowHeight) - 2);
    const row = at(index);
    switch (event.key) {
      case 'ArrowDown':
        moveTo(index + 1);
        break;
      case 'ArrowUp':
        moveTo(index - 1);
        break;
      case 'PageDown':
        moveTo(index + page);
        break;
      case 'PageUp':
        moveTo(index - page);
        break;
      case 'Home':
        moveTo(0);
        break;
      case 'End':
        moveTo(count - 1);
        break;
      case 'Enter':
        if (!onOpenRow || row === undefined) return;
        onOpenRow(row);
        break;
      case ' ':
        if (!onSelectedChange || row === undefined) return;
        toggle(row);
        break;
      default:
        return;
    }
    event.preventDefault();
  }

  function changeSort(column: Column<Row>) {
    const next: Sort = {
      column: column.id,
      direction:
        sort?.column === column.id && sort.direction === 'ascending' ? 'descending' : 'ascending',
    };
    if (props.sort === undefined) setOwnSort(next);
    props.onSortChange?.(next);
  }

  if (source?.loading) return <LoadingState label={`Loading: ${label}`} />;
  if (source?.problem && count === 0) {
    return <ErrorState problem={source.problem} onRetry={source.reload} />;
  }

  const selectable = Boolean(onSelectedChange);
  const selectedCount = selected?.size ?? 0;
  let missing = 0;
  if (places && selected) for (const id of selected) if (!places.has(id)) missing += 1;

  // A selection must not vanish silently when a filter hides every row.
  const selectionBar = selectable && selectedCount > 0 && (
    <div className="nx-table-selection">
      <span role="status">
        {plural(selectedCount, 'row', 'rows')} selected
        {missing > 0 && `, ${formatNumber(missing)} of them not in this list now`}
      </span>
      {selectionActions}
      <Button size="small" variant="quiet" onClick={() => onSelectedChange?.(new Set())}>
        Clear selection
      </Button>
    </div>
  );

  if (count === 0) {
    return (
      <div className="nx-table">
        {selectionBar}
        {whenEmpty ?? <EmptyState title="Nothing here yet" />}
      </div>
    );
  }

  const tracks = [
    ...(selectable ? ['2.75rem'] : []),
    ...columns.map(({ minWidth = 8, grow = 1 }) =>
      grow > 0 ? `minmax(${minWidth}rem, ${grow}fr)` : `${minWidth}rem`,
    ),
  ].join(' ');
  const width =
    columns.reduce((sum, column) => sum + (column.minWidth ?? 8), 0) + (selectable ? 2.75 : 0);
  const gridStyle = { '--nx-tracks': tracks, minInlineSize: `${width}rem` } as CSSProperties;

  const allSelected =
    places !== null && selectedCount - missing === places.size && selectedCount > 0;

  const help = [
    'Use the up and down arrow keys to move between rows.',
    onOpenRow && 'Press Enter to open a row.',
    selectable && 'Press Space to select a row.',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <div className="nx-table">
      {selectionBar}
      <span id={helpId} className="nx-sr">
        {help}
      </span>
      <div
        ref={scroller}
        className={cx('nx-table-scroll', scrolls ? 'nx-table-lines' : 'nx-table-fit')}
        style={scrolls ? { maxBlockSize: maxHeight } : undefined}
        onScroll={scrolls ? measure : undefined}
        onFocus={() => {
          hasFocus.current = true;
        }}
        onBlur={() => {
          hasFocus.current = false;
        }}
      >
        <div
          role="grid"
          aria-label={label}
          aria-describedby={helpId}
          aria-rowcount={total === null ? -1 : total + 1}
          aria-colcount={columns.length + (selectable ? 1 : 0)}
          aria-multiselectable={selectable || undefined}
          style={gridStyle}
        >
          <div role="rowgroup" className="nx-table-head" ref={head}>
            <div role="row" aria-rowindex={1} className="nx-table-row">
              {selectable && (
                <div role="columnheader" className="nx-table-pick">
                  {places ? (
                    <input
                      type="checkbox"
                      aria-label={`Select all ${formatNumber(places.size)} rows`}
                      checked={allSelected}
                      ref={(box) => {
                        if (box) box.indeterminate = !allSelected && selectedCount - missing > 0;
                      }}
                      onChange={() =>
                        onSelectedChange?.(allSelected ? new Set() : new Set(places.keys()))
                      }
                    />
                  ) : (
                    <span className="nx-sr">Selected</span>
                  )}
                </div>
              )}
              {columns.map((column) => {
                const canSort =
                  Boolean(column.sortable) || (!source && column.sortValue !== undefined);
                const direction = sort?.column === column.id ? sort.direction : undefined;
                return (
                  <div
                    key={column.id}
                    role="columnheader"
                    className={cx('nx-table-cell', column.align === 'end' && 'nx-end')}
                    aria-sort={canSort ? (direction ?? 'none') : undefined}
                  >
                    {canSort ? (
                      <button
                        type="button"
                        className="nx-table-sort"
                        onClick={() => changeSort(column)}
                      >
                        <span>{column.header}</span>
                        <Icon
                          name={
                            direction === undefined
                              ? 'sortNone'
                              : direction === 'ascending'
                                ? 'arrowUp'
                                : 'arrowDown'
                          }
                        />
                      </button>
                    ) : (
                      <span>{column.header}</span>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
          <div
            role="rowgroup"
            className="nx-table-body"
            style={scrolls ? { blockSize: count * rowHeight } : undefined}
          >
            {shown.map((index) => {
              const row = at(index);
              const id = row === undefined ? null : rowId(row);
              const isSelected = id !== null && (selected?.has(id) ?? false);
              return (
                <div
                  key={id ?? `place-${index}`}
                  role="row"
                  data-row={index}
                  aria-rowindex={index + 2}
                  aria-selected={selectable ? isSelected : undefined}
                  tabIndex={index === activeIndex ? 0 : -1}
                  className={cx(
                    'nx-table-row',
                    isSelected && 'nx-selected',
                    onOpenRow && 'nx-table-open',
                  )}
                  style={
                    scrolls
                      ? { insetBlockStart: index * rowHeight, blockSize: rowHeight }
                      : undefined
                  }
                  onKeyDown={(event) => handleKeyDown(event, index)}
                  onFocus={() => {
                    if (activeIndex !== index || active.id !== id) setActive({ index, id });
                  }}
                  onClick={(event) => {
                    if (row === undefined || !onOpenRow) return;
                    const inner = (event.target as Element).closest('a, button, input, label');
                    if (inner || String(getSelection() ?? '') !== '') return;
                    onOpenRow(row);
                  }}
                >
                  {selectable && (
                    <div role="gridcell" className="nx-table-pick">
                      {row !== undefined && (
                        <input
                          type="checkbox"
                          tabIndex={-1}
                          aria-label="Select this row"
                          checked={isSelected}
                          onChange={() => toggle(row)}
                        />
                      )}
                    </div>
                  )}
                  {columns.map((column, position) => {
                    const content =
                      row === undefined ? (
                        <span className="nx-wait">
                          {position === 0 && <span className="nx-sr">Loading</span>}
                        </span>
                      ) : (
                        column.cell(row)
                      );
                    return (
                      <div
                        key={column.id}
                        role="gridcell"
                        className={cx('nx-table-cell', column.align === 'end' && 'nx-end')}
                        title={scrolls && typeof content === 'string' ? content : undefined}
                      >
                        {content}
                      </div>
                    );
                  })}
                </div>
              );
            })}
          </div>
        </div>
      </div>
      {source?.problem && (
        <Notice
          tone="bad"
          title={source.problem.detail}
          action={
            <Button size="small" icon="refresh" onClick={source.reload}>
              Try again
            </Button>
          }
        >
          {source.problem.next_step}
        </Notice>
      )}
      <div className="nx-table-foot">
        {available > MAX_ROWS
          ? `Showing the first ${formatNumber(MAX_ROWS)} of ${plural(total ?? available, 'row', 'rows')}. Use a filter to see the others.`
          : total === null
            ? `${plural(count - 1, 'row', 'rows')} loaded. Scroll down for more.`
            : plural(total, 'row', 'rows')}
      </div>
    </div>
  );
}

export interface PagerProps {
  /** What the pages belong to: "Run log". */
  label: string;
  /** The first and last row on this page, counted from 1. */
  from: number;
  to: number;
  total: number | null;
  /** Null when there is no such page. */
  onFirst: (() => void) | null;
  onPrevious: (() => void) | null;
  onNext: (() => void) | null;
}

/** Page buttons, for lists that are read page by page and not scrolled. */
export function Pager({ label, from, to, total, onFirst, onPrevious, onNext }: PagerProps) {
  const button = (words: string, action: (() => void) | null) => (
    <Button
      size="small"
      aria-label={`${words} page: ${label}`}
      aria-disabled={action === null || undefined}
      onClick={() => action?.()}
      className={action === null ? 'nx-button-off' : undefined}
    >
      {words}
    </Button>
  );
  return (
    <nav className="nx-pager" aria-label={`Pages: ${label}`}>
      <span role="status">
        {to === 0
          ? 'No rows'
          : `Rows ${formatNumber(from)} to ${formatNumber(to)}${total === null ? '' : ` of ${formatNumber(total)}`}`}
      </span>
      {button('First', onFirst)}
      {button('Previous', onPrevious)}
      {button('Next', onNext)}
    </nav>
  );
}
