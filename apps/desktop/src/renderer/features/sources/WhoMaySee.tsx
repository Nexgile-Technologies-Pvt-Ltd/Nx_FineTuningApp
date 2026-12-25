import { unwrap } from '@nexgile/api-client';
import {
  Button,
  formatDateTime,
  formatNumber,
  Load,
  Notice,
  SidePanel,
  StatusLabel,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { type Access, type Gate, granteeWords, narrowedAddress, originWords } from './sharing';
import './sources.css';

/** Everybody on a list, with where they got the access. */
export function WhoList({ gates }: { gates: readonly Gate[] }) {
  if (gates.some(({ count }) => count === 0)) return <p>Only the people of this project.</p>;
  return (
    <>
      {gates.length > 1 && <p>A person has to be on each of these lists.</p>}
      {gates.map((gate, index) => (
        // The lists have no other name than their place.
        <section key={index}>
          {gates.length > 1 && <h4>List {formatNumber(index + 1)}</h4>}
          <ul className="sources-who">
            {gate.grants.map((grant) => (
              <li key={grant.grantee.id}>
                <strong dir="auto">{grant.grantee.name}</strong>
                <span className="sources-passage-note">
                  {[granteeWords(grant.grantee), originWords(grant)].filter(Boolean).join('. ')}
                </span>
              </li>
            ))}
          </ul>
          {gate.count > gate.grants.length && (
            <p>And {formatNumber(gate.count - gate.grants.length)} more.</p>
          )}
        </section>
      ))}
    </>
  );
}

/** A label when it matters, and a button that opens the whole list. */
export function WhoMaySee({ documentId, projectId }: { documentId: string; projectId: string }) {
  const [open, setOpen] = useState(false);
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/documents/{document_id}/access', {
          params: { path: { document_id: documentId } },
          signal,
        }),
      ),
    [documentId],
  );
  const access = state.status === 'ready' ? state.data : null;
  return (
    <>
      {access?.state === 'unknown' && (
        <StatusLabel tone="warn">Not known who may see it</StatusLabel>
      )}
      {access?.narrowed_at && (
        <StatusLabel tone="warn">Fewer people may see it than before</StatusLabel>
      )}
      <Button size="small" onClick={() => setOpen(true)}>
        Who may see it
      </Button>
      <SidePanel open={open} title="Who may see it" onClose={() => setOpen(false)}>
        <Load state={state} loadingLabel="Loading who may see it">
          {(found) => <Details access={found} projectId={projectId} />}
        </Load>
      </SidePanel>
    </>
  );
}

function Details({ access, projectId }: { access: Access; projectId: string }) {
  return (
    <div className="nx-stack">
      {access.state === 'unknown' ? (
        <Notice
          tone="warn"
          title="Nobody knows who may see this document. It counts as restricted."
        >
          {access.note} Nobody but the people of this project may use what is made from it. You can
          enter it on the page of its source.
        </Notice>
      ) : (
        <WhoList gates={access.gates} />
      )}
      {access.narrowed_at && (
        <Notice
          tone="warn"
          title={`Since ${formatDateTime(access.narrowed_at)}, fewer people may see it than before.`}
          action={<Link to={narrowedAddress(projectId)}>Show who, and what was made from it</Link>}
        >
          What was made from it before may show them something that they may not see any more.
        </Notice>
      )}
      <p className="sources-passage-note">
        {access.state === 'by_hand'
          ? 'The source does not tell it. A person entered it for all of its documents.'
          : access.checked_at && `The source said this on ${formatDateTime(access.checked_at)}.`}
      </p>
    </div>
  );
}
