import {
  type CSSProperties,
  type PointerEvent,
  useCallback,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';

import { Button, IconButton } from '../components/Button';
import { type Column, DataTable } from '../components/DataTable';
import { SidePanel } from '../components/Dialog';
import { Icon, type IconName } from '../components/Icon';
import { announce } from '../lib/announce';
import { formatDateTime, plural } from '../lib/format';
import {
  ChartAsTable,
  ChartFigure,
  type ChartFiles,
  type ChartView,
  Legend,
  SourceList,
} from './ChartFigure';
import { DAY, type Placed } from './geometry';
import { type Frame, sideSpace, textWidth } from './option';
import { describeMark, PlotView } from './PlotView';
import { PANEL, type TimelineInput, timelineToPng, timelineToSvg } from './render';
import { toCsv } from './table';
import {
  clipPlot,
  dayName,
  fitSpan,
  groupMoments,
  type Moment,
  moved,
  type MomentKind,
  sameSpan,
  seenMoments,
  type Span,
  type TimelinePanel,
  type TimelineSpec,
  timelineTable,
  zoomed,
} from './timeline-parts';
import { useChartTheme } from './useChartTheme';

export interface TimelineProps<Data> {
  chart: TimelineSpec<Data>;
  data: Data;
  /** The part that is shown. Left out, the timeline keeps it itself and begins with everything. */
  span?: Span | undefined;
  onSpan?: ((span: Span) => void) | undefined;
  /** Shaded and named in all panels, for a comparison: A and B. */
  periods?: ReadonlyArray<Span & { name: string }> | undefined;
}

const RIGHT = 14;
/** The room that a button in the lane needs. */
const MARK = 30;
const DRAG = 6;
const NO_PERIODS: ReadonlyArray<Span & { name: string }> = [];

/** "6 Nov 2026 to 25 Dec 2026, 49 days" */
export function spanWords({ from, to }: Span): string {
  const days = Math.max(1, Math.round((to - from) / DAY));
  // A window that ends at midnight does not show that day.
  return `${dayName(from)} to ${dayName(to - 1)}, ${plural(days, 'day', 'days')}`;
}

/**
 * Several measures of one thing below each other on one time axis, with a mark for each change.
 * All panels share their edges and their window, so they stay aligned however far one zooms in.
 */
export function Timeline<Data>(props: TimelineProps<Data>) {
  const { chart, data, periods = NO_PERIODS } = props;
  const whole = useMemo(() => chart.range(data), [chart, data]);
  const panels = useMemo(() => chart.panels(data), [chart, data]);
  const moments = useMemo(() => chart.moments(data), [chart, data]);
  const headline = useMemo(() => chart.headline(data), [chart, data]);
  const [own, setOwn] = useState<Span | null>(null);
  const { from, to } = fitSpan(props.span ?? own ?? whole, whole);
  const span = useMemo(() => ({ from, to }), [from, to]);
  const source = useMemo(() => {
    const given = chart.source(data, { from, to });
    // The last day may not be over yet.
    const end = given.timeRange ? Math.min(to, Date.parse(given.timeRange.to)) : to;
    const timeRange = { from: new Date(from).toISOString(), to: new Date(end).toISOString() };
    return { ...given, timeRange };
  }, [chart, data, from, to]);
  const [view, setView] = useState<ChartView>('chart');
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set());
  const [opened, setOpened] = useState<{ panel: TimelinePanel; placed: Placed } | null>(null);
  const [happened, setHappened] = useState<readonly Moment[] | null>(null);
  const { theme } = useChartTheme();
  const shown = useMemo(() => moments.filter((one) => !hidden.has(one.kind)), [moments, hidden]);
  const kinds = chart.kinds.filter((kind) => moments.some((one) => one.kind === kind.id));

  const setSpan = useCallback(
    (wanted: Span) => {
      const next = fitSpan(wanted, whole);
      setOwn(next);
      props.onSpan?.(next);
      announce(`Shows ${spanWords(next)}.`);
    },
    [whole, props.onSpan],
  );

  function files(created: Date): ChartFiles {
    const input: TimelineInput = {
      question: chart.question,
      headline,
      source,
      created,
      theme,
      panels,
      moments: shown,
      span,
      periods,
    };
    return {
      png: () => timelineToPng(input),
      svg: () => new Blob([timelineToSvg(input)], { type: 'image/svg+xml' }),
      csv: () => toCsv({ ...input, table: timelineTable(panels, shown, chart.kinds, span) }),
    };
  }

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
      <div className="nx-timeline-tools">
        <KindToggles kinds={kinds} moments={moments} hidden={hidden} onHidden={setHidden} />
        <WindowTools span={span} whole={whole} onSpan={setSpan} />
      </div>
      {view === 'chart' ? (
        <Panels
          chart={chart}
          panels={panels}
          moments={shown}
          span={span}
          periods={periods}
          onSpan={setSpan}
          onOpen={setOpened}
          onHappened={setHappened}
        />
      ) : (
        <Tables
          panels={panels}
          moments={shown}
          kinds={chart.kinds}
          span={span}
          onOpen={setHappened}
        />
      )}
      <SidePanel
        open={opened !== null}
        title="The rows behind this mark"
        size="large"
        onClose={() => setOpened(null)}
      >
        {opened && (
          <div className="nx-stack">
            <p>
              {opened.panel.title}. {describeMark(opened.panel.plot, opened.placed)}
            </p>
            {chart.behind(opened.panel, opened.placed.drawn, data)}
            <SourceList source={source} />
          </div>
        )}
      </SidePanel>
      <SidePanel
        open={happened !== null}
        title={happened && happened.length > 1 ? `${happened.length} changes` : 'What changed'}
        onClose={() => setHappened(null)}
      >
        {happened && (
          <div className="nx-stack">
            {happened.map((moment) => (
              <section key={moment.id} className="nx-timeline-change">
                <h3>
                  <KindIcon kinds={chart.kinds} kind={moment.kind} />
                  <span>{moment.title}</span>
                </h3>
                <p>{formatDateTime(moment.at)}</p>
                {chart.happened(moment, data, () => setHappened(null))}
              </section>
            ))}
            <div>
              <Button
                size="small"
                icon="search"
                onClick={() => {
                  const [first, last] = [happened[0], happened.at(-1)];
                  if (first && last) {
                    setSpan({ from: first.at - 7 * DAY, to: last.at + 7 * DAY });
                  }
                  setHappened(null);
                }}
              >
                Zoom to these days
              </Button>
            </div>
          </div>
        )}
      </SidePanel>
    </ChartFigure>
  );
}

