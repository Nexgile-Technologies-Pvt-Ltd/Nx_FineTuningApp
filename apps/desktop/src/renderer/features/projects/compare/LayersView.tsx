/** Which layers an adapter changed most, and two adapters beside each other (VIS-14). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatNumber,
  Load,
  Notice,
  SampleDataNotice,
  SelectField,
  Toolbar,
  useRequest,
} from '@nexgile/ui';
import {
  Chart,
  layerChangesChart,
  moduleChangesChart,
  type OpenedLayer,
  type OpenedModule,
} from '@nexgile/ui/charts';
import { useMemo } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { ChartsOfVersion } from '../../../app/evidence';
import { useLiveReload } from '../../../app/live';
import type { Line } from '../words';
import { type LayerChanges, type LayerVersion, layerData } from './data';

const TOPICS = ['registry.version.registered'];

const readLayers = (lineId: string, query: { version_id?: string; against_id?: string }) =>
  function read(signal: AbortSignal) {
    return unwrap(
      engine.GET('/api/v1/projects/lines/{line_id}/layers', {
        params: { path: { line_id: lineId }, query },
        signal,
      }),
    );
  };

interface Choice {
  versionId: string | null;
  againstId: string | null;
  onChoose: (versionId: string, againstId: string | null) => void;
}

export function LayersView({ line, ...choice }: { line: Line } & Choice) {
  // The list opens no file. An adapter is read only after someone has chosen it.
  const found = useRequest(readLayers(line.id, {}), [line.id]);
  useLiveReload(TOPICS, found.reload);
  return (
    <Card title="What an adapter changed, for experts">
      <Load state={found} loadingLabel="Loading the versions">
        {({ versions }) =>
          versions.length === 0 ? (
            <EmptyState title="This model line has no version yet">
              Train a model. Its adapter can then be looked at here.
            </EmptyState>
          ) : (
            <div className="nx-stack">
              <Choose versions={versions} {...choice} />
              {choice.versionId ? (
                <Changes line={line} versions={versions} {...choice} versionId={choice.versionId} />
              ) : (
                <p>
                  Choose a version, to see how much it changed each layer of its base model. This
                  helps a review. It does not explain the answers of the model.
                </p>
              )}
            </div>
          )
        }
      </Load>
    </Card>
  );
}

const NONE = 'none';

/** Why the second version cannot stand beside the first one. */
function blockedReason(one: LayerVersion, first: LayerVersion | undefined): string | undefined {
  if (!one.is_adapter) return 'has no adapter';
  if (first && one.base_digest !== first.base_digest) return `trained on ${one.base_name}`;
  return undefined;
}

function Choose({
  versions,
  versionId,
  againstId,
  onChoose,
}: { versions: LayerVersion[] } & Choice) {
  const first = versions.find((one) => one.version_id === versionId);
  const others = versions.filter((one) => one.version_id !== versionId);
  const chooseFirst = (id: string) => {
    const next = versions.find((one) => one.version_id === id);
    const second = versions.find((one) => one.version_id === againstId);
    const fits = second && second !== next && !blockedReason(second, next);
    onChoose(id, fits ? second.version_id : null);
  };
  return (
    <Toolbar label="Which adapters">
      <SelectField
        label="Version to look at"
        value={versionId ?? ''}
        placeholder="Choose a version"
        options={versions.map((one) => ({
          value: one.version_id,
          label: `${one.name}, ${one.is_adapter ? 'an adapter' : 'no adapter'}`,
        }))}
        onChange={chooseFirst}
      />
      {first?.is_adapter && others.length > 0 && (
        <SelectField
          label="Compare with"
          value={againstId ?? NONE}
          options={[
            { value: NONE, label: 'No other version' },
            ...others.map((one) => {
              const reason = blockedReason(one, first);
              return {
                value: one.version_id,
                label: one.name,
                ...(reason ? { blockedReason: reason } : {}),
              };
            }),
          ]}
          onChange={(id) => onChoose(first.version_id, id === NONE ? null : id)}
        />
      )}
    </Toolbar>
  );
}

