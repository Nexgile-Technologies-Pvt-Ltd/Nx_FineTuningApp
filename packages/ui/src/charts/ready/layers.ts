/**
 * Which layers of the base model an adapter changed most (VIS-14).
 *
 * It is for experts, and it helps a review. It never says that a change is good or bad, because
 * the size of a change does not tell.
 */
import type { ReactNode } from 'react';
import { formatNumber, formatShare, NO_VALUE } from '../../lib/format';
import { type ChartSource, type ChartSpec, defineChart, type Headline, type Mark } from '../types';

export interface ModuleSize {
  /** As in the file of the adapter: "self_attn.q_proj". */
  module: string;
  size: number;
  rank: number;
}

export interface LayerSize {
  /** Counted from 0, as in the file. */
  layer: number;
  /** Null when the adapter does not train this layer. */
  size: number | null;
  modules: readonly ModuleSize[];
}

export interface AdapterLayers {
  id: string;
  /** "v5". */
  name: string;
  total: number;
  /** Every layer of the base model, in order. */
  layers: readonly LayerSize[];
  /** False when the list ends with the last trained layer, because nobody knows how many follow. */
  layersKnown: boolean;
  /** Outside the layers, such as the embedding. */
  outside: readonly ModuleSize[];
  /** Parts that the adapter replaces as a whole, so that its file does not say how much changed. */
  notMeasured: readonly string[];
}

export interface LayerData {
  baseName: string;
  /** One, or two on the same base model. */
  adapters: readonly AdapterLayers[];
  madeUp: boolean;
}

/** What the measure means, and what nobody can read from it. On the screen and in every export. */
export const LAYER_LIMITS = [
  '“Size of the change” is the size (Frobenius norm) of what the adapter adds to the weights of a layer. Layers are counted from 0, as in the file.',
  'This chart shows how much the numbers changed. It does not explain why the model answers as it does, and a large change is neither better nor worse than a small one. It does not compare a change with the size of the weights before it.',
] as const;

/** So close to each other, nothing stands out (proposed). */
const ABOUT_EQUAL = 1.2;

const sizeText = (size: number) =>
  formatNumber(size, { maximumFractionDigits: 20, maximumSignificantDigits: 3 });
const times = (ratio: number) => `${formatNumber(ratio, { maximumFractionDigits: 1 })} times`;

const trained = (adapter: AdapterLayers) =>
  adapter.layers.filter((it): it is LayerSize & { size: number } => it.size !== null);

function median(values: readonly number[]): number {
  const sorted = values.toSorted((a, b) => a - b);
  const middle = sorted.length / 2;
  return ((sorted[Math.floor(middle)] ?? 0) + (sorted[Math.ceil(middle) - 1] ?? 0)) / 2;
}

/** The layer that changed most. Null when no layer stands out. */
export function mostChanged(
  adapter: AdapterLayers,
): { layer: number; size: number; timesTheMiddle: number } | null {
  const layers = trained(adapter);
  const most = layers.toSorted((a, b) => b.size - a.size)[0];
  const middle = median(layers.map((it) => it.size));
  if (!most || layers.length < 2 || most.size < middle * ABOUT_EQUAL) return null;
  return { ...most, timesTheMiddle: most.size / middle };
}

/** "layers 0 to 3, 7, and 9 to 11". */
export function layerRanges(layers: readonly number[]): string {
  const ranges: [number, number][] = [];
  for (const layer of layers) {
    const last = ranges.at(-1);
    if (last && last[1] === layer - 1) last[1] = layer;
    else ranges.push([layer, layer]);
  }
  const words = ranges.map(([from, to]) => (from === to ? `${from}` : `${from} to ${to}`));
  const list = words.length > 1 ? `${words.slice(0, -1).join(', ')} and ${words.at(-1)}` : words[0];
  return `${layers.length === 1 ? 'layer' : 'layers'} ${list ?? NO_VALUE}`;
}

