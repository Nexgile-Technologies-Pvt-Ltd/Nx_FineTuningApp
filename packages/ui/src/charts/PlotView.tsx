import type { EChartsType } from 'echarts/core';
import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type PointerEvent,
} from 'react';

import { type Layout, markAt, type Placed, placeMarks } from './geometry';
import { drawPlot, type Frame, markColour, markShape, pixels } from './option';
import { getPalette, type Palette, SHAPE_PATHS } from './palette';
import { chartHeight, startCanvas } from './render';
import { formatNumber, plural } from '../lib/format';
import { axisFormat, writeValue } from './table';
import type { Plot } from './types';
import { useChartTheme } from './useChartTheme';

export interface PlotViewProps {
  plot: Plot;
  /** What the chart is about, for people who cannot see it. */
  label: string;
  onOpen: (placed: Placed) => void;
  onNotes?: ((notes: string[]) => void) | undefined;
  /** For a panel of a timeline: its edges and its stretch of time. Keep the object. */
  frame?: Frame | undefined;
  /** Left out, the height fits the content. */
  height?: number | undefined;
  /** The place of the mark that somebody looks at, in pixels, or null. */
  onPoint?: ((x: number | null) => void) | undefined;
}

/** "Step 700, validation: 0.88, 0.85 to 0.91, best checkpoint" */
export function describeMark(plot: Plot, placed: Placed): string {
  const { mark, series } = placed.drawn;
  const x = writeValue(mark.x, { kind: 'number', format: axisFormat(plot.x) });
  const formatY = axisFormat(plot.y);
  const y = writeValue(mark.y, { kind: 'number', format: formatY });
  const range =
    typeof mark.low === 'number' && typeof mark.high === 'number'
      ? `${formatY(mark.low)} to ${formatY(mark.high)}`
      : null;
  const place = plot.x.kind === 'category' && plot.kind !== 'scatter' ? x : `${plot.x.label}: ${x}`;
  return [
    plot.kind === 'scatter' ? (mark.name ?? series.name) : null,
    place,
    `${plot.series.length > 1 && plot.kind !== 'scatter' ? series.name : plot.y.label}: ${y}`,
    range,
    mark.note ?? null,
    mark.count === undefined ? null : `from ${countWords(plot, mark.count)}`,
  ]
    .filter(Boolean)
    .join(', ');
}

function countWords(plot: Plot, count: number): string {
  return plot.counted ? plural(count, ...plot.counted) : formatNumber(count);
}

function Swatch(props: { placed: Placed; palette: Palette }) {
  const { mark, series, seriesIndex } = props.placed.drawn;
  const colour = markColour(mark, series, seriesIndex, props.palette);
  return (
    <svg className="nx-chart-swatch" viewBox="-1.4 -1.4 2.8 2.8" aria-hidden="true">
      <path
        d={SHAPE_PATHS[markShape(mark, series, seriesIndex)]}
        fill={colour}
        fillRule="evenodd"
      />
    </svg>
  );
}

function Tooltip(props: { plot: Plot; active: Placed; same: readonly Placed[]; palette: Palette }) {
  const { plot, active, same, palette } = props;
  const { mark } = active.drawn;
  const formatY = axisFormat(plot.y);
  const x = writeValue(mark.x, { kind: 'number', format: axisFormat(plot.x) });
  return (
    <>
      <div className="nx-chart-tip-place">
        {plot.kind === 'scatter' && <strong>{mark.name ?? active.drawn.series.name}</strong>}
        <span>{plot.x.kind === 'category' ? x : `${plot.x.label}: ${x}`}</span>
      </div>
      {same.map((item) => (
        <div key={item.drawn.key} className="nx-chart-tip-value">
          <Swatch placed={item} palette={palette} />
          <strong>{writeValue(item.drawn.mark.y, { kind: 'number', format: formatY })}</strong>
          <span>{plot.series.length > 1 ? item.drawn.series.name : plot.y.label}</span>
          {typeof item.drawn.mark.low === 'number' && typeof item.drawn.mark.high === 'number' && (
            <span>
              likely {formatY(item.drawn.mark.low)} to {formatY(item.drawn.mark.high)}
            </span>
          )}
          {item.drawn.mark.note && <span>{item.drawn.mark.note}</span>}
          {plot.counted && item.drawn.mark.count !== undefined && (
            <span>from {countWords(plot, item.drawn.mark.count)}</span>
          )}
        </div>
      ))}
      <div className="nx-hint">Click or press Enter to open the rows</div>
    </>
  );
}