function Changes(props: { line: Line; versions: LayerVersion[] } & Choice & { versionId: string }) {
  const { line, versions, versionId, againstId, onChoose } = props;
  const query = { version_id: versionId, ...(againstId ? { against_id: againstId } : {}) };
  const found = useRequest(readLayers(line.id, query), [line.id, versionId, againstId]);
  return (
    <Load state={found} loadingLabel="Checking and reading the adapter">
      {(data) => (
        <ChartsOfVersion versionId={versionId}>
          <Shown data={data} versions={versions} onVersion={(id) => onChoose(id, null)} />
        </ChartsOfVersion>
      )}
    </Load>
  );
}

function Shown(props: {
  data: LayerChanges;
  versions: LayerVersion[];
  onVersion: (id: string) => void;
}) {
  const { data, versions, onVersion } = props;
  const chartData = useMemo(() => layerData(data), [data]);
  return (
    <div className="nx-stack">
      {data.is_sample_data && <SampleDataNotice />}
      {data.changes.map(
        ({ version_id, unmeasured }) =>
          unmeasured && (
            <NotMeasured
              key={version_id}
              why={unmeasured}
              parent={versions.find((one) => one.version_id === unmeasured.parent_version_id)}
              onVersion={onVersion}
            />
          ),
      )}
      {chartData.adapters.length > 0 && (
        <>
          <Chart chart={LAYERS} data={chartData} />
          <Chart chart={MODULES} data={chartData} />
        </>
      )}
    </div>
  );
}

function NotMeasured(props: {
  why: Schemas['Unmeasured'];
  parent: LayerVersion | undefined;
  onVersion: (id: string) => void;
}) {
  const { why, parent, onVersion } = props;
  return (
    <Notice tone="info" title={why.reason}>
      <p>{why.needs}</p>
      {parent && (
        <Button size="small" onClick={() => onVersion(parent.version_id)}>
          Look at {parent.name}, which it was made from
        </Button>
      )}
    </Notice>
  );
}

const LAYERS = layerChangesChart((opened) => <PartsOf {...opened} />);
const MODULES = moduleChangesChart((opened) => <PlacesOf {...opened} />);

interface Part {
  id: string;
  name: string;
  size: number;
  rank: number;
}

const partColumns = (header: string): ReadonlyArray<Column<Part>> => [
  { id: 'name', header, minWidth: 10, grow: 2, cell: ({ name }) => <span dir="auto">{name}</span> },
  {
    id: 'size',
    header: 'Size of the change',
    minWidth: 7,
    cell: ({ size }) =>
      formatNumber(size, { maximumFractionDigits: 20, maximumSignificantDigits: 4 }),
  },
  { id: 'rank', header: 'Rank', minWidth: 4, cell: ({ rank }) => formatNumber(rank) },
];
const BY_MODULE = partColumns('Module');
const BY_LAYER = partColumns('Layer');

function PartsOf({ adapter, layer }: OpenedLayer) {
  const title = `Layer ${layer.layer} in ${adapter.name}`;
  return (
    <>
      <h3>{title}</h3>
      {layer.modules.length === 0 ? (
        <p>{adapter.name} did not train this layer.</p>
      ) : (
        <DataTable
          label={title}
          layout="fit"
          columns={BY_MODULE}
          rows={layer.modules.map((part) => ({ ...part, id: part.module, name: part.module }))}
          rowId={(part) => part.id}
        />
      )}
      <OpenVersion id={adapter.id} name={adapter.name} />
    </>
  );
}

function PlacesOf({ adapter, module, name }: OpenedModule) {
  const title = `“${name}” in ${adapter.name}`;
  return (
    <>
      <h3>{title}</h3>
      {module ? (
        <DataTable
          label={title}
          layout="fit"
          columns={BY_LAYER}
          rows={module.layers.map((part) => ({
            ...part,
            id: String(part.layer),
            name: `Layer ${part.layer}`,
          }))}
          rowId={(part) => part.id}
        />
      ) : (
        <p>{adapter.name} did not train this part.</p>
      )}
      <OpenVersion id={adapter.id} name={adapter.name} />
    </>
  );
}

function OpenVersion({ id, name }: { id: string; name: string }) {
  return (
    <p>
      <Link to={`/registry/versions/${id}`}>Open {name}</Link>
    </p>
  );
}
