import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  EmptyState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  plural,
  useRequest,
} from '@nexgile/ui';
import { useCallback, useState } from 'react';
import { engine } from '../../../app/engine';
import { RunNotice } from '../RunNotice';
import { useRun } from '../requests';
import { ConnectDialog } from './ConnectDialog';
import { Families } from './Families';
import { loadOverview, type Overview } from './words';

/** Which documents a newer version has replaced. Nothing is retired before its owner says so. */
export function VersionsTab({ projectId }: { projectId: string }) {
  const state = useRequest((signal) => loadOverview(projectId, signal), [projectId]);
  return (
    <Load state={state} loadingLabel="Loading the old versions">
      {(overview) => (
        <Found
          projectId={projectId}
          overview={overview}
          reload={state.status === 'ready' ? state.reload : () => undefined}
        />
      )}
    </Load>
  );
}

function Found(props: { projectId: string; overview: Overview; reload: () => void }) {
  const { projectId, overview, reload } = props;
  const [round, setRound] = useState(0);
  const [connecting, setConnecting] = useState(false);
  const refresh = useCallback(() => {
    reload();
    setRound((now) => now + 1);
  }, [reload]);
  const { run, active, problem, start, tell } = useRun(overview.run, refresh);
  const { report } = overview;
  const left = report === null ? 0 : report.held + report.not_readable;

  return (
    <div className="nx-stack">
      <Card
        title="Old versions"
        actions={
          <>
            <Button onClick={() => setConnecting(true)}>Connect two documents</Button>
            <Button
              variant={report === null || overview.not_read > 0 ? 'primary' : 'secondary'}
              icon="search"
              busy={active}
              onClick={() =>
                void start(() =>
                  unwrap(
                    engine.POST('/api/v1/curation/versions/runs', {
                      body: { project_id: projectId },
                    }),
                  ),
                )
              }
            >
              {report === null ? 'Look for old versions' : 'Look again'}
            </Button>
          </>
        }
      >
        <RunNotice
          run={run}
          problem={problem}
          label="Reading dates, areas and version numbers"
          onTell={(what) => void tell(what)}
        />
        {report === null ? (
          <EmptyState title="Nobody has looked for old versions yet">
            The app reads from when and where each document applies. Looking retires nothing.
          </EmptyState>
        ) : (
          <>
            <KeyValueList
              items={[
                { label: 'Documents read', value: formatNumber(report.documents) },
                { label: 'Last look', value: formatDateTime(report.finished_at) },
                { label: 'Replaced, to confirm', value: formatNumber(overview.to_confirm) },
                { label: 'Questions', value: formatNumber(overview.to_answer) },
                { label: 'Retired', value: formatNumber(overview.retired) },
                { label: 'Retire later', value: formatNumber(overview.retire_later) },
              ]}
            />
            {overview.not_read > 0 && (
              <Notice
                tone="warn"
                title={`${plural(overview.not_read, 'document is', 'documents are')} new or changed since the last look.`}
              >
                Look again, so that the app knows them too.
              </Notice>
            )}
            {left > 0 && (
              <Notice
                tone="info"
                title={`${plural(left, 'document was', 'documents were')} left out.`}
              >
                {`${formatNumber(report.held)} on hold because of personal data, ${formatNumber(report.not_readable)} without text.`}
              </Notice>
            )}
          </>
        )}
      </Card>
      {overview.datasets.length > 0 && <Datasets overview={overview} />}
      {(report !== null || overview.families > 0) && (
        <Families
          key={round}
          projectId={projectId}
          first={overview.to_confirm + overview.to_answer > 0 ? 'open' : 'all'}
          onChanged={reload}
        />
      )}
      <ConnectDialog
        open={connecting}
        projectId={projectId}
        onClose={() => setConnecting(false)}
        onDone={() => {
          setConnecting(false);
          refresh();
        }}
      />
    </div>
  );
}

function Datasets({ overview }: { overview: Overview }) {
  return (
    <Card title="Datasets with retired documents">
      <p>
        These were made while the old version was in use. They stay as they are. Make a new version
        of the dataset to leave the old rules out.
      </p>
      <ul className="cur-plain">
        {overview.datasets.map((row) => (
          <li key={row.dataset_version_id}>
            <strong>{row.name}</strong>
            {`: ${plural(row.chunks, 'passage', 'passages')} from ${row.documents.join(', ')}`}
          </li>
        ))}
      </ul>
    </Card>
  );
}
