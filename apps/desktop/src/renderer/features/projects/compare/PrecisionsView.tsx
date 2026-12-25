/** The same version in 16, 8 and 4 bits: memory, speed and score (VIS-4). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  formatMemory,
  formatNumber,
  formatShare,
  KeyValueList,
  Load,
  SampleDataNotice,
  SelectField,
  StatusLabel,
  Toolbar,
  type Tone,
  useRequest,
} from '@nexgile/ui';
import {
  bitsOf,
  Chart,
  type OpenedBuild,
  type PrecisionBuild,
  precisionMemoryChart,
  precisionScoresChart,
  precisionSpeedChart,
} from '@nexgile/ui/charts';
import { useMemo, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { ChartsOfVersion } from '../../../app/evidence';
import { useLiveReload } from '../../../app/live';
import { useRights } from '../../../app/rights';
import type { Line } from '../words';
import { type BuildColumn, type PairedCase, type Precisions, precisionData } from './data';
import { PairedCases } from './PairedCases';
import { TestDialog } from './TestDialog';

const TOPICS = ['evaluation.run.finished', 'registry.version.registered'];

const STATES: Record<BuildColumn['state'], { tone: Tone; words: string }> = {
  tested: { tone: 'good', words: 'Tested' },
  testing: { tone: 'info', words: 'Tested now' },
  not_tested: { tone: 'quiet', words: 'Not tested' },
  other_test: { tone: 'warn', words: 'Tested with other cases' },
  failed: { tone: 'bad', words: 'Test failed' },
};

const lost = ({ first, second }: PairedCase) => !first && second;

export function PrecisionsView(props: {
  line: Line;
  versionId: string | null;
  onVersion: (id: string) => void;
}) {
  const { line, versionId, onVersion } = props;
  const found = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/projects/lines/{line_id}/precisions', {
          params: {
            path: { line_id: line.id },
            query: versionId ? { version_id: versionId } : {},
          },
          signal,
        }),
      ),
    [line.id, versionId],
  );
  useLiveReload(TOPICS, found.reload);
  return (
    <Card title="Smaller builds">
      <Load state={found} loadingLabel="Comparing the builds">
        {(data) =>
          data.nothing ? (
            <EmptyState title={data.nothing.reason}>{data.nothing.next_step}</EmptyState>
          ) : (
            <Builds line={line} data={data} onVersion={onVersion} onChanged={found.reload} />
          )
        }
      </Load>
    </Card>
  );
}

function Builds(props: {
  line: Line;
  data: Precisions;
  onVersion: (id: string) => void;
  onChanged: () => void;
}) {
  const { line, data, onVersion, onChanged } = props;
  const [testing, setTesting] = useState<BuildColumn | null>(null);
  const mayTest = useRights()('build', line.project_id) && !line.read_only_reason;
  const chartData = useMemo(() => precisionData(data), [data]);
  const charts = useMemo(
    () => ({
      scores: precisionScoresChart((opened) => <CasesOf opened={opened} data={data} />),
      memory: precisionMemoryChart((build) => <AboutBuild build={build} />),
      speed: precisionSpeedChart((build) => <AboutBuild build={build} />),
    }),
    [data],
  );
  const like = data.builds.find((build) => build.state === 'tested');
  const isAnyTested = like !== undefined;

  const columns: ReadonlyArray<Column<BuildColumn>> = [
    {
      id: 'build',
      header: 'Build',
      minWidth: 9,
      cell: (build) => (
        <span className="compare-build">
          <Link to={`/registry/versions/${build.version_id}`}>
            {bitsOf(build)}, {build.name}
          </Link>
          <small>{build.is_original ? 'the original' : (build.method ?? 'a smaller build')}</small>
        </span>
      ),
    },
    {
      id: 'memory',
      header: 'Memory',
      minWidth: 7,
      cell: (build) =>
        build.memory_bytes === null
          ? 'Not known'
          : `${formatMemory(Number(build.memory_bytes))}, ${build.memory_is_measured ? 'measured' : 'calculated'}`,
    },
    {
      id: 'speed',
      header: 'Speed',
      minWidth: 9,
      cell: ({ speed }) =>
        speed ? (
          <span className="compare-build">
            {formatNumber(speed.tokens_per_second, { maximumFractionDigits: 1 })} tokens per second
            <small dir="auto">{speed.device}</small>
          </span>
        ) : (
          'Not measured'
        ),
    },
    {
      id: 'score',
      header: 'Cases that pass',
      minWidth: 16,
      grow: 2,
      cell: (build) =>
        build.state === 'tested' ? (
          <Score build={build} />
        ) : (
          <Missing build={build} onTest={mayTest ? () => setTesting(build) : null} />
        ),
    },
  ];

  return (
    <div className="nx-stack">
      {data.is_sample_data && <SampleDataNotice />}
      {data.originals.length > 1 && (
        <Toolbar label="Which version">
          <SelectField
            label="Version"
            value={data.version_id ?? ''}
            options={data.originals.map((one) => ({ value: one.version_id, label: one.name }))}
            onChange={onVersion}
          />
        </Toolbar>
      )}
      <DataTable
        label="Builds of this version"
        layout="fit"
        columns={columns}
        rows={data.builds}
        rowId={(build) => build.version_id}
      />
      <ChartsOfVersion versionId={data.version_id}>
        {isAnyTested && <Chart chart={charts.scores} data={chartData} />}
        <div className="compare-pair">
          <Chart chart={charts.memory} data={chartData} />
          <Chart chart={charts.speed} data={chartData} />
        </div>
      </ChartsOfVersion>
      {testing && (
        <TestDialog
          lineId={line.id}
          build={testing}
          test={data.test}
          likeRunId={like?.run_id ?? null}
          onClose={() => setTesting(null)}
          onStarted={() => {
            setTesting(null);
            onChanged();
          }}
        />
      )}
    </div>
  );
}

function Score({ build }: { build: BuildColumn }) {
  const { score, difference } = build;
  const words =
    difference === 'worse'
      ? ', clearly fewer than the original'
      : difference === 'better'
        ? ', clearly more than the original'
        : '';
  return (
    <span className="compare-build">
      <Link to={`/evaluation/runs/${build.run_id}`}>
        {formatShare(score?.rate)}
        {words}
      </Link>
      <small>
        {formatNumber(score?.passed)} of {formatNumber(score?.cases)} cases,{' '}
        {formatDateTime(build.tested_at)}
      </small>
    </span>
  );
}

function Missing({ build, onTest }: { build: BuildColumn; onTest: (() => void) | null }) {
  const { tone, words } = STATES[build.state];
  return (
    <div className="compare-missing">
      <StatusLabel tone={tone}>{words}</StatusLabel>
      {build.state !== 'not_tested' && <small dir="auto">{build.reason}</small>}
      {build.state !== 'not_tested' && build.run_id && (
        <Link to={`/evaluation/runs/${build.run_id}`}>Open the test</Link>
      )}
      {onTest && build.state !== 'testing' && (
        <Button size="small" icon="play" onClick={onTest} aria-label={`Run test for ${build.name}`}>
          Run test
        </Button>
      )}
    </div>
  );
}

/** For a smaller build, the cases that only the original got right come first. */
function CasesOf({ opened, data }: { opened: OpenedBuild; data: Precisions }) {
  const { build, slice } = opened;
  const run = (id: string) => data.builds.find((one) => one.version_id === id)?.run_id;
  const original = data.builds.find((one) => one.is_original);
  const [ours, theirs] = [run(build.version_id), original?.run_id];
  if (!ours) return <p>{build.reason ?? 'It has not been tested.'}</p>;
  if (build.is_original || !original || original.state !== 'tested' || !theirs) {
    return (
      <p>
        <Link to={`/evaluation/runs/${ours}${slice ? `?slice=${encodeURIComponent(slice)}` : ''}`}>
          Open the cases of {build.name}
          {slice && `, category “${slice}”`}
        </Link>
      </p>
    );
  }
  return (
    <>
      <h3>
        Only {original.name} is right{slice && `: ${slice}`}
      </h3>
      <PairedCases
        first={{ runId: ours, name: build.name }}
        second={{ runId: theirs, name: original.name }}
        slice={slice}
        wanted={lost}
      />
      <p>
        <Link to={`/evaluation/runs/${ours}${slice ? `?slice=${encodeURIComponent(slice)}` : ''}`}>
          All cases of {build.name}
        </Link>
      </p>
    </>
  );
}

function AboutBuild({ build }: { build: PrecisionBuild }) {
  const { memory, speed } = build;
  return (
    <div className="nx-stack">
      <KeyValueList
        items={[
          { label: 'Build', value: `${bitsOf(build)}, ${build.name}` },
          { label: 'Made with', value: build.method ?? (build.is_original ? 'the original' : '–') },
          {
            label: 'Memory',
            value: memory
              ? `${formatMemory(memory.bytes)}, ${memory.isMeasured ? 'measured' : 'calculated from the size of the weights'}`
              : 'Not known',
          },
          {
            label: 'Speed',
            value: speed
              ? `${formatNumber(speed.tokensPerSecond, { maximumFractionDigits: 1 })} tokens per second`
              : 'Not measured',
          },
          ...(speed
            ? [
                { label: 'Device', value: speed.device },
                { label: 'Measured', value: formatDateTime(speed.measuredAt) },
              ]
            : []),
        ]}
      />
      <p>
        <Link to={`/registry/versions/${build.version_id}`}>Open {build.name}</Link>
      </p>
    </div>
  );
}
