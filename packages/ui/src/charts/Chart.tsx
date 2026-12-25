import { useCallback, useId, useMemo, useState } from 'react';

import { Button } from '../components/Button';
import { type Column, DataTable } from '../components/DataTable';
import { SidePanel } from '../components/Dialog';
import { Icon, type IconName } from '../components/Icon';
import { KeyValueList } from '../components/layout';
import { MenuButton } from '../components/MenuButton';
import { ErrorState } from '../components/states';
import type { Tone } from '../components/StatusLabel';
import { announce } from '../lib/announce';
import { type Problem, toProblem } from '../lib/problem';
import type { Placed } from './geometry';
import { NOBODY_ACTS, resolveHeadline, sentence } from './headline';
import { seriesColour, seriesDash } from './option';
import { getPalette, SHAPE_PATHS, SHAPES } from './palette';
import { describeMark, PlotView } from './PlotView';
import { type PictureInput, toPng, toSvg } from './render';
import { downloadFile, useChartServices } from './services';
import { describeSource, type TableValue, toCsv, toTable, writeValue } from './table';
import type { ChartSource, ChartSpec, Plot } from './types';
import { useChartTheme } from './useChartTheme';

const TONE_ICON: Record<Tone, IconName> = {
  good: 'stateGood',
  warn: 'stateWarn',
  bad: 'stateBad',
  info: 'stateInfo',
  quiet: 'stateInfo',
};

export interface ChartProps<Data> {
  chart: ChartSpec<Data>;
  data: Data;
}

/**
 * A chart with its finding in words, the rows behind each mark, a table and the
 * exports. Give it a `ChartSpec` from `defineChart`.
 */
