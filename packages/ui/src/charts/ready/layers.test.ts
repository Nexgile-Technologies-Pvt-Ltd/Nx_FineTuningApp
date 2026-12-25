// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';
import FOUND from '../../../../../fixtures/compare/layer-changes.json';
import { toSvg } from '../render';
import { describeSource, toCsv, toTable } from '../table';
import type { ChartSpec } from '../types';
import {
  type AdapterLayers,
  LAYER_LIMITS,
  type LayerData,
  layerChangesChart,
  layerRanges,
  moduleChangesChart,
  modulesOf,
  mostChanged,
} from './layers';

const adapters: AdapterLayers[] = FOUND.value.changes.map((change) => ({
  id: change.version_id,
  name: change.name,
  total: change.total,
  layers: change.layers,
  layersKnown: change.layers_known,
  outside: change.outside,
  notMeasured: change.not_measured,
}));
const [v3, v2] = adapters as [AdapterLayers, AdapterLayers];
const of = (...shown: AdapterLayers[]): LayerData => ({
  baseName: 'SAMPLE base model 8B',
  adapters: shown,
  madeUp: true,
});
/** One module for each layer. Null stands for a layer that was not trained. */
const made = (name: string, ...sizes: (number | null)[]): AdapterLayers => ({
  id: name,
  name,
  total: Math.hypot(...sizes.map((size) => size ?? 0)),
  layers: sizes.map((size, layer) => ({
    layer,
    size,
    modules: size === null ? [] : [{ module: 'q_proj', size, rank: 8 }],
  })),
  layersKnown: true,
  outside: [],
  notMeasured: [],
});

const layers = layerChangesChart(() => null);
const modules = moduleChangesChart(() => null);
const says = (chart: ChartSpec<LayerData>, ...shown: AdapterLayers[]) =>
  chart.headline(of(...shown)).finding;

describe('which layers an adapter changed most', () => {
  it('names the layer, and compares it with the one in the middle', () => {
    expect(layers.headline(of(v3))).toEqual({
      finding: 'v3 changed layer 13 most, 2.4 times as much as the layer in the middle',
      action: null,
      tone: 'info',
    });
  });

  it('names no layer when none stands out', () => {
    expect(says(layers, made('v1', 1, 1.1, 1.05))).toBe(
      'v1 changed all of its 3 trained layers about equally',
    );
    expect(says(layers, made('v1', null, 4))).toBe('v1 changes only layer 1');
    expect(mostChanged(made('v1', 0, 0, 5))?.timesTheMiddle).toBe(Number.POSITIVE_INFINITY);
    expect(says(layers, made('v1', 0, 0, 5))).toBe('v1 changed layer 2 most');
  });

  it('compares two adapters', () => {
    expect(says(layers, v3, v2)).toBe(
      'v3 changed the model 2.2 times as much as v2. v3 changed layer 13 most, and v2 layer 12',
    );
    expect(says(layers, made('v5', 1, 1, 9), made('v4', 1, 2, 8.9))).toBe(
      'v5 and v4 changed the model about equally. Both changed layer 2 most',
    );
    expect(says(layers, made('v5', 1, 1, 1), made('v4', 1, 1, 9))).toBe(
      'v4 changed the model 5.3 times as much as v5. v4 changed layer 2 most, and in v5 no layer stands out',
    );
  });

  it('says that an adapter with zeros changes nothing', () => {
    const said = layers.headline(of(made('v1', 0, 0)));
    expect(said.finding).toBe('v1 changes nothing: every change in the file is zero');
    expect(said.tone).toBe('warn');
    expect(said.action).toContain('training run');
  });

  it('shows the layers that the adapter does not cover as "not trained", never as zero', () => {
    const { series } = layers.plot(of(v3));
    expect(series[0]?.marks).toHaveLength(16);
    expect(series[0]?.marks.slice(0, 5).map((mark) => [mark.y === null, mark.label])).toEqual([
      ...Array.from({ length: 4 }, () => [true, 'not trained']),
      [false, undefined],
    ]);
    expect(describeSource(layers.source(of(v3, v2)))).toContain('Not trained in v3: layers 0 to 3');
    const { rows } = toTable(layers.plot(of(v3)));
    expect(JSON.stringify(rows[0])).toContain('not trained');
  });

  it('writes "not trained" once across neighbouring layers in the picture', () => {
    const drawn = (...shown: AdapterLayers[]) => {
      const data = of(...shown);
      const svg = toSvg({
        question: layers.question,
        headline: layers.headline(data),
        source: layers.source(data),
        plot: layers.plot(data),
        created: new Date('2026-12-01T09:00:00Z'),
        theme: 'light',
      });
      return svg.match(/>not trained</g)?.length ?? 0;
    };
    expect(drawn(v3)).toBe(1);
    expect(drawn(made('v1', null, null, 1, 2, null, null, null))).toBe(2);
    expect(drawn(v2)).toBe(0);
  });

  it('says it for layers that only the other adapter has', () => {
    const notes = describeSource(layers.source(of(made('v5', 1, 2, 3), made('v4', 1))));
    expect(notes).toContain('Not trained in v4: layers 1 to 2');
  });

  it('writes what the chart cannot show', () => {
    const odd: AdapterLayers = {
      ...made('v1', 1, 2),
      layersKnown: false,
      outside: [{ module: 'embed_tokens', size: 4, rank: 8 }],
      notMeasured: ['lm_head'],
    };
    const notes = describeSource(layers.source(of(odd))).join('\n');
    expect(notes).toContain('Changed outside the layers in v1: embed_tokens (4)');
    expect(notes).toContain('Replaced as a whole in v1');
    expect(notes).toContain('Nobody has recorded how many layers the base model has');
  });

  it('opens the modules of a layer', () => {
    const behind = vi.fn(() => null);
    const chart = layerChangesChart(behind);
    const plot = chart.plot(of(v3, v2));
    const series = plot.series[0];
    const mark = series?.marks[13];
    if (!series || !mark) throw new Error('no mark');
    chart.behind({ series, mark, index: 13 }, of(v3, v2));
    expect(behind).toHaveBeenCalledWith({ adapter: v3, layer: v3.layers[13] });
  });
});

