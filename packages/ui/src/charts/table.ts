import { formatDate, formatDateTime, formatNumber, NO_VALUE } from '../lib/format';
import { count, NOBODY_ACTS, sentence } from './headline';
import type { Axis, ChartSource, Headline, Mark, Plot, Series } from './types';

export interface TableColumn {
  id: string;
  header: string;
  kind: 'text' | 'number' | 'time';
  format: (value: number) => string;
}

export type TableValue = string | number | null;

/** The chart as a table. The CSV file has the same rows with the full numbers. */
export interface ChartTable {
  columns: TableColumn[];
  rows: TableValue[][];
}

export function axisFormat(axis: Axis): (value: number) => string {
  if (axis.format) return axis.format;
  if (axis.days) return (value) => formatDate(new Date(value).toISOString().slice(0, 10));
  if (axis.kind === 'time') return (value) => formatDateTime(value);
  return (value) => formatNumber(value, { maximumSignificantDigits: 6 });
}

/** How a value is written, also when it cannot be drawn. */
export function writeValue(
  value: TableValue,
  column: Pick<TableColumn, 'format' | 'kind'>,
): string {
  if (value === null || value === undefined) return NO_VALUE;
  if (typeof value === 'string') return value;
  if (Number.isNaN(value)) return 'not a number';
  if (!Number.isFinite(value)) return value > 0 ? 'infinite' : 'minus infinite';
  return column.format(value);
}

function has(plot: Plot, test: (mark: Mark) => boolean): boolean {
  return plot.series.some((series) => series.marks.some(test));
}

function kindOf(axis: Axis): TableColumn['kind'] {
  return axis.kind === 'category' ? 'text' : axis.kind;
}

export function toTable(plot: Plot): ChartTable {
  return plot.kind === 'scatter' ? scatterTable(plot) : sharedTable(plot);
}

const plain = (value: number) => formatNumber(value);

function extraColumns(
  plot: Plot,
  prefix: string,
  id: string,
): Array<[TableColumn, (m: Mark) => TableValue]> {
  const format = axisFormat(plot.y);
  const found: Array<[TableColumn, (m: Mark) => TableValue]> = [];
  if (has(plot, (m) => m.low !== undefined && m.low !== null)) {
    found.push([
      { id: `${id}low`, header: `${prefix}lowest likely`, kind: 'number', format },
      (m) => m.low ?? null,
    ]);
    found.push([
      { id: `${id}high`, header: `${prefix}highest likely`, kind: 'number', format },
      (m) => m.high ?? null,
    ]);
  }
  if (has(plot, (m) => m.count !== undefined)) {
    found.push([
      {
        id: `${id}count`,
        header: `${prefix}${plot.counted ? `${plot.counted[1]} behind it` : 'number behind it'}`,
        kind: 'number',
        format: plain,
      },
      (m) => m.count ?? null,
    ]);
  }
  if (has(plot, (m) => m.note !== undefined)) {
    found.push([
      { id: `${id}note`, header: `${prefix}note`, kind: 'text', format: plain },
      (m) => m.note ?? '',
    ]);
  }
  return found;
}

/** One row for each place on the first axis, one column for each series. */
function sharedTable(plot: Plot): ChartTable {
  const single = plot.series.length === 1;
  const format = axisFormat(plot.y);
  const columns: TableColumn[] = [
    { id: 'x', header: plot.x.label, kind: kindOf(plot.x), format: axisFormat(plot.x) },
  ];
  const readers: Array<{ series: Series; read: (mark: Mark) => TableValue }> = [];
  for (const series of plot.series) {
    const prefix = single ? '' : `${series.name}: `;
    columns.push({
      id: series.id,
      header: single ? plot.y.label : `${series.name} (${plot.y.label})`,
      kind: kindOf(plot.y),
      format,
    });
    readers.push({ series, read: (mark) => mark.y });
    const own: Plot = { ...plot, series: [series] };
    for (const [column, read] of extraColumns(own, prefix, `${series.id}-`)) {
      columns.push({ ...column, header: single ? capital(column.header) : column.header });
      readers.push({ series, read });
    }
  }

  const places = new Map<number | string, number>();
  const rows: TableValue[][] = [];
  const rowOf = (x: number | string) => {
    let place = places.get(x);
    if (place === undefined) {
      place = rows.length;
      places.set(x, place);
      rows.push([x, ...new Array<TableValue>(columns.length - 1).fill(null)]);
    }
    return rows[place] as TableValue[];
  };
  // First every place in order, and then the values.
  for (const series of plot.series) for (const mark of series.marks) rowOf(mark.x);
  readers.forEach(({ series, read }, position) => {
    for (const mark of series.marks) rowOf(mark.x)[position + 1] = read(mark);
  });
  if (plot.x.kind !== 'category') rows.sort((a, b) => (a[0] as number) - (b[0] as number));
  return { columns, rows };
}

