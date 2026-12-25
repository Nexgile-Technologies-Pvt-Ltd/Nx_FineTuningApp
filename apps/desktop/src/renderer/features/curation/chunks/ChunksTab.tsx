import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  parseNumber,
  plural,
  type Problem,
  RadioField,
  SelectField,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { Chart } from '@nexgile/ui/charts';
import { useCallback, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { pathTo } from '../project';
import { RunNotice } from '../RunNotice';
import { type Run, useRun } from '../requests';
import { ChangesByHand, PairsToCheck } from './ByHand';
import { ChunkList } from './ChunkList';
import { sizeChart } from './sizes';
import {
  ChunkFlags,
  ChunkText,
  headingText,
  loadOverview,
  type Overview,
  pagesText,
  type Preview,
  type Settings,
  settingsText,
} from './words';

type Dataset = Schemas['ChunkDataset'];
type Method = Settings['method'];

export function ChunksTab({ projectId }: { projectId: string }) {
  const state = useRequest(
    async (signal) => {
      const [overview, datasets] = await Promise.all([
        loadOverview(projectId, signal),
        unwrap(
          engine.GET('/api/v1/curation/chunks/datasets', {
            params: { query: { project_id: projectId } },
            signal,
          }),
        ),
      ]);
      return { overview, datasets };
    },
    [projectId],
  );
  return (
    <Load state={state} loadingLabel="Loading the chunks">
      {({ overview, datasets }) => (
        <InUse
          projectId={projectId}
          overview={overview}
          datasets={datasets}
          reload={state.status === 'ready' ? state.reload : () => undefined}
        />
      )}
    </Load>
  );
}

function InUse(props: {
  projectId: string;
  overview: Overview;
  datasets: Dataset[];
  reload: () => void;
}) {
  const { projectId, overview, datasets, reload } = props;
  const [round, setRound] = useState(0);
  const [edits, setEdits] = useState(0);
  // The list keeps its place while a person changes chunks in it. The other cards start again.
  const refreshAround = useCallback(() => {
    reload();
    setEdits((now) => now + 1);
  }, [reload]);
  const refresh = useCallback(() => {
    refreshAround();
    setRound((now) => now + 1);
  }, [refreshAround]);
  const { run, active, problem, start, tell } = useRun(overview.run, refresh);
  const { current, changes_by_hand, changes_to_solve } = overview;
  const usable = overview.documents + overview.to_cut;
  const changes = changes_by_hand + changes_to_solve;

  return (
    <div className="nx-stack">
      <Card
        title="Chunks"
        actions={
          current && (
            <Button
              variant={overview.to_cut > 0 ? 'primary' : 'secondary'}
              icon="refresh"
              busy={active}
              onClick={() =>
                void start(() =>
                  unwrap(
                    engine.POST('/api/v1/curation/chunks/runs/repeat', {
                      body: { project_id: projectId },
                    }),
                  ),
                )
              }
            >
              Bring up to date
            </Button>
          )
        }
      >
        <RunNotice
          run={run}
          problem={problem}
          label="Cutting documents"
          onTell={(what) => void tell(what)}
        />
        {current ? (
          <>
            <KeyValueList
              items={[
                { label: 'Chunks in use', value: formatNumber(overview.chunks) },
                { label: 'Documents', value: formatNumber(overview.documents) },
                {
                  label: `Set ${formatNumber(current.number)}`,
                  value: settingsText(current.settings),
                },
                { label: 'Cut on', value: formatDateTime(current.finished_at) },
              ]}
            />
            {overview.older.length > 0 && (
              <p className="nx-hint">
                {`${plural(overview.older.length, 'older set stays', 'older sets stay')} readable for existing datasets.`}
              </p>
            )}
          </>
        ) : (
          <EmptyState
            title={usable > 0 ? 'No document was cut yet' : 'No document can be cut yet'}
            action={
              usable === 0 && (
                <Link to={pathTo('?tab=categories', projectId)}>Sort the documents</Link>
              )
            }
          >
            {usable > 0
              ? 'Choose how to cut, look at the preview, and then cut all documents.'
              : 'Only documents with a category become chunks.'}
          </EmptyState>
        )}
        <Differences overview={overview} />
      </Card>
      {usable > 0 && (
        <HowToCut
          key={JSON.stringify(overview.settings)}
          projectId={projectId}
          overview={overview}
          running={active}
          start={start}
        />
      )}
      {current && current.sizes.chunks > 0 && (
        <Card title="Size of the chunks">
          <Chart
            chart={sizeChart}
            data={{
              sizes: current.sizes,
              size: current.settings.size,
              name: `Chunk set ${formatNumber(current.number)}`,
              set: { projectId, id: current.id, finishedAt: current.finished_at },
            }}
          />
        </Card>
      )}
      {datasets.length > 0 && <Datasets datasets={datasets} />}
      {changes > 0 && (
        <ChangesByHand
          key={`changes ${edits}`}
          projectId={projectId}
          made={changes_by_hand}
          toSolve={changes_to_solve}
          onChanged={refresh}
        />
      )}
      {current && (
        <PairsToCheck key={`pairs ${edits}`} projectId={projectId} quiet={changes === 0} />
      )}
      {current && (
        <ChunkList key={`list ${round}`} projectId={projectId} onChanged={refreshAround} />
      )}
    </div>
  );
}

/** What is not in use, and why. */
function Differences({ overview }: { overview: Overview }) {
  const { to_cut, out_of_date, left_out, no_headings, changes_to_solve, current } = overview;
  const list = (rows: Overview['left_out']) =>
    rows.map((row) => `${row.title}: ${formatNumber(row.count)}`).join('. ');
  return (
    <>
      {current && (to_cut > 0 || out_of_date.length > 0) && (
        <Notice
          tone="warn"
          title={
            to_cut > 0
              ? `${plural(to_cut, 'document is', 'documents are')} new or changed, and not in use yet.`
              : 'Some documents left the chunks in use.'
          }
        >
          {out_of_date.length > 0 &&
            `${list(out_of_date)}. Their old chunks are not used any more.`}
        </Notice>
      )}
      {left_out.length > 0 && (
        <Notice tone="info" title="Some documents give no chunks.">
          {`${list(left_out)}.`}
        </Notice>
      )}
      {changes_to_solve > 0 && (
        <Notice
          tone="warn"
          title={`${plural(changes_to_solve, 'change by hand does', 'changes by hand do')} not fit the text of today.`}
        >
          Decide about them under “Changes by hand”.
        </Notice>
      )}
      {no_headings > 0 && (
        <Notice
          tone="info"
          title={`${plural(no_headings, 'document has', 'documents have')} no headings, so the app cut by size there.`}
        />
      )}
    </>
  );
}

function HowToCut(props: {
  projectId: string;
  overview: Overview;
  running: boolean;
  start: (begin: () => Promise<Run>) => Promise<void>;
}) {
  const { projectId, overview, running, start } = props;
  const [method, setMethod] = useState<Method>(overview.settings.method);
  const [size, setSize] = useState(String(overview.settings.size));
  const [overlap, setOverlap] = useState(String(overview.settings.overlap));
  const [preview, setPreview] = useState<{ settings: Settings; data: Preview } | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const tokens = parseNumber(size);
  const repeat = parseNumber(overlap);
  const { smallest_size: least, largest_size: most } = overview;
  const wrongSize =
    tokens === null || !Number.isInteger(tokens) || tokens < least || tokens > most
      ? `Type a whole number from ${formatNumber(least)} to ${formatNumber(most)}.`
      : null;
  const largest = Math.floor((tokens ?? 0) / 2);
  const wrongOverlap =
    repeat === null || !Number.isInteger(repeat) || repeat < 0
      ? 'Type a whole number, or 0 for no overlap.'
      : !wrongSize && repeat > largest
        ? `Choose at most ${formatNumber(largest)}. Above half of the size, most of each chunk would be a repeat.`
        : null;
  const settings: Settings | null =
    wrongSize || wrongOverlap || tokens === null || repeat === null
      ? null
      : { method, size: tokens, overlap: repeat, smallest: null };
  const same = JSON.stringify(preview?.settings) === JSON.stringify(settings);

  async function show(chosen: Settings, documentId: string | null) {
    setBusy(true);
    setProblem(null);
    try {
      const data = await unwrap(
        engine.POST('/api/v1/curation/chunks/preview', {
          body: { project_id: projectId, settings: chosen, document_id: documentId },
        }),
      );
      setPreview({ settings: chosen, data });
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card title="How to cut">
      {overview.no_original > 0 && (
        <Notice
          tone="warn"
          title={`${plural(overview.no_original, 'document has', 'documents have')} no original any more.`}
        >
          They keep the chunks that they have now. When you cut in another way, they give none.
        </Notice>
      )}
      <RadioField<Method>
        label="Method"
        value={method}
        onChange={setMethod}
        options={[
          {
            value: 'headings',
            label: 'By heading',
            hint: 'One chunk for each section. Longer sections are cut at a sentence.',
          },
          {
            value: 'window',
            label: 'By size',
            hint: 'Chunks of about the same size, cut at a sentence.',
          },
        ]}
      />
      <div className="cur-two">
        <NumberField
          label="Largest size"
          unit="tokens"
          hint="About three quarters of a word each in English. The app estimates them."
          value={size}
          onChange={setSize}
          error={wrongSize}
        />
        <NumberField
          label="Overlap"
          unit="tokens"
          hint="How much of the chunk before is repeated, in whole sentences where they fit."
          value={overlap}
          onChange={setOverlap}
          error={wrongOverlap}
        />
      </div>
      {problem && <ErrorState problem={problem} compact />}
      <div className="cur-put">
        <Button
          variant={preview && same ? 'secondary' : 'primary'}
          icon="search"
          busy={busy}
          blockedReason={settings ? null : 'Correct the numbers first.'}
          onClick={() => settings && void show(settings, null)}
        >
          Show a preview
        </Button>
        <Button
          variant={preview && same ? 'primary' : 'secondary'}
          icon="play"
          busy={running}
          blockedReason={settings ? null : 'Correct the numbers first.'}
          onClick={() =>
            settings &&
            void start(() =>
              unwrap(
                engine.POST('/api/v1/curation/chunks/runs', {
                  body: { project_id: projectId, settings },
                }),
              ),
            )
          }
        >
          Cut all documents
        </Button>
      </div>
      {preview && (
        <PreviewResult
          preview={preview.data}
          settings={preview.settings}
          outdated={!same}
          onChoose={(id) => void show(preview.settings, id)}
        />
      )}
    </Card>
  );
}

function PreviewResult(props: {
  preview: Preview;
  settings: Settings;
  outdated: boolean;
  onChoose: (documentId: string) => void;
}) {
  const { preview, settings, outdated, onChoose } = props;
  const shown = preview.documents.find((row) => row.id === preview.shown_document_id);
  if (!shown) {
    return <EmptyState title="These documents have no text to cut" />;
  }
  return (
    <section className="nx-stack" aria-label="Preview">
      <h3>{`Preview: ${settingsText(settings)}`}</h3>
      {outdated && (
        <Notice tone="warn" title="You changed the settings since this preview.">
          Show the preview again to see what they do.
        </Notice>
      )}
      <Chart
        chart={sizeChart}
        data={{ sizes: preview.sizes, size: settings.size, name: 'Preview', preview }}
      />
      <SelectField
        label="Document"
        value={shown.id}
        onChange={onChoose}
        options={preview.documents.map((row) => ({
          value: row.id,
          label: `${row.name} (${plural(row.sizes.length, 'chunk', 'chunks')})`,
        }))}
      />
      {shown.fell_back_to_window && (
        <Notice tone="info" title="This document has no headings, so it is cut by size." />
      )}
      <ol className="cur-plain" aria-label="Chunks of this document">
        {preview.chunks.map((chunk) => (
          <li key={chunk.id} className="cur-copy">
            <div className="cur-copy-head">
              <strong>{`Chunk ${formatNumber(chunk.ordinal + 1)}`}</strong>
              <span className="cur-type">
                {`${plural(chunk.token_count, 'token', 'tokens')}, ${pagesText(chunk)}, ${headingText(chunk)}`}
              </span>
            </div>
            <p className="cur-text">
              <ChunkText chunk={chunk} />
            </p>
            <ChunkFlags chunk={chunk} />
          </li>
        ))}
      </ol>
      {shown.sizes.length > preview.chunks.length && (
        <p className="nx-hint">
          {`${formatNumber(shown.sizes.length - preview.chunks.length)} more chunks of this document are not shown.`}
        </p>
      )}
    </section>
  );
}

function Datasets({ datasets }: { datasets: Dataset[] }) {
  const columns: Array<Column<Dataset>> = [
    {
      id: 'name',
      header: 'Dataset',
      cell: (row) => row.name,
      sortValue: (row) => row.name,
      minWidth: 12,
      grow: 2,
    },
    {
      id: 'chunks',
      header: 'Chunks',
      cell: (row) => formatNumber(row.chunks),
      sortValue: (row) => row.chunks,
      align: 'end',
      minWidth: 6,
    },
    {
      id: 'state',
      header: 'State',
      cell: (row) =>
        row.out_of_date.length === 0 ? (
          <StatusLabel tone="good">Up to date</StatusLabel>
        ) : (
          <StatusLabel tone="warn">Out of date</StatusLabel>
        ),
      sortValue: (row) => row.out_of_date.length,
      minWidth: 9,
    },
    {
      id: 'why',
      header: 'Why',
      cell: (row) =>
        row.out_of_date
          .map((reason) => `${reason.title}: ${plural(reason.count, 'chunk', 'chunks')}`)
          .join('. ') || 'Nothing changed',
      minWidth: 16,
      grow: 4,
    },
  ];
  return (
    <Card title="Datasets made from these documents">
      <DataTable
        label="Datasets"
        columns={columns}
        rows={datasets}
        rowId={(row) => row.dataset_version_id}
        layout="fit"
      />
    </Card>
  );
}
