/**
 * Publishes one version of this computer to a team server (DSK-14). The user first sees the list of what
 * would leave the computer. On a team server the same address shows where a version came from.
 */
import { Load, PageHeader, useRequest } from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { useLiveReload } from '../../app/live';
import { ChooseContent, ChoosePlace } from './Choose';
import { OriginCards } from './OriginCards';
import { loadVersion, loadWays, openServer, type Plan, type Version } from './requests';
import { Ways } from './Ways';

export function PublishScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const found = useRequest(
    async (signal) => {
      const [version, server] = await Promise.all([loadVersion(id, signal), openServer()]);
      return { version, isOnServer: server !== null };
    },
    [id],
  );
  return (
    <Load state={found} loadingLabel="Looking for the version">
      {({ version, isOnServer }) => (
        <div className="nx-stack">
          <PageHeader
            title={
              isOnServer
                ? `Where ${version.line_name}, ${version.name} came from`
                : `Publish ${version.line_name}, ${version.name}`
            }
            trail={<Link to={`/registry/versions/${id}`}>{version.name}</Link>}
          >
            {isOnServer
              ? 'What a desktop app sent along. It counts for nothing here: this server tests and approves the version itself.'
              : 'Your team server gets a copy as a candidate. It serves there only after the tests and the approval of the server. From then on, the copy on the server is the official one.'}
          </PageHeader>
          {isOnServer ? <OriginCards versionId={id} /> : <Publish version={version} />}
        </div>
      )}
    </Load>
  );
}

function Publish({ version }: { version: Version }) {
  const ways = useRequest((signal) => loadWays(version.id, signal), [version.id]);
  const [plan, setPlan] = useState<Plan>();
  useLiveReload(['jobs'], ways.reload);
  return (
    <>
      <Ways state={ways} onChange={ways.reload} />
      {plan ? (
        <ChoosePlace
          key={plan.export_id}
          plan={plan}
          onChange={() => setPlan(undefined)}
          onSent={() => {
            setPlan(undefined);
            ways.reload();
          }}
        />
      ) : (
        <ChooseContent versionId={version.id} onPlan={setPlan} />
      )}
    </>
  );
}
