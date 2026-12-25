/** What a run means for a release, on the page of the run. */
import { unwrap } from '@nexgile/api-client';
import { Card, Load, StatusLabel, useRequest } from '@nexgile/ui';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { GateLabel } from './release-words';
import { RuleTable } from './RuleTable';
import type { Run } from './run-words';

export function RunRelease({ run, isAboutTuning }: { run: Run; isAboutTuning: boolean }) {
  const version = run.subject.version_id;
  if (version) return <OfVersion run={run} versionId={version} />;
  // Safety or general skills of a model that nobody tuned here say nothing about a release.
  return isAboutTuning ? null : <OfModel run={run} />;
}

function OfVersion({ run, versionId }: { run: Run; versionId: string }) {
  const report = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/versions/{version_id}/gate', {
          params: { path: { version_id: versionId } },
          signal,
        }),
      ),
    [versionId, run.id],
  );
  return (
    <Card title="May this version be released?">
      <Load state={report} loadingLabel="Applying the rules">
        {({ gate }) => (
          <>
            <p>
              <GateLabel status={gate.status} />
            </p>
            <p dir="auto">{gate.summary}</p>
            {![gate.run_id, gate.safety_run_id, gate.general_run_id].includes(run.id) && (
              <p className="nx-hint">
                This run does not decide. It is older than another run, it used another version of
                the test set, or it had instructions of its own.
              </p>
            )}
            <p>
              <Link to={`/evaluation/versions/${versionId}`}>See every rule</Link>
            </p>
          </>
        )}
      </Load>
    </Card>
  );
}

function OfModel({ run }: { run: Run }) {
  const found = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/runs/{run_id}/assessment', {
          params: { path: { run_id: run.id } },
          signal,
        }),
      ),
    [run.id],
  );
  return (
    <Card title="Is this model good enough without tuning?">
      <Load state={found} loadingLabel="Applying the rules">
        {({ assessment, currency }) => (
          <>
            <p>
              {assessment.status === 'passed' ? (
                <StatusLabel tone="good">It meets the rules for a release</StatusLabel>
              ) : (
                <StatusLabel tone="bad">It does not meet the rules for a release</StatusLabel>
              )}
            </p>
            <p dir="auto">{assessment.summary}</p>
            {!assessment.is_current && (
              <p className="nx-hint">
                This run used another test set, or another version of it, than the one that decides
                now.
              </p>
            )}
            <details>
              <summary>Every rule</summary>
              <RuleTable rules={assessment.rules} currency={currency} />
            </details>
          </>
        )}
      </Load>
    </Card>
  );
}