export function Chart<Data>({ chart, data }: ChartProps<Data>) {
  const id = useId();
  const plot = useMemo(() => chart.plot(data), [chart, data]);
  const source = useMemo(() => chart.source(data), [chart, data]);
  const headline = useMemo(
    () => resolveHeadline(chart, data, plot, source),
    [chart, data, plot, source],
  );
  const [view, setView] = useState<'chart' | 'table'>('chart');
  const [opened, setOpened] = useState<Placed | null>(null);
  const [notes, setNotes] = useState<string[]>([]);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  const services = useChartServices();
  const { theme } = useChartTheme();

  const keepNotes = useCallback((next: string[]) => {
    setNotes((old) => (old.join() === next.join() ? old : next));
  }, []);

  async function run(work: () => Promise<string>) {
    setProblem(null);
    setBusy(true);
    try {
      announce(await work());
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  function files(created: Date) {
    const input: PictureInput = {
      question: chart.question,
      headline,
      source,
      plot,
      created,
      theme,
    };
    return {
      png: () => toPng(input),
      svg: () => new Blob([toSvg(input)], { type: 'image/svg+xml' }),
      csv: () =>
        toCsv({ question: chart.question, headline, source, table: toTable(plot), created }),
    };
  }

  async function save(kind: 'png' | 'svg' | 'csv') {
    const created = new Date();
    const content = await files(created)[kind]();
    const name = `${chart.id}-${created.toISOString().slice(0, 10)}.${kind}`;
    const saved = await (services.saveFile ?? downloadFile)(name, content);
    return saved ? `Saved ${name}.` : 'Nothing was saved.';
  }

  async function attach() {
    const made = files(new Date());
    await services.attach?.({
      chartId: chart.id,
      title: chart.question,
      finding: headline.finding,
      png: await made.png(),
      svg: made.svg(),
      csv: made.csv(),
    });
    return 'Attached to the evidence pack.';
  }

  const label = `${chart.question} ${sentence(headline.finding)}`;

  return (
    <figure className="nx-chart" aria-labelledby={`${id}-finding`} data-chart={chart.id}>
      <div className="nx-chart-head">
        <figcaption className="nx-chart-words">
          <p className="nx-chart-question">{chart.question}</p>
          <h3 id={`${id}-finding`} className={`nx-tone-${headline.tone}`}>
            <Icon name={TONE_ICON[headline.tone]} />
            <span>{headline.finding}</span>
          </h3>
          <p>{headline.action ? `To do: ${sentence(headline.action)}` : NOBODY_ACTS}</p>
        </figcaption>
        <div className="nx-chart-tools">
          <Button
            size="small"
            icon={view === 'chart' ? 'table' : 'chart'}
            onClick={() => setView(view === 'chart' ? 'table' : 'chart')}
          >
            {view === 'chart' ? 'Show as table' : 'Show as chart'}
          </Button>
          <MenuButton
            label={busy ? 'Saving' : 'Export'}
            icon="download"
            size="small"
            items={[
              { label: 'Picture (PNG)', onSelect: () => void run(() => save('png')) },
              { label: 'Picture that scales (SVG)', onSelect: () => void run(() => save('svg')) },
              { label: 'Numbers (CSV)', onSelect: () => void run(() => save('csv')) },
              {
                label: 'Attach to evidence pack',
                icon: 'attach',
                onSelect: () => void run(attach),
                blockedReason: services.attach
                  ? null
                  : 'Open this chart from a model version to attach it.',
              },
            ]}
          />
        </div>
      </div>
      {problem && <ErrorState problem={problem} compact />}
      {view === 'chart' ? (
        <>
          <Legend plot={plot} />
          <PlotView plot={plot} label={label} onOpen={setOpened} onNotes={keepNotes} />
          {notes.map((note) => (
            <p key={note} className="nx-chart-note">
              {note}
            </p>
          ))}
        </>
      ) : (
        <ChartAsTable plot={plot} label={`${chart.question} As a table`} />
      )}
      <SourceLine source={source} />
      <SidePanel
        open={opened !== null}
        title="The rows behind this mark"
        size="large"
        onClose={() => setOpened(null)}
      >
        {opened && (
          // biome-ignore lint/a11y/useKeyWithClickEvents: the links inside do the work, and Enter on a link is a click
          <div
            className="nx-stack"
            // The router has prevented the default of a link that leads to another place in the app.
            // This may be the same page with another filter, and the panel must not cover it.
            onClick={(event) => {
              if (event.defaultPrevented && (event.target as Element).closest('a')) setOpened(null);
            }}
          >
            <p>{describeMark(plot, opened)}</p>
            <SourceList source={source} />
            {chart.behind(
              {
                series: opened.drawn.series,
                mark: opened.drawn.mark,
                index: opened.drawn.index,
              },
              data,
            )}
          </div>
        )}
      </SidePanel>
    </figure>
  );
}

function ChartAsTable(props: { plot: Plot; label: string }) {
  const { columns, rows, places } = useMemo(() => {
    const table = toTable(props.plot);
    // The table has no IDs of its own. The place of a row in it is stable.
    const numbers = new Map(table.rows.map((row, index) => [row, String(index)]));
    return {
      places: numbers,
      rows: table.rows,
      columns: table.columns.map(
        (column, index): Column<TableValue[]> => ({
          id: column.id,
          header: column.header,
          align: column.kind === 'number' ? 'end' : 'start',
          minWidth: column.kind === 'number' ? 7 : 10,
          cell: (row) => writeValue(row[index] ?? null, column),
          sortValue: (row) => {
            const value = row[index] ?? null;
            return typeof value === 'number' && Number.isNaN(value) ? null : value;
          },
        }),
      ),
    };
  }, [props.plot]);
  return (
    <DataTable
      label={props.label}
      columns={columns}
      rows={rows}
      rowId={(row) => places.get(row) ?? ''}
      maxHeight="22rem"
    />
  );
}

function Legend({ plot }: { plot: Plot }) {
  const { theme, moreContrast } = useChartTheme();
  if (plot.series.length < 2) return null;
  const palette = getPalette(theme, moreContrast);
  return (
    <ul className="nx-chart-legend" aria-label="Legend">
      {plot.series.map((series, index) => {
        const colour = seriesColour(series, index, palette);
        const dash = seriesDash(series, index);
        return (
          <li key={series.id}>
            <svg viewBox="0 0 28 12" aria-hidden="true">
              {plot.kind === 'line' ? (
                <line
                  x1="1"
                  y1="6"
                  x2="27"
                  y2="6"
                  stroke={colour}
                  strokeWidth="2.5"
                  strokeDasharray={dash === 'solid' ? undefined : dash.join(' ')}
                />
              ) : plot.kind === 'bar' ? (
                <rect x="8" y="0" width="12" height="12" rx="2" fill={colour} />
              ) : (
                <path
                  d={SHAPE_PATHS[SHAPES[(series.colour ?? index) % SHAPES.length] ?? 'circle']}
                  transform="translate(14 6) scale(5)"
                  fill={colour}
                  fillRule="evenodd"
                />
              )}
            </svg>
            <span>{series.name}</span>
          </li>
        );
      })}
    </ul>
  );
}

function SourceLine({ source }: { source: ChartSource }) {
  return (
    <ul className="nx-chart-source" aria-label="Where the numbers come from">
      {describeSource(source).map((line) => (
        <li key={line}>{line}</li>
      ))}
    </ul>
  );
}

function SourceList({ source }: { source: ChartSource }) {
  const lines = describeSource(source).map((line) => {
    const colon = line.indexOf(': ');
    return colon > 0
      ? { label: line.slice(0, colon), value: line.slice(colon + 2) }
      : { label: 'Note', value: line };
  });
  return <KeyValueList items={lines} />;
}