function scatterTable(plot: Plot): ChartTable {
  const extra = extraColumns(plot, '', '');
  const grouped = plot.series.length > 1;
  const columns: TableColumn[] = [
    { id: 'name', header: 'Name', kind: 'text', format: plain },
    ...(grouped ? [{ id: 'group', header: 'Group', kind: 'text', format: plain } as const] : []),
    { id: 'x', header: plot.x.label, kind: kindOf(plot.x), format: axisFormat(plot.x) },
    { id: 'y', header: plot.y.label, kind: kindOf(plot.y), format: axisFormat(plot.y) },
    ...extra.map(([column]) => ({ ...column, header: capital(column.header) })),
  ];
  const rows = plot.series.flatMap((series) =>
    series.marks.map((mark, index) => [
      mark.name ?? `${series.name} ${index + 1}`,
      ...(grouped ? [series.name] : []),
      mark.x,
      mark.y,
      ...extra.map(([, read]) => read(mark)),
    ]),
  );
  return { columns, rows };
}

function capital(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** The lines below every chart and in every export. */
export function describeSource(source: ChartSource, timeZone?: string): string[] {
  const zone = timeZone ?? Intl.DateTimeFormat().resolvedOptions().timeZone;
  const time = (iso: string) => formatDateTime(iso, { timeZone: zone });
  return [
    `Source: ${source.name}`,
    `Dataset version: ${source.datasetVersion ?? 'does not apply'}`,
    source.timeRange
      ? `Time range: ${time(source.timeRange.from)} to ${time(source.timeRange.to)} (${zone})`
      : 'Time range: does not apply',
    `Sample size: ${count(source)}`,
    ...[source.sampleNote ?? []].flat(),
    ...(source.madeUp ? ['Sample data. These numbers are made up.'] : []),
  ];
}

function csvCell(value: TableValue, column: TableColumn): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return writeValue(value, column);
    return column.kind === 'time' ? new Date(value).toISOString() : String(value);
  }
  return quote(value);
}

function quote(text: string): string {
  // A spreadsheet runs a cell that starts like this as a formula.
  const safe = /^[=+\-@\t\r]/.test(text) ? `'${text}` : text;
  return /[",\r\n]/.test(safe) ? `"${safe.replaceAll('"', '""')}"` : safe;
}

/**
 * The CSV file. The lines at the top start with "#" and say what the numbers
 * are, for someone who opens the file without the app.
 */
export function toCsv(input: {
  question: string;
  headline: Headline;
  source: ChartSource;
  table: ChartTable;
  created: Date;
}): Blob {
  const { question, headline, source, table, created } = input;
  const about = [
    question,
    `Finding: ${sentence(headline.finding)} ${sentence(headline.action ?? NOBODY_ACTS)}`,
    ...describeSource(source),
    `Created: ${created.toISOString()} with Nx FineTuningApp`,
    'An empty cell means that there is no data. Times are UTC.',
  ];
  const end = '\r\n';
  // The mark at the start tells spreadsheets that this is UTF-8.
  const parts: string[] = ['\ufeff'];
  for (const line of about) parts.push(`${quote(`# ${line.replace(/\s+/g, ' ')}`)}${end}`);
  parts.push(table.columns.map((column) => quote(column.header)).join(','), end);
  let chunk: string[] = [];
  for (const row of table.rows) {
    chunk.push(table.columns.map((column, index) => csvCell(row[index] ?? null, column)).join(','));
    if (chunk.length === 10_000) {
      parts.push(chunk.join(end), end);
      chunk = [];
    }
  }
  if (chunk.length > 0) parts.push(chunk.join(end), end);
  return new Blob(parts, { type: 'text/csv;charset=utf-8' });
}
