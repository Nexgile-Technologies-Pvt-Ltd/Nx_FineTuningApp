/** The active policy, its versions, and the one button to return (RTR-1, RTR-4). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  DataTable,
  ErrorState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  type Problem,
  SidePanel,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { ComparisonView } from './ComparisonView';
import { HardCaseWarnings } from './HardCasesScreen';
import { PolicyParts } from './PolicyParts';
import { EMPTY_POLICY, type Overview, type VersionView } from './policy';
import { projectOf, RouterFrame, useEvery } from './RouterFrame';
import { TestField } from './TestField';

export function PolicyScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [compared, setCompared] = useState<VersionView | null>(null);
  const policy = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/policy', { signal })),
    [],
  );
  const versions = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/policy/versions', { signal })),
    [],
  );
  // Another window can change the policy.
  useEvery(10, policy.status === 'ready' && !busy ? policy.reload : null);
  const openDraft = () =>
    navigate(`/router/policy/draft${projectId ? `?project=${encodeURIComponent(projectId)}` : ''}`);

  async function run(action: () => Promise<unknown>, then?: () => void) {
    setBusy(true);
    setProblem(null);
    try {
      await action();
      policy.reload();
      versions.reload();
      then?.();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  const returnTo = (to: VersionView) =>
    run(() =>
      unwrap(
        engine.POST('/api/v1/router/policy/return', {
          body: { version_id: to.version.id, reason: '' },
        }),
      ),
    );
  const change = ({ active, draft }: Overview) => {
    if (draft) return openDraft();
    // From a damaged version nobody can go on, so the draft begins empty then.
    const body = {
      policy: active.version.policy ?? EMPTY_POLICY,
      revision: null,
    };
    return run(() => unwrap(engine.PUT('/api/v1/router/policy/draft', { body })), openDraft);
  };

  return (
    <RouterFrame active="/router/policy" projectId={projectId}>
      {problem && <ErrorState problem={problem} compact />}
      <Load state={policy} loadingLabel="Loading the policy">
        {(overview) => {
          const { version: active, words } = overview.active;
          const { previous, traffic } = overview;
          return (
            <>
              <Card
                title={`Active policy: version ${active.number}`}
                actions={
                  <>
                    {previous && (
                      <Button busy={busy} onClick={() => returnTo(previous)}>
                        Return to version {previous.version.number}
                      </Button>
                    )}
                    <Button variant="primary" busy={busy} onClick={() => change(overview)}>
                      {overview.draft ? 'Go on with the draft' : 'Change the policy'}
                    </Button>
                  </>
                }
              >
                <KeyValueList
                  items={[
                    {
                      label: 'Active since',
                      value: active.activated_at ? formatDateTime(active.activated_at) : '',
                    },
                    { label: 'By', value: active.activated_by },
                    { label: 'Reason', value: active.activation_reason },
                    { label: 'Requests since then', value: formatNumber(traffic.requests) },
                    {
                      label: 'With a task that the policy does not know',
                      value: formatNumber(traffic.unknown_task),
                    },
                    { label: 'Without any task', value: formatNumber(traffic.no_task) },
                  ]}
                />
                {traffic.unknown_task > 0 && (
                  <Notice tone="warn" title="Some agents name a task that is not in the policy.">
                    These requests went to the usual model of the agent. Compare the names in your
                    programs with the list of tasks.
                  </Notice>
                )}
              </Card>
              {active.policy && words ? (
                <>
                  {active.policy.hard_cases.length > 0 && <HardCaseWarnings />}
                  <PolicyParts policy={active.policy} words={words} />
                  <TestField policy={active.policy} />
                </>
              ) : (
                <Notice tone="bad" title="This policy was changed outside of the app.">
                  Nobody knows its hard limits any more, so the gateway refuses every request.
                  Return to another version, or change the policy.
                </Notice>
              )}
            </>
          );
        }}
      </Load>
      <Card title="Versions">
        <Load state={versions} loadingLabel="Loading the versions">
          {(list) => (
            <DataTable
              label="Versions of the policy"
              layout="fit"
              rows={list}
              rowId={(row) => row.version.id}
              columns={[
                {
                  id: 'number',
                  header: 'Version',
                  cell: (row) => formatNumber(row.version.number),
                },
                { id: 'reason', header: 'Reason', cell: (row) => row.version.reason, grow: 3 },
                { id: 'author', header: 'Author', cell: (row) => row.version.author },
                {
                  id: 'made',
                  header: 'Made on',
                  cell: (row) => formatDateTime(row.version.created_at),
                },
                {
                  id: 'state',
                  header: 'State',
                  minWidth: 14,
                  grow: 2,
                  cell: (row) => (
                    <VersionState
                      row={row}
                      busy={busy}
                      onCompare={() => setCompared(row)}
                      onReturn={() => returnTo(row)}
                    />
                  ),
                },
              ]}
            />
          )}
        </Load>
      </Card>
      <SidePanel
        open={compared !== null}
        title={`From the active version to version ${compared?.version.number ?? ''}`}
        onClose={() => setCompared(null)}
      >
        {compared && policy.status === 'ready' && (
          <Compared
            before={policy.data.active.version.id}
            after={compared.version.id}
            key={compared.version.id}
          />
        )}
      </SidePanel>
    </RouterFrame>
  );
}

function VersionState(props: {
  row: VersionView;
  busy: boolean;
  onCompare: () => void;
  onReturn: () => void;
}) {
  const { row, busy, onCompare, onReturn } = props;
  if (row.version.is_active) return <StatusLabel tone="good">Active</StatusLabel>;
  if (row.problem) return <StatusLabel tone="warn">{row.problem}</StatusLabel>;
  return (
    <span className="nx-card-actions">
      <Button size="small" aria-label={`Compare version ${row.version.number}`} onClick={onCompare}>
        Compare
      </Button>
      <Button
        size="small"
        busy={busy}
        aria-label={`Return to version ${row.version.number}, from the list`}
        onClick={onReturn}
      >
        Return
      </Button>
    </span>
  );
}

function Compared({ before, after }: { before: string; after: string }) {
  const comparison = useRequest(
    (signal) => {
      const query = { before, after };
      return unwrap(engine.GET('/api/v1/router/policy/compare', { params: { query }, signal }));
    },
    [before, after],
  );
  return (
    <Load state={comparison} loadingLabel="Comparing the versions">
      {(found) => <ComparisonView comparison={found} />}
    </Load>
  );
}