function layersHeadline({ adapters }: LayerData): Headline {
  const [first, second] = adapters;
  if (!first) return { finding: 'No version is chosen', action: null, tone: 'quiet' };
  const still = adapters.filter((adapter) => adapter.total === 0);
  if (still.length > 0) {
    const names = still.map((adapter) => adapter.name).join(' and ');
    return {
      finding: `${names} ${still.length === 1 ? 'changes' : 'change'} nothing: every change in the file is zero`,
      action: 'Look at the training run. It may have ended before it learned anything.',
      tone: 'warn',
    };
  }
  const info = (finding: string): Headline => ({ finding, action: null, tone: 'info' });
  const top = mostChanged(first);
  const inLayers = trained(first).length;
  if (inLayers === 0) return info(`${first.name} changes no layer, only parts outside the layers`);
  if (!second) {
    if (inLayers === 1) return info(`${first.name} changes only layer ${trained(first)[0]?.layer}`);
    return info(
      top
        ? `${first.name} changed layer ${top.layer} most${Number.isFinite(top.timesTheMiddle) ? `, ${times(top.timesTheMiddle)} as much as the layer in the middle` : ''}`
        : `${first.name} changed all of its ${formatNumber(inLayers)} trained layers about equally`,
    );
  }
  const [more, less] = first.total >= second.total ? [first, second] : [second, first];
  const ratio = more.total / less.total;
  const amount =
    ratio < ABOUT_EQUAL
      ? `${first.name} and ${second.name} changed the model about equally`
      : `${more.name} changed the model ${times(ratio)} as much as ${less.name}`;
  const other = mostChanged(second);
  const where =
    top && other
      ? top.layer === other.layer
        ? `. Both changed layer ${top.layer} most`
        : `. ${first.name} changed layer ${top.layer} most, and ${second.name} layer ${other.layer}`
      : top || other
        ? `. ${top ? first.name : second.name} changed layer ${(top ?? other)?.layer} most, and in ${top ? second.name : first.name} no layer stands out`
        : '';
  return info(`${amount}${where}`);
}

function source(data: LayerData): ChartSource {
  const { adapters } = data;
  const matrices = adapters.reduce(
    (sum, it) =>
      sum + it.outside.length + it.layers.reduce((all, layer) => all + layer.modules.length, 0),
    0,
  );
  const names = adapters.map((adapter) => adapter.name).join(' and ');
  return {
    name: `${adapters.length > 1 ? 'Adapters' : 'Adapter'} ${names}, trained on ${data.baseName}`,
    datasetVersion: null,
    timeRange: null,
    sampleSize: matrices,
    unit: ['changed weight matrix', 'changed weight matrices'],
    madeUp: data.madeUp,
    sampleNote: [...LAYER_LIMITS, ...adapters.flatMap((it) => notesOf(it, countOf(data)))],
  };
}

/** How many layers the chart shows. */
const countOf = ({ adapters }: LayerData) => Math.max(0, ...adapters.map((it) => it.layers.length));

const upTo = (count: number) => Array.from({ length: count }, (_, layer) => layer);

/** What a gap in the chart means, and what is missing from it. */
function notesOf(adapter: AdapterLayers, layers: number): string[] {
  const gaps = upTo(layers).filter((layer) => (adapter.layers[layer]?.size ?? null) === null);
  const { name, outside, notMeasured } = adapter;
  const largest = outside.toSorted((a, b) => b.size - a.size);
  return [
    ...(gaps.length > 0 ? [`Not trained in ${name}: ${layerRanges(gaps)}`] : []),
    ...(adapter.layersKnown
      ? []
      : [
          `Nobody has recorded how many layers the base model has. Layers after the last one shown were not trained in ${name}`,
        ]),
    ...(largest.length > 0
      ? [
          `Changed outside the layers in ${name}: ${largest.map((it) => `${it.module} (${sizeText(it.size)})`).join(', ')}`,
        ]
      : []),
    ...(notMeasured.length > 0
      ? [
          `Replaced as a whole in ${name}, so its file does not say how much changed: ${notMeasured.join(', ')}`,
        ]
      : []),
  ];
}

const SIZE_AXIS = { label: 'Size of the change', kind: 'number', format: sizeText } as const;
/** In the picture, and in the table. A gap alone would look like a change of zero. */
const NOT_TRAINED = { label: 'not trained', note: 'not trained' };

export interface OpenedLayer {
  adapter: AdapterLayers;
  layer: LayerSize;
}

