import { useCallback, useMemo, useState } from 'react';

import { SidePanel } from '../components/Dialog';
import {
  ChartAsTable,
  ChartFigure,
  type ChartFiles,
  type ChartView,
  Legend,
  SourceList,
} from './ChartFigure';
import type { Placed } from './geometry';
import { resolveHeadline, sentence } from './headline';
import { describeMark, PlotView } from './PlotView';
import { type PictureInput, toPng, toSvg } from './render';
import { toCsv, toTable } from './table';
import type { ChartSpec } from './types';
import { useChartTheme } from './useChartTheme';

export interface ChartProps<Data> {
  chart: ChartSpec<Data>;
  data: Data;
}

/**
 * A chart with its finding in words, the rows behind each mark, a table and the
 * exports. Give it a `ChartSpec` from `defineChart`.
 */
export function Chart<Data>({ chart, data }: ChartProps<Data>) {
  const plot = useMemo(() => chart.plot(data), [chart, data]);
  const source = useMemo(() => chart.source(data), [chart, data]);
  const headline = useMemo(
    () => resolveHeadline(chart, data, plot, source),
    [chart, data, plot, source],
  );
  const [view, setView] = useState<ChartView>('chart');
  const [opened, setOpened] = useState<Placed | null>(null);
  const [notes, setNotes] = useState<string[]>([]);
  const { theme } = useChartTheme();

  const keepNotes = useCallback((next: string[]) => {
    setNotes((old) => (old.join() === next.join() ? old : next));
  }, []);

  function files(created: Date): ChartFiles {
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

  const label = `${chart.question} ${sentence(headline.finding)}`;

  return (
    <ChartFigure
      chartId={chart.id}
      question={chart.question}
      headline={headline}
      source={source}
      files={files}
      view={view}
      onView={setView}
    >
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
    </ChartFigure>
  );
}
