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
  formatShare,
  Load,
  Notice,
  NumberField,
  PageHeader,
  parseNumber,
  plural,
  type Problem,
  SelectField,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../../app/engine';
import type { ScreenProps } from '../../../app/feature';
import { NoProject, pathTo, projectOf, Trail } from '../project';

type Sample = Schemas['PrivacySample'];
type Measurement = Schemas['PrivacyMeasurement'];
type Row = Schemas['RecallRow'];

export function SampleScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const state = useRequest(
    async (signal) => {
      const query = { project_id: projectId ?? '' };
      const [samples, measured] = await Promise.all([
        unwrap(
          engine.GET('/api/v1/curation/privacy/samples', {
            params: { query: { ...query, limit: 200 } },
            signal,
          }),
        ),
        unwrap(
          engine.GET('/api/v1/curation/privacy/measurements/latest', { params: { query }, signal }),
        ),
      ]);
      return { samples: samples.items, measured };
    },
    [projectId],
  );
  if (!projectId) return <NoProject />;
  const reload = state.status === 'ready' ? state.reload : () => undefined;
  return (
    <div className="nx-stack">
      <PageHeader title="Sample check" trail={<Trail projectId={projectId} />}>
        How much personal data do the rules miss in your own documents? Mark a few by hand, and the
        app compares.
      </PageHeader>
      <Load state={state} loadingLabel="Loading the samples">
        {({ samples, measured }) => (
          <>
            <Samples projectId={projectId} samples={samples} reload={reload} />
            <Result measured={measured} />
          </>
        )}
      </Load>
    </div>
  );
}

function Samples(props: { projectId: string; samples: Sample[]; reload: () => void }) {
  const { projectId, samples, reload } = props;
  const navigate = useNavigate();
  const [count, setCount] = useState('10');
  const [busy, setBusy] = useState<'draw' | 'measure' | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const finished = samples.filter((row) => row.finished_at !== null).length;
  const wanted = parseNumber(count);
  const wrong =
    wanted === null || !Number.isInteger(wanted) || wanted < 1 || wanted > 100
      ? 'Enter a whole number from 1 to 100.'
      : null;

  async function run(what: 'draw' | 'measure', work: () => Promise<unknown>) {
    setBusy(what);
    setProblem(null);
    try {
      await work();
      reload();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(null);
    }
  }

  const draw = () =>
    run('draw', () =>
      unwrap(
        engine.POST('/api/v1/curation/privacy/samples', {
          body: { project_id: projectId, count: wanted ?? 10 },
        }),
      ),
    );
  const measure = () =>
    run('measure', () =>
      unwrap(
        engine.POST('/api/v1/curation/privacy/measurements', { body: { project_id: projectId } }),
      ),
    );

  const columns: Array<Column<Sample>> = [
    { id: 'name', header: 'Document', cell: (row) => row.document_name, minWidth: 14, grow: 3 },
    { id: 'language', header: 'Language', cell: (row) => row.language.title },
    { id: 'marks', header: 'Marks', cell: (row) => formatNumber(row.mark_count), align: 'end' },
    {
      id: 'state',
      header: 'State',
      cell: (row) =>
        row.finished_at ? (
          <StatusLabel tone="good">Finished</StatusLabel>
        ) : (
          <StatusLabel tone="quiet">To mark</StatusLabel>
        ),
    },
  ];
  return (
    <Card title="Samples">
      <form
        className="cur-draw"
        onSubmit={(event) => {
          event.preventDefault();
          if (!wrong) void draw();
        }}
      >
        <NumberField
          label="How many documents"
          hint="They are chosen by chance. Long documents give one part of about a page and a half."
          value={count}
          onChange={setCount}
          error={wrong}
        />
        <Button type="submit" icon="add" busy={busy === 'draw'}>
          Choose documents
        </Button>
      </form>
      <DataTable
        label="Samples"
        columns={columns}
        rows={samples}
        rowId={(row) => row.id}
        onOpenRow={(row) => navigate(pathTo(`/privacy/sample/${row.id}`, projectId))}
        whenEmpty={
          <EmptyState title="No samples yet">
            Choose some documents, open each one, and mark every value in it.
          </EmptyState>
        }
      />
      {problem && <ErrorState problem={problem} compact />}
      {samples.length > 0 && (
        <div className="nx-form-buttons">
          <Button
            variant="primary"
            icon="play"
            busy={busy === 'measure'}
            blockedReason={finished === 0 ? 'Mark and finish at least one sample first.' : null}
            onClick={() => void measure()}
          >
            Compare the rules with your marks
          </Button>
        </div>
      )}
    </Card>
  );
}

function Result({ measured }: { measured: Measurement | null }) {
  const [language, setLanguage] = useState('all');
  if (!measured) {
    return (
      <Card title="Result">
        <EmptyState title="Not measured">
          Without a sample nobody knows how much is missed in your documents.
        </EmptyState>
      </Card>
    );
  }
  const languages = new Map(
    measured.results.flatMap((row) =>
      row.language ? [[row.language.code, row.language.title]] : [],
    ),
  );
  const rows = measured.results.filter((row) =>
    language === 'all' ? row.language === null : row.language?.code === language,
  );
  const columns: Array<Column<Row>> = [
    { id: 'title', header: 'Type', cell: (row) => row.title, minWidth: 14, grow: 2 },
    {
      id: 'recall',
      header: 'Found',
      cell: (row) =>
        row.recall === null
          ? 'not measured'
          : `${formatNumber(row.found)} of ${formatNumber(row.marked)} (${formatShare(row.recall)})`,
      minWidth: 11,
      grow: 2,
    },
    {
      id: 'range',
      header: 'Likely between',
      cell: (row) =>
        row.recall_low === null || row.recall_high === null
          ? 'not measured'
          : `${formatShare(row.recall_low)} and ${formatShare(row.recall_high)}`,
      minWidth: 11,
      grow: 2,
    },
    {
      id: 'false',
      header: 'False hits',
      cell: (row) => formatNumber(row.false_hits),
      align: 'end',
    },
  ];
  return (
    <Card title="Result">
      <p>
        {`Measured on ${formatDateTime(measured.created_at)} with ${plural(measured.samples, 'sample', 'samples')} and ${plural(measured.marks, 'marked value', 'marked values')}.`}
      </p>
      {measured.outdated && (
        <Notice tone="warn" title="The rules changed since then.">
          Compare again to see what the new rules find.
        </Notice>
      )}
      <SelectField
        label="Language"
        value={language}
        onChange={setLanguage}
        options={[
          { value: 'all', label: 'All languages together' },
          ...[...languages].map(([value, label]) => ({ value, label })),
        ]}
      />
      <DataTable
        label="Share of the marked values that the rules found"
        columns={columns}
        rows={rows}
        rowId={(row) => `${row.type}-${row.language?.code ?? 'all'}`}
        layout="fit"
      />
      <p className="nx-hint">
        A value counts as found only when all of it was found. “Likely between” is the 95% interval:
        few marks give a wide one. No tool finds all personal data.
      </p>
    </Card>
  );
}