export function layerChangesChart(
  behind: (opened: OpenedLayer) => ReactNode,
): ChartSpec<LayerData> {
  return defineChart<LayerData>({
    id: 'layer-changes',
    question: 'Which layers did the adapter change most?',
    headline: layersHeadline,
    source,
    plot: (data) => {
      const layers = upTo(countOf(data));
      return {
        kind: 'bar',
        x: { label: 'Layer', kind: 'category' },
        y: SIZE_AXIS,
        series: data.adapters.map((adapter) => ({
          id: adapter.id,
          name: adapter.name,
          marks: layers.map((layer): Mark => {
            const size = adapter.layers[layer]?.size ?? null;
            return {
              id: String(layer),
              x: String(layer),
              y: size,
              ...(size === null ? NOT_TRAINED : {}),
            };
          }),
        })),
      };
    },
    behind: ({ series, index }, { adapters }) => {
      const adapter = adapters.find((it) => it.id === series.id);
      return adapter
        ? behind({
            adapter,
            layer: adapter.layers[index] ?? { layer: index, size: null, modules: [] },
          })
        : null;
    },
  });
}

// --- By module ------------------------------------------------------------------------------------

export interface ModuleTotal {
  module: string;
  size: number;
  /** Where it was changed, the largest change first. */
  layers: readonly { layer: number; size: number; rank: number }[];
}

/** The same module in all layers together: the root of the sum of the squares. */
export function modulesOf(adapter: AdapterLayers): ModuleTotal[] {
  const found = new Map<string, { layer: number; size: number; rank: number }[]>();
  for (const { layer, modules } of adapter.layers) {
    for (const { module, size, rank } of modules) {
      found.set(module, [...(found.get(module) ?? []), { layer, size, rank }]);
    }
  }
  return [...found]
    .map(([module, layers]) => ({
      module,
      size: Math.hypot(...layers.map((it) => it.size)),
      layers: layers.toSorted((a, b) => b.size - a.size),
    }))
    .toSorted((a, b) => b.size - a.size);
}

function modulesHeadline({ adapters }: LayerData): Headline {
  const said = adapters.flatMap((adapter) => {
    const [most] = modulesOf(adapter);
    const all = Math.hypot(...trained(adapter).map((it) => it.size));
    // The squares add up, so that a share of them is a share of the whole.
    return most && all > 0
      ? [{ name: adapter.name, module: most.module, share: (most.size / all) ** 2 }]
      : [];
  });
  const [first, second] = said;
  if (!first) return { finding: 'No module in a layer changed', action: null, tone: 'info' };
  const same = second?.module === first.module;
  const finding = same
    ? `${first.name} and ${second.name} both changed “${first.module}” most: it holds ${formatShare(first.share)} and ${formatShare(second.share)} of the change`
    : said
        .map(
          ({ name, module, share }) =>
            `${name} changed “${module}” most: it holds ${formatShare(share)} of the change`,
        )
        .join('. ');
  return { finding, action: null, tone: 'info' };
}

export interface OpenedModule {
  adapter: AdapterLayers;
  module: ModuleTotal | null;
  name: string;
}

export function moduleChangesChart(
  behind: (opened: OpenedModule) => ReactNode,
): ChartSpec<LayerData> {
  return defineChart<LayerData>({
    id: 'module-changes',
    question: 'Which part of the layers did the adapter change most?',
    headline: modulesHeadline,
    source: (data) => {
      const about = source(data);
      return {
        ...about,
        sampleNote: [
          ...[about.sampleNote ?? []].flat(),
          'A share of the change is counted in squares, because the squares of the parts add up to the square of the whole',
        ],
      };
    },
    plot: ({ adapters }) => {
      const totals = adapters.map((adapter) => ({ adapter, modules: modulesOf(adapter) }));
      const names = [...new Set(totals.flatMap((it) => it.modules.map(({ module }) => module)))];
      return {
        kind: 'bar',
        horizontal: true,
        x: { label: 'Module', kind: 'category' },
        y: SIZE_AXIS,
        series: totals.map(({ adapter, modules }) => ({
          id: adapter.id,
          name: adapter.name,
          marks: names.map((name): Mark => {
            const size = modules.find((it) => it.module === name)?.size ?? null;
            return {
              id: name,
              x: name,
              y: size,
              ...(size === null ? NOT_TRAINED : {}),
            };
          }),
        })),
      };
    },
    behind: ({ series, mark }, { adapters }) => {
      const adapter = adapters.find((it) => it.id === series.id);
      if (!adapter) return null;
      const name = String(mark.x);
      const module = modulesOf(adapter).find((it) => it.module === name) ?? null;
      return behind({ adapter, module, name });
    },
  });
}