function KindIcon({ kinds, kind }: { kinds: readonly MomentKind[]; kind: string }) {
  return <Icon name={kinds.find((one) => one.id === kind)?.icon ?? 'edit'} />;
}

/** The legend of the marks, and the way to see only some of them. */
function KindToggles(props: {
  kinds: readonly MomentKind[];
  moments: readonly Moment[];
  hidden: ReadonlySet<string>;
  onHidden: (hidden: ReadonlySet<string>) => void;
}) {
  const { kinds, moments, hidden, onHidden } = props;
  if (kinds.length === 0) return <p className="nx-hint">Nothing changed in this time.</p>;
  return (
    <fieldset className="nx-timeline-kinds">
      <legend className="nx-sr">Changes that are marked</legend>
      {kinds.map((kind) => (
        <label key={kind.id}>
          <input
            type="checkbox"
            checked={!hidden.has(kind.id)}
            onChange={() => {
              const next = new Set(hidden);
              if (!next.delete(kind.id)) next.add(kind.id);
              onHidden(next);
            }}
          />
          <Icon name={kind.icon} />
          <span>
            {kind.label} ({moments.filter((one) => one.kind === kind.id).length})
          </span>
        </label>
      ))}
    </fieldset>
  );
}

function WindowTools(props: { span: Span; whole: Span; onSpan: (span: Span) => void }) {
  const { span, whole, onSpan } = props;
  const closest = sameSpan(span, zoomed(span, 0.5, whole));
  const button = (label: string, icon: IconName, to: Span) => (
    <IconButton
      icon={icon}
      label={label}
      title={label}
      aria-disabled={sameSpan(span, to) || undefined}
      onClick={() => {
        if (!sameSpan(span, to)) onSpan(to);
      }}
    />
  );
  return (
    <fieldset className="nx-timeline-window">
      <legend className="nx-sr">Stretch of time</legend>
      <span>{spanWords(span)}</span>
      {button('Earlier', 'chevronLeft', moved(span, -1, whole))}
      {button('Later', 'chevronRight', moved(span, 1, whole))}
      {button('Zoom out', 'minus', zoomed(span, 2, whole))}
      {button('Zoom in', 'add', closest ? span : zoomed(span, 0.5, whole))}
      <Button size="small" onClick={() => onSpan(whole)}>
        Show all
      </Button>
    </fieldset>
  );
}

