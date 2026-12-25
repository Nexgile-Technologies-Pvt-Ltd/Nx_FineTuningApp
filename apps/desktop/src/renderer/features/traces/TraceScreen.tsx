import {
  announce,
  Button,
  Card,
  ConfirmDialog,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  plural,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { address, NoProject, projectOf } from './project';
import { deleteTrace, loadTrace, type TraceDetails } from './requests';
import { NextInReview } from './NextInReview';
import { OpinionCard } from './OpinionCard';
import { SideCard } from './SideCard';
import { CONSENT, formatDay, formatSeconds, ORIGINS, Said, StateLabel } from './words';
import './traces.css';

export function TraceScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const traceId = props.params['traceId'] ?? '';
  const state = useRequest((signal) => loadTrace(traceId, signal), [traceId]);
  if (!projectId) return <NoProject />;
  return (
    <div className="nx-stack">
      <Load state={state} loadingLabel="Loading the trace">
        {(trace) => (
          <Trace
            key={trace.id}
            trace={trace}
            projectId={projectId}
            inReview={props.query.get('from') === 'review'}
          />
        )}
      </Load>
    </div>
  );
}

function Trace(props: { trace: TraceDetails; projectId: string; inReview: boolean }) {
  const { trace, projectId, inReview } = props;
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const removed = Object.entries(trace.redactions).filter(([, count]) => count > 0);
  return (
    <>
      <PageHeader
        title={`Trace of ${formatDateTime(trace.at)}`}
        trail={
          inReview ? (
            <Link to={address('/review', projectId)}>Review of answers</Link>
          ) : (
            <Link to={address('', projectId)}>Agent traces</Link>
          )
        }
        actions={
          <>
            <Button icon="trash" onClick={() => setOpen(true)}>
              Delete
            </Button>
            {inReview && <NextInReview trace={trace} projectId={projectId} />}
          </>
        }
      >
        One request of an agent, as it was stored.
      </PageHeader>
      {!trace.language_known && (
        <Notice tone="warn" title="The app was not sure about the language of this text">
          It may have missed personal data in it. Delete the trace when you find some.
        </Notice>
      )}
      <Card title="What was said">
        <ol className="traces-messages">
          {trace.messages.map((message, index) => (
            <Said key={`${index}-${message.role}`} message={message} />
          ))}
          {trace.full_answer && <Said message={trace.full_answer} />}
        </ol>
        {trace.state !== 'complete' && (
          <p>
            <StateLabel state={trace.state} />{' '}
            {trace.state === 'failed'
              ? 'This request got no answer.'
              : 'The answer ended before it was complete.'}
          </p>
        )}
      </Card>
      {trace.conversation.length > 1 && (
        <Card title={`${plural(trace.conversation.length, 'request', 'requests')} in this talk`}>
          <ol>
            {trace.conversation.map((it) => (
              <li key={it.id}>
                {it.id === trace.id ? (
                  <strong dir="auto">{it.question || 'No text'}</strong>
                ) : (
                  <Link dir="auto" to={address(`/items/${it.id}`, projectId)}>
                    {it.question || 'No text'}
                  </Link>
                )}
              </li>
            ))}
          </ol>
        </Card>
      )}
      <OpinionCard trace={trace} projectId={projectId} />
      <SideCard caseId={trace.case_id} projectId={projectId} />
      <Card title="About it">
        <KeyValueList
          items={[
            { label: 'State', value: <StateLabel state={trace.state} /> },
            { label: 'From', value: ORIGINS[trace.origin] },
            { label: 'Consent', value: CONSENT[trace.consent] },
            { label: 'Deleted on', value: formatDay(trace.keep_until) },
            {
              label: 'Where it may go',
              value: trace.local_only ? 'Only to models in your own systems' : 'To any model',
            },
            {
              label: 'Removed before it was stored',
              value:
                removed.length === 0
                  ? 'Nothing was found'
                  : removed
                      .map(([type, count]) => `${type.replaceAll('_', ' ')}: ${count}`)
                      .join(', '),
            },
            ...(trace.task ? [{ label: 'Task', value: trace.task }] : []),
            ...(trace.model ? [{ label: 'Model', value: trace.model }] : []),
            ...(trace.error_code
              ? [{ label: 'Error', value: <code>{trace.error_code}</code> }]
              : []),
            ...(trace.input_tokens !== null && trace.output_tokens !== null
              ? [
                  {
                    label: 'Tokens',
                    value: `${formatNumber(trace.input_tokens)} in, ${formatNumber(trace.output_tokens)} out`,
                  },
                ]
              : []),
            ...(trace.total_ms !== null
              ? [{ label: 'Time', value: formatSeconds(trace.total_ms) }]
              : []),
          ]}
        />
      </Card>
      <ConfirmDialog
        open={open}
        title="Delete this trace?"
        confirmLabel="Delete the trace"
        danger
        onClose={() => setOpen(false)}
        onConfirm={async () => {
          await deleteTrace(trace.id);
          announce('The trace was deleted.');
          navigate(address('', projectId));
        }}
      >
        It cannot be brought back.
      </ConfirmDialog>
    </>
  );
}