/**
 * The picture. A canvas has no parts that the keyboard could reach, so this
 * keeps the place of every mark and moves its own focus ring between them.
 */
export function PlotView(props: PlotViewProps) {
  const { plot, label, onOpen, onNotes, frame, onPoint } = props;
  const id = useId();
  const box = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLDivElement>(null);
  const chart = useRef<EChartsType | null>(null);
  const layout = useRef<Layout | null>(null);
  const [placed, setPlaced] = useState<readonly Placed[]>([]);
  const [width, setWidth] = useState(0);
  const [ratio, setRatio] = useState(() => window.devicePixelRatio);
  const [activeKey, setActiveKey] = useState<string | null>(null);
  const [showing, setShowing] = useState(false);
  const [focused, setFocused] = useState(false);
  const { theme, moreContrast } = useChartTheme();
  const palette = useMemo(() => getPalette(theme, moreContrast), [theme, moreContrast]);
  const height = useMemo(() => props.height ?? chartHeight(plot), [plot, props.height]);

  useLayoutEffect(() => {
    const element = box.current;
    if (!element) return undefined;
    setWidth(element.clientWidth);
    const observer = new ResizeObserver(() => setWidth(element.clientWidth));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  // A zoom, or another screen, needs a canvas with other pixels.
  useEffect(() => {
    const list = matchMedia(`(resolution: ${ratio}dppx)`);
    const changed = () => setRatio(window.devicePixelRatio);
    list.addEventListener('change', changed);
    return () => list.removeEventListener('change', changed);
  }, [ratio]);

  useLayoutEffect(() => {
    if (!canvas.current || width === 0) return undefined;
    const started = startCanvas(canvas.current);
    chart.current = started;
    return () => {
      started.dispose();
      chart.current = null;
    };
  }, [ratio, width === 0]);

  useLayoutEffect(() => {
    const current = chart.current;
    if (!current || width === 0) return;
    current.resize({ width, height });
    const drawing = drawPlot(plot, palette, { width, frame });
    current.setOption(drawing.option, { notMerge: true });
    current.getZr().flush();
    layout.current = drawing.layout;
    const coord = (point: [number, number]) =>
      current.convertToPixel({ xAxisIndex: 0, yAxisIndex: 0 }, point) as [number, number];
    setPlaced(placeMarks(drawing.layout, pixels(plot, coord)));
    onNotes?.(drawing.notes);
  }, [plot, palette, width, height, ratio, frame, onNotes]);

  // The order for the arrow keys: along the first axis, and there by series.
  const ordered = useMemo(() => {
    const names = layout.current?.names ?? [];
    const at = (item: Placed) =>
      plot.x.kind === 'category'
        ? names.indexOf(String(item.drawn.mark.x))
        : Number(item.drawn.mark.x);
    return [...placed].sort((a, b) => at(a) - at(b) || a.drawn.seriesIndex - b.drawn.seriesIndex);
  }, [placed, plot]);

  const found = ordered.findIndex((item) => item.drawn.key === activeKey);
  const active = found >= 0 ? ordered[found] : undefined;
  const announced = active ?? ordered[0];

  function handleKeyDown(event: KeyboardEvent) {
    if (ordered.length === 0) return;
    const horizontal = Boolean(plot.horizontal);
    const [next, previous, nextSeries, previousSeries] = horizontal
      ? ['ArrowDown', 'ArrowUp', 'ArrowRight', 'ArrowLeft']
      : ['ArrowRight', 'ArrowLeft', 'ArrowUp', 'ArrowDown'];
    const step = Math.max(1, Math.round(ordered.length / 10));
    const go = (item: Placed | undefined) => {
      if (item) setActiveKey(item.drawn.key);
      setShowing(true);
      event.preventDefault();
    };
    const now = Math.max(found, 0);
    const along = (direction: 1 | -1): Placed | undefined => {
      if (!active) return ordered[0];
      // Stay on the same line when there is more than one.
      for (let i = found + direction; i >= 0 && i < ordered.length; i += direction) {
        if (ordered[i]?.drawn.seriesIndex === active.drawn.seriesIndex) return ordered[i];
      }
      return active;
    };
    const across = (direction: 1 | -1): Placed | undefined => {
      if (!active || plot.series.length === 1) return along(direction);
      const count = plot.series.length;
      for (let i = 1; i < count; i += 1) {
        const wanted = (active.drawn.seriesIndex + direction * i + count * i) % count;
        const candidates = ordered.filter((item) => item.drawn.seriesIndex === wanted);
        const distance = (item: Placed) =>
          horizontal
            ? Math.abs(item.point.y - active.point.y)
            : Math.abs(item.point.x - active.point.x);
        const closest = candidates.reduce<Placed | undefined>(
          (best, item) => (!best || distance(item) < distance(best) ? item : best),
          undefined,
        );
        if (closest) return closest;
      }
      return active;
    };
    switch (event.key) {
      case next:
        return go(along(1));
      case previous:
        return go(along(-1));
      case nextSeries:
        return go(across(1));
      case previousSeries:
        return go(across(-1));
      case 'Home':
        return go(ordered[0]);
      case 'End':
        return go(ordered.at(-1));
      case 'PageDown':
        return go(ordered[Math.min(ordered.length - 1, now + step)]);
      case 'PageUp':
        return go(ordered[Math.max(0, now - step)]);
      case 'Enter':
      case ' ':
        event.preventDefault();
        if (announced) onOpen(announced);
        return;
      case 'Escape':
        if (showing) {
          event.preventDefault();
          event.stopPropagation();
          setShowing(false);
        }
        return;
      default:
    }
  }

  const pointed = useCallback(
    (event: PointerEvent): Placed | null => {
      const area = box.current?.getBoundingClientRect();
      if (!area || !layout.current) return null;
      const pointer = { x: event.clientX - area.left, y: event.clientY - area.top };
      return markAt(layout.current, placed, pointer);
    },
    [placed],
  );

  const same = active
    ? plot.kind === 'scatter'
      ? [active]
      : ordered.filter((item) => item.drawn.mark.x === active.drawn.mark.x)
    : [];
  const ring = active?.bar
    ? {
        left: active.bar.x - 3,
        top: active.bar.y - 3,
        width: active.bar.width + 6,
        height: active.bar.height + 6,
      }
    : active && { left: active.point.x - 9, top: active.point.y - 9, width: 18, height: 18 };
  const tipLeft = active ? active.point.x > width / 2 : false;
  const lookedAt = active && showing ? active.point.x : null;
  useEffect(() => onPoint?.(lookedAt), [lookedAt, onPoint]);

  return (
    <div
      ref={box}
      className="nx-chart-plot"
      style={{ blockSize: height }}
      role="listbox"
      tabIndex={0}
      aria-label={`${label} Use the arrow keys to move between the marks and Enter to open the rows behind one.`}
      aria-activedescendant={announced ? `${id}-active` : undefined}
      onKeyDown={handleKeyDown}
      onFocus={() => {
        setFocused(true);
        if (!activeKey && ordered[0]) setActiveKey(ordered[0].drawn.key);
        setShowing(true);
      }}
      onBlur={() => {
        setFocused(false);
        setShowing(false);
      }}
      onPointerMove={(event) => {
        const item = pointed(event);
        setShowing(item !== null);
        if (item) setActiveKey(item.drawn.key);
      }}
      onPointerLeave={() => setShowing(focused)}
      onClick={(event) => {
        const item = pointed(event as unknown as PointerEvent);
        if (item) onOpen(item);
      }}
    >
      <div ref={canvas} className="nx-chart-canvas" aria-hidden="true" />
      {announced ? (
        <div
          id={`${id}-active`}
          role="option"
          className="nx-sr"
          aria-selected={active !== undefined}
          aria-setsize={ordered.length}
          aria-posinset={ordered.indexOf(announced) + 1}
        >
          {describeMark(plot, announced)}
        </div>
      ) : (
        <div role="option" className="nx-sr" aria-selected={false} aria-disabled="true">
          No marks
        </div>
      )}
      {placed.length === 0 && width > 0 && (
        <div className="nx-chart-nothing" aria-hidden="true">
          No data
        </div>
      )}
      {active && showing && ring && (
        <>
          <div
            className={active.bar ? 'nx-chart-ring' : 'nx-chart-ring nx-chart-ring-dot'}
            style={ring}
            aria-hidden="true"
          />
          <div
            className="nx-chart-tip"
            aria-hidden="true"
            style={{
              top: Math.max(0, Math.min(active.point.y - 20, height - 90)),
              ...(tipLeft ? { right: width - active.point.x + 16 } : { left: active.point.x + 16 }),
            }}
          >
            <Tooltip plot={plot} active={active} same={same} palette={palette} />
          </div>
        </>
      )}
    </div>
  );
}
