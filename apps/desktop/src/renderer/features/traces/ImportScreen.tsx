import {
  Card,
  ErrorState,
  EmptyState,
  FileDrop,
  formatDateTime,
  formatNumber,
  JobStatusLabel,
  Load,
  LoadingState,
  PageHeader,
  plural,
  type Problem,
  SelectField,
  toProblem,
  useRequest,
  Button,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { ImportFields } from './ImportFields';
import { address, NoProject, projectOf } from './project';
import {
  cancelImport,
  type ImportFile,
  loadAgents,
  loadImports,
  type TraceImport,
} from './requests';
import { sendFile, systemChooser } from './upload';
import { LeftOutList } from './words';

const EVERY_MS = 1000;
const MOST_BYTES = 100_000_000;
const ENDINGS = ['.json', '.jsonl', '.ndjson', '.csv', '.gz', '.txt'];

/** Takes traces from a file that Langfuse, Braintrust or OpenTelemetry wrote. */
export function ImportScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  return projectId ? <Import projectId={projectId} /> : <NoProject />;
}

function Import({ projectId }: { projectId: string }) {
  const [file, setFile] = useState<ImportFile | null>(null);
  const imports = useRequest((signal) => loadImports(projectId, signal), [projectId]);
  const reload = imports.status === 'loading' ? undefined : imports.reload;
  return (
    <div className="nx-stack">
      <PageHeader
        title="Import traces"
        trail={<Link to={address('', projectId)}>Agent traces</Link>}
      >
        Take the requests of an agent from a file of Langfuse, Braintrust or OpenTelemetry. The app
        removes the personal data that it finds, and does not keep the file.
      </PageHeader>
      {file ? (
        <ImportFields
          key={file.id}
          file={file}
          onStarted={() => {
            setFile(null);
            reload?.();
          }}
          onCancel={() => {
            void cancelImport(file.id).catch(() => undefined); // it goes by itself after a while
            setFile(null);
          }}
        />
      ) : (
        <ChooseFile projectId={projectId} onFile={setFile} />
      )}
      <Card title="Earlier imports">
        <Load
          state={imports}
          loadingLabel="Loading the imports"
          isEmpty={(found) => found.length === 0}
          whenEmpty={<p>There is none yet.</p>}
        >
          {(found) => <Earlier imports={found} reload={reload} />}
        </Load>
      </Card>
    </div>
  );
}

function ChooseFile(props: { projectId: string; onFile: (file: ImportFile) => void }) {
  const { projectId, onFile } = props;
  const agents = useRequest((signal) => loadAgents(projectId, signal), [projectId]);
  const [agentId, setAgentId] = useState('');
  const [reading, setReading] = useState<number | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const chooser = systemChooser();

  async function take(send: () => Promise<ImportFile>) {
    setProblem(null);
    setReading(Date.now());
    try {
      onFile(await send());
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setReading(null);
    }
  }

  return (
    <Card title="Choose a file">
      <Load
        state={agents}
        loadingLabel="Loading the agents"
        isEmpty={(found) => found.agents.length === 0}
        whenEmpty={
          <EmptyState
            title="No agent yet"
            action={
              <Link to={`/router?project=${encodeURIComponent(projectId)}`}>Add an agent</Link>
            }
          >
            Traces belong to an agent. Add the one that the file is about first.
          </EmptyState>
        }
      >
        {(found) => {
          const only = found.agents.length === 1 ? found.agents[0]?.agent_id : undefined;
          const chosen = agentId || only || '';
          return reading !== null ? (
            <LoadingState label="Reading the file" since={reading} />
          ) : (
            <>
              <SelectField
                label="Agent"
                hint="The agent that these requests were sent to."
                placeholder="Choose an agent"
                value={chosen}
                onChange={setAgentId}
                options={found.agents.map((it) => ({ value: it.agent_id, label: it.agent_name }))}
              />
              <FileDrop
                label="File with traces"
                accept={ENDINGS}
                maxBytes={MOST_BYTES}
                multiple={false}
                blockedReason={chosen ? null : 'Choose the agent first.'}
                onFiles={([file]) => file && void take(() => sendFile(chosen, file))}
                {...(chooser
                  ? {
                      onChoose: () =>
                        void chooser(chosen).then((send) => (send ? take(send) : undefined)),
                    }
                  : {})}
              />
              {problem && <ErrorState problem={problem} compact />}
              <WhereFrom />
            </>
          );
        }}
      </Load>
    </Card>
  );
}

function WhereFrom() {
  return (
    <details>
      <summary>How to get such a file</summary>
      <ul>
        <li>
          Langfuse: use the export button above the table of observations and choose JSON or CSV, or
          take the files of the export to a storage in the format JSONL.
        </li>
        <li>
          Braintrust: export “Logs (spans)” to a storage as JSON Lines. The app reads the packed
          files with the ending .gz as well.
        </li>
        <li>
          OpenTelemetry: use the exporter of the collector that writes to a file, in the format
          JSON.
        </li>
      </ul>
    </details>
  );
}

const STATES = {
  choosing: 'queued',
  running: 'running',
  done: 'succeeded',
  failed: 'failed',
  cancelled: 'cancelled',
} as const;

function Earlier(props: { imports: readonly TraceImport[]; reload: (() => void) | undefined }) {
  const { imports, reload } = props;
  const busy = imports.some((it) => it.state === 'running');
  useEffect(() => {
    if (!busy || !reload) return undefined;
    const timer = setInterval(reload, EVERY_MS);
    return () => clearInterval(timer);
  }, [busy, reload]);
  return (
    <ul className="traces-imports">
      {imports.map((it) => (
        <li key={it.id}>
          <h3>
            {it.file_name} <JobStatusLabel state={STATES[it.state]} />
          </h3>
          <p>
            {plural(it.stored, 'trace', 'traces')} stored of {formatNumber(it.read)} read.
            {it.known > 0 && ` ${plural(it.known, 'was', 'were')} there already.`}
          </p>
          {it.problem && <p>{it.problem}</p>}
          <LeftOutList counts={it.left_out} />
          <p className="nx-hint">
            {it.layout}. By {it.made_by}, {formatDateTime(it.made_at)}
          </p>
          {it.state === 'running' && (
            <Button size="small" onClick={() => void cancelImport(it.id).then(reload)}>
              Stop the import
            </Button>
          )}
        </li>
      ))}
    </ul>
  );
}
