import FOUND from '../../../fixtures/compare/layer-changes.json';

import { KeyValueList, SampleDataNotice } from '../src';
import {
  type AdapterLayers,
  Chart,
  type LayerData,
  layerChangesChart,
  moduleChangesChart,
} from '../src/charts';

const { value } = FOUND;

const ADAPTERS: AdapterLayers[] = value.changes.map((change) => ({
  id: change.version_id,
  name: change.name,
  total: change.total,
  layers: change.layers,
  layersKnown: change.layers_known,
  outside: change.outside,
  notMeasured: change.not_measured,
}));

const of = (adapters: AdapterLayers[]): LayerData => ({
  baseName: value.changes[0]?.base_name ?? '',
  adapters,
  madeUp: value.is_sample_data,
});

const layersChart = layerChangesChart(({ adapter, layer }) => (
  <KeyValueList
    items={
      layer.modules.length > 0
        ? layer.modules.map(({ module, size }) => ({ label: module, value: String(size) }))
        : [{ label: adapter.name, value: `Layer ${layer.layer} was not trained` }]
    }
  />
));
const modulesChart = moduleChangesChart(({ module, name }) => (
  <KeyValueList items={[{ label: name, value: `${module?.layers.length ?? 0} layers` }]} />
));

/** The app has them on the page of a model line, for experts. */
export function LayerExamples() {
  return (
    <>
      <SampleDataNotice />
      <div className="g-charts">
        <Chart chart={layersChart} data={of(ADAPTERS.slice(0, 1))} />
        <Chart chart={layersChart} data={of(ADAPTERS)} />
        <Chart chart={modulesChart} data={of(ADAPTERS)} />
      </div>
    </>
  );
}
