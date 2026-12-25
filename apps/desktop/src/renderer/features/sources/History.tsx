import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  formatDateTime,
  formatNumber,
  Load,
  LoadingState,
  ErrorState,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { ChangeWords } from './EarlierCorrections';
import { howWords, type Kind } from './review';

type Decision = Schemas['Decision'];

const WORDS: Record<Kind, string> = {
  accept: 'Accepted',
  correct: 'Corrected',
  read_again: 'Read again',
  exclude: 'Left out',
  include: 'Taken back',
  send_back: 'Sent back to be checked',
};

/** What people decided about a document. Shows nothing when there is no decision yet. */
export function History({ documentId, change }: { documentId: string; change: unknown }) {
  const state = useRequest(
    async (signal) => {
      const [decisions, languages] = await Promise.all([
        unwrap(
          engine.GET('/api/v1/sources/documents/{document_id}/decisions', {
            params: { path: { document_id: documentId } },
            signal,
          }),
        ),
        unwrap(engine.GET('/api/v1/sources/languages', { signal })),
      ]);
      return { decisions, names: new Map(languages.map(({ code, name }) => [code, name])) };
    },
    [documentId, change],
  );
  if (state.status === 'ready' && state.data.decisions.length === 0) return null;
  return (
    <Card title="Decisions about this document">
      <Load state={state} loadingLabel="Loading the decisions">
        {({ decisions, names }) => (
          <ol className="sources-passages">
            {decisions.map((decision) => (
              <li key={decision.id} className="nx-stack sources-change">
                <p>
                  <strong>{WORDS[decision.kind]}</strong> by {decision.made_by},{' '}
                  {formatDateTime(decision.made_at)}
                  {decision.new_version > 0 && `, version ${formatNumber(decision.new_version)}`}
                </p>
                {decision.about && <p>Before: {decision.about}</p>}
                {decision.reason && <p dir="auto">Reason: {decision.reason}</p>}
                {decision.how && <p>{howWords(decision.how, names)}</p>}
                {decision.outcome && <p>Result: {decision.outcome}</p>}
                {decision.kind === 'correct' && (
                  <Changes documentId={documentId} decision={decision} />
                )}
              </li>
            ))}
          </ol>
        )}
      </Load>
    </Card>
  );
}

function Changes({ documentId, decision }: { documentId: string; decision: Decision }) {
  const [isOpen, setOpen] = useState(false);
  return (
    <>
      <div>
        <Button size="small" aria-expanded={isOpen} onClick={() => setOpen(!isOpen)}>
          {isOpen ? 'Hide the old and new words' : 'Show the old and new words'}
        </Button>
      </div>
      {isOpen && <ChangeList documentId={documentId} decisionId={decision.id} />}
    </>
  );
}

function ChangeList(props: { documentId: string; decisionId: string }) {
  const { documentId, decisionId } = props;
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/documents/{document_id}/decisions/{decision_id}/changes', {
          params: { path: { document_id: documentId, decision_id: decisionId } },
          signal,
        }),
      ),
    [documentId, decisionId],
  );
  if (state.status === 'loading') return <LoadingState label="Loading the words" />;
  if (state.status === 'error') return <ErrorState problem={state.problem} compact />;
  if (state.status !== 'ready') return null;
  return (
    <ul className="sources-passages">
      {state.data.map((change, index) => (
        <li key={index}>
          <p className="sources-passage-note">Page {formatNumber(change.page)}</p>
          <ChangeWords change={change} />
        </li>
      ))}
    </ul>
  );
}