function Panels<Data>(props: {
  chart: TimelineSpec<Data>;
  panels: readonly TimelinePanel[];
  moments: readonly Moment[];
  span: Span;
  periods: ReadonlyArray<Span & { name: string }>;
  onSpan: (span: Span) => void;
  onOpen: (opened: { panel: TimelinePanel; placed: Placed }) => void;
  onHappened: (moments: readonly Moment[]) => void;
}) {
  const { chart, panels, moments, span, periods, onSpan, onOpen, onHappened } = props;
  const box = useRef<HTMLDivElement>(null);
  const cross = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [drag, setDrag] = useState<{ from: number; to: number } | null>(null);
  const press = useRef<{ x: number; moved: boolean } | null>(null);

  useLayoutEffect(() => {
    const element = box.current;
    if (!element) return undefined;
    setWidth(element.clientWidth);
    const observer = new ResizeObserver(() => setWidth(element.clientWidth));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const drawn = panels.filter((panel) => !panel.nothing);
  const lastDrawn = drawn.at(-1);
  // One edge for all, from the widest number of any panel.
  const left = useMemo(
    () =>
      Math.max(
        40,
        ...panels.filter((panel) => !panel.nothing).map((panel) => sideSpace(panel.plot)),
      ),
    [panels],
  );
  const inner = Math.max(1, width - left - RIGHT);
  const toX = (at: number) => left + ((at - span.from) / (span.to - span.from)) * inner;
  const toTime = (x: number) =>
    span.from + (Math.min(Math.max(x - left, 0), inner) / inner) * (span.to - span.from);
  const frames = useMemo(() => {
    const edges = { from: span.from, to: span.to, left, right: RIGHT };
    return {
      middle: { ...edges, times: false } satisfies Frame,
      last: { ...edges, times: true } satisfies Frame,
    };
  }, [span, left]);

  const groups = width > 0 ? groupMoments(moments, span, toX, MARK) : [];
  const seen = seenMoments(moments, span);

  /** The same moment in all panels, moved without drawing anything anew. */
  const point = useCallback((x: number | null) => {
    if (!cross.current) return;
    cross.current.hidden = x === null;
    if (x !== null) cross.current.style.insetInlineStart = `${x}px`;
  }, []);

  const place = (event: PointerEvent) =>
    event.clientX - (box.current?.getBoundingClientRect().left ?? 0);

  function finish(event: PointerEvent) {
    const start = press.current;
    if (!start?.moved) {
      press.current = null;
      return;
    }
    const [a, b] = [start.x, place(event)].sort((p, q) => p - q) as [number, number];
    setDrag(null);
    if (b - a > 2 * DRAG) onSpan({ from: toTime(a), to: toTime(b) });
  }

  return (
    // Dragging is a shortcut for the buttons above, which the keyboard reaches.
    <div
      ref={box}
      className="nx-timeline"
      onPointerDownCapture={(event) => {
        const inPlot = (event.target as Element).closest('.nx-chart-plot');
        if (event.button === 0 && event.pointerType !== 'touch' && inPlot) {
          press.current = { x: place(event), moved: false };
        }
      }}
      onPointerMoveCapture={(event) => {
        const start = press.current;
        if (!start || event.buttons === 0) return;
        const x = place(event);
        if (!start.moved && Math.abs(x - start.x) < DRAG) return;
        start.moved = true;
        event.stopPropagation();
        event.preventDefault();
        setDrag({ from: Math.min(start.x, x), to: Math.max(start.x, x) });
      }}
      onPointerUpCapture={finish}
      onPointerLeave={finish}
      onClickCapture={(event) => {
        // The end of a drag is also a click, and it must not open a mark.
        if (press.current?.moved) {
          event.stopPropagation();
          event.preventDefault();
        }
        press.current = null;
      }}
    >
      <Lane
        groups={groups}
        kinds={chart.kinds}
        width={width}
        onOpen={onHappened}
        periods={periods}
        span={span}
        toX={toX}
      />
      <div className="nx-timeline-lines" aria-hidden="true">
        {periods.map((period) => {
          const [a, b] = [Math.max(period.from, span.from), Math.min(period.to, span.to)];
          if (b <= a) return null;
          return (
            <div
              key={period.name}
              className="nx-timeline-period"
              style={{ insetInlineStart: toX(a), inlineSize: toX(b) - toX(a) }}
            />
          );
        })}
        {seen.map((moment) => (
          <div
            key={moment.id}
            className="nx-timeline-line"
            style={{ insetInlineStart: toX(moment.at) }}
          />
        ))}
        <div ref={cross} className="nx-timeline-cross" hidden />
        {drag && (
          <div
            className="nx-timeline-drag"
            style={{ insetInlineStart: drag.from, inlineSize: drag.to - drag.from }}
          />
        )}
      </div>
      {panels.map((panel) => (
        <section key={panel.id} className="nx-timeline-panel" data-panel={panel.id}>
          <div className="nx-timeline-title">
            <h4>{panel.title}</h4>
            <p>{panel.about}</p>
            <Legend plot={panel.plot} />
            {panel.begins && panel.begins.at > span.from && (
              <p>
                From {dayName(panel.begins.at)}. {panel.begins.why}
              </p>
            )}
          </div>
          {panel.nothing ? (
            <div className="nx-timeline-nothing" style={{ marginInlineStart: left }}>
              {panel.nothing}
            </div>
          ) : (
            <div className="nx-timeline-plot">
              {panel.begins && panel.begins.at > span.from && (
                <div
                  className="nx-timeline-before"
                  aria-hidden="true"
                  style={{
                    insetInlineStart: left,
                    inlineSize: toX(Math.min(panel.begins.at, span.to)) - left,
                  }}
                />
              )}
              <PlotView
                plot={panel.plot}
                label={`${panel.title}. ${panel.about}`}
                frame={panel === lastDrawn ? frames.last : frames.middle}
                height={PANEL + (panel === lastDrawn ? 32 : 16) + (panel.plot.showCounts ? 17 : 0)}
                onOpen={(placed) => onOpen({ panel, placed })}
                onPoint={point}
              />
            </div>
          )}
        </section>
      ))}
    </div>
  );
}

/** One button for each change, or for some that are too close to each other. */
function Lane(props: {
  groups: ReturnType<typeof groupMoments>;
  kinds: readonly MomentKind[];
  width: number;
  periods: ReadonlyArray<Span & { name: string }>;
  span: Span;
  toX: (at: number) => number;
  onOpen: (moments: readonly Moment[]) => void;
}) {
  const { groups, kinds, width, periods, span, toX, onOpen } = props;
  const at = (x: number): CSSProperties => ({ insetInlineStart: x });
  return (
    <div className="nx-timeline-lane">
      {periods.map((period) => {
        const [a, b] = [Math.max(period.from, span.from), Math.min(period.to, span.to)];
        return b <= a ? null : (
          <span key={period.name} className="nx-timeline-name" style={at((toX(a) + toX(b)) / 2)}>
            {period.name}
          </span>
        );
      })}
      <ul aria-label="Changes in this time">
        {groups.map(({ x, moments }, index) => {
          const [first, last] = [moments[0] as Moment, moments.at(-1) as Moment];
          const many = moments.length > 1;
          const room = (groups[index + 1]?.x ?? width) - x - MARK;
          const short = !many && first.short && textWidth(first.short) + 6 < room;
          const when =
            dayName(first.at) === dayName(last.at)
              ? dayName(first.at)
              : `${dayName(first.at)} to ${dayName(last.at)}`;
          const words = moments.map((one) => one.title).join('. ');
          return (
            <li key={first.id} style={at(x)}>
              <button
                type="button"
                aria-label={
                  many ? `${moments.length} changes, ${when}: ${words}` : `${when}: ${words}`
                }
                title={`${when}: ${words}`}
                onClick={() => onOpen(moments)}
              >
                {many ? (
                  <strong>{moments.length}</strong>
                ) : (
                  <KindIcon kinds={kinds} kind={first.kind} />
                )}
              </button>
              {short && <span aria-hidden="true">{first.short}</span>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function Tables(props: {
  panels: readonly TimelinePanel[];
  moments: readonly Moment[];
  kinds: readonly MomentKind[];
  span: Span;
  onOpen: (moments: readonly Moment[]) => void;
}) {
  const { panels, moments, kinds, span, onOpen } = props;
  const seen = useMemo(() => seenMoments(moments, span), [moments, span]);
  const clipped = useMemo(
    () => panels.map((panel) => ({ panel, plot: clipPlot(panel.plot, span) })),
    [panels, span],
  );
  const columns: Array<Column<Moment>> = [
    { id: 'at', header: 'When', cell: (one) => formatDateTime(one.at), sortValue: (one) => one.at },
    {
      id: 'kind',
      header: 'Kind',
      cell: (one) => kinds.find((kind) => kind.id === one.kind)?.label ?? one.kind,
    },
    {
      id: 'title',
      header: 'What changed',
      grow: 3,
      minWidth: 14,
      cell: (one) => (
        <Button size="small" variant="quiet" onClick={() => onOpen([one])}>
          {one.title}
        </Button>
      ),
    },
  ];
  return (
    <div className="nx-stack">
      <section>
        <h4>Changes</h4>
        <DataTable
          label="Changes in this time"
          columns={columns}
          rows={seen}
          rowId={(one) => one.id}
          maxHeight="16rem"
        />
      </section>
      {clipped.map(({ panel, plot }) => (
        <section key={panel.id}>
          <h4>{panel.title}</h4>
          <p className="nx-hint">{panel.about}</p>
          {panel.nothing ?? <ChartAsTable plot={plot} label={`${panel.title} as a table`} />}
        </section>
      ))}
    </div>
  );
}