describe('which part of the layers changed most', () => {
  it('adds the squares of the same module in all layers', () => {
    const [most] = modulesOf(v3);
    const sizes = v3.layers.flatMap((it) =>
      it.modules.filter((part) => part.module === 'self_attn.q_proj').map((part) => part.size),
    );
    expect(most?.module).toBe('self_attn.q_proj');
    expect(most?.size).toBeCloseTo(Math.sqrt(sizes.reduce((sum, size) => sum + size * size, 0)));
    expect(most?.layers[0]?.layer).toBe(13);
  });

  it('says how much of the change it holds', () => {
    // 1², 0.75² and 0.5² make 1.8125, so the first part holds 55.2%.
    expect(says(modules, v3)).toBe(
      'v3 changed “self_attn.q_proj” most: it holds 55.2% of the change',
    );
    expect(says(modules, v3, v2)).toBe(
      'v3 and v2 both changed “self_attn.q_proj” most: it holds 55.2% and 55.2% of the change',
    );
  });
});

describe('the note about the limits', () => {
  it.each([
    ['layers', layers],
    ['modules', modules],
  ])('is below the chart of the %s, and in every export', async (_, chart) => {
    const data = of(v3, v2);
    const plot = chart.plot(data);
    const about = {
      question: chart.question,
      headline: chart.headline(data),
      source: chart.source(data),
      created: new Date('2026-12-01T09:00:00Z'),
    };
    const csv = await toCsv({ ...about, table: toTable(plot) }).text();
    const svg = toSvg({ ...about, plot, theme: 'light' });
    const picture = [...svg.matchAll(/<text[^>]*>([^<]*)<\/text>/g)].map((it) => it[1]).join(' ');
    for (const note of LAYER_LIMITS) {
      expect(describeSource(about.source)).toContain(note);
      expect(csv.replaceAll('""', '"')).toContain(note);
      expect(picture).toContain(note);
    }
    expect(picture).toContain('neither better nor worse');
  });
});

it('writes layers as ranges', () => {
  expect(layerRanges([0, 1, 2, 3, 7, 9, 10])).toBe('layers 0 to 3, 7 and 9 to 10');
  expect(layerRanges([5])).toBe('layer 5');
});
