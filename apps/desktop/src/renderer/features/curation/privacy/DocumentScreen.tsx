import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  ConfirmDialog,
  ErrorState,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  type Problem,
  RadioField,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import type { ScreenProps } from '../../../app/feature';
import { NoProject, projectOf, Trail } from '../project';
import { WhatIsLost } from './OriginalsScreen';
import { type CheckedDocument, DocumentStatus, listOf } from './words';

type Segment = Schemas['TextSegment'];

function load(documentId: string, start: number, signal?: AbortSignal) {
  return unwrap(
    engine.GET('/api/v1/curation/privacy/documents/{document_id}', {
      params: { path: { document_id: documentId }, query: { start } },
      ...(signal ? { signal } : {}),
    }),
  );
}

/** One document with every find, for the person who decides about it. */
export function DocumentScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const documentId = props.params['id'] ?? '';
  const state = useRequest((signal) => load(documentId, 0, signal), [documentId]);
  if (!projectId) return <NoProject />;
  return (
    <Load state={state} loadingLabel="Loading the document">
      {(first) => (
        <Review
          projectId={projectId}
          first={first}
          reload={state.status === 'ready' ? state.reload : () => undefined}
        />
      )}
    </Load>
  );
}

function Review(props: {
  projectId: string;
  first: Schemas['CheckedDocumentText'];
  reload: () => void;
}) {
  const { projectId, first, reload } = props;
  const { document } = first;
  const [view, setView] = useState<'original' | 'redacted'>('original');
  const [more, setMore] = useState<{ segments: Segment[]; next: number | null } | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState<'release' | 'hold' | 'delete' | null>(null);
  const segments = [...first.segments, ...(more?.segments ?? [])];
  const next = more ? more.next : (first.next_start ?? null);

  async function loadMore() {
    if (next === null) return;
    setBusy(true);
    setProblem(null);
    try {
      const part = await load(document.document_id, next);
      setMore({
        segments: [...(more?.segments ?? []), ...part.segments],
        next: part.next_start ?? null,
      });
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  async function decide() {
    const path = { params: { path: { document_id: document.document_id } } };
    if (asking === 'release') {
      await unwrap(
        engine.POST('/api/v1/curation/privacy/documents/{document_id}/release', {
          ...path,
          body: { hold_reasons: document.hold_reasons },
        }),
      );
      announce('The document is released.');
    } else if (asking === 'delete') {
      await unwrap(
        engine.DELETE('/api/v1/curation/privacy/documents/{document_id}/original', path),
      );
      announce('The original is deleted.');
    } else {
      await unwrap(engine.POST('/api/v1/curation/privacy/documents/{document_id}/hold', path));
      announce('The document is kept out.');
    }
    reload();
  }

  return (
    <div className="nx-stack">
      <PageHeader
        title={document.name}
        trail={<Trail projectId={projectId}>Personal data and secrets</Trail>}
        actions={
          <>
            {!document.original_deleted && (
              <Button icon="trash" onClick={() => setAsking('delete')}>
                Delete the original
              </Button>
            )}
            {!document.kept_out_by_a_person && (
              <Button icon="stateOff" onClick={() => setAsking('hold')}>
                Keep it out of training
              </Button>
            )}
            {document.status === 'held' && (
              <Button variant="primary" icon="check" onClick={() => setAsking('release')}>
                Release the document
              </Button>
            )}
          </>
        }
      />
      <Card title="Result">
        <KeyValueList items={facts(document)} />
        {document.unchecked_languages.length > 0 && (
          <Notice
            tone="warn"
            title={`${listOf(document.unchecked_languages.map((row) => row.title))} is not supported.`}
          >
            Names, street addresses, dates of birth, identity numbers and passwords were not looked
            for in this language. Read the document yourself before you release it.
          </Notice>
        )}
      </Card>
      {document.original_deleted ? (
        <Notice tone="info" title="You deleted the original of this document.">
          Its text is gone. Chunks that were cut before stay in use.
        </Notice>
      ) : (
        <Card title="Text">
          <RadioField<'original' | 'redacted'>
            label="Show"
            inline
            value={view}
            onChange={setView}
            options={[
              { value: 'original', label: 'Original with the finds marked' },
              { value: 'redacted', label: 'What later steps see' },
            ]}
          />
          <FoundText segments={segments} view={view} />
          {problem && <ErrorState problem={problem} compact />}
          {next !== null && (
            <Button busy={busy} onClick={() => void loadMore()}>
              Show more of the text
            </Button>
          )}
        </Card>
      )}
      <ConfirmDialog
        open={asking === 'delete'}
        danger
        title={`Delete the original of “${document.name}” for good?`}
        confirmLabel="Delete it for good"
        onConfirm={decide}
        onClose={() => setAsking(null)}
      >
        <WhatIsLost />
      </ConfirmDialog>
      <ConfirmDialog
        open={asking === 'release' || asking === 'hold'}
        title={
          asking === 'release' ? `Release “${document.name}”?` : `Keep “${document.name}” out?`
        }
        confirmLabel={asking === 'release' ? 'Release the document' : 'Keep it out of training'}
        onConfirm={decide}
        onClose={() => setAsking(null)}
      >
        {asking === 'release' ? (
          <p>
            It goes on to the next steps. The values that were found stay redacted. A value that the
            rules missed goes on as well, so read the text first.
          </p>
        ) : (
          <p>
            This document and its later versions are not used for training. You can release it again
            at any time.
          </p>
        )}
      </ConfirmDialog>
    </div>
  );
}

function facts(document: CheckedDocument) {
  return [
    { label: 'State', value: <DocumentStatus document={document} /> },
    { label: 'Held because of', value: listOf(document.hold_reason_titles) || 'not on hold' },
    {
      label: 'Found',
      value: document.counts.map((row) => `${row.title}: ${row.values}`).join(', ') || 'nothing',
    },
    {
      label: 'Language',
      value: listOf(document.languages.map((row) => row.title)),
    },
  ];
}

/** A text with its finds. The type stands beside each value, so colour is never needed. */
export function FoundText(props: { segments: readonly Segment[]; view: 'original' | 'redacted' }) {
  return (
    <div className="cur-text" dir="auto">
      {props.segments.map((part, index) => {
        if (!part.type) return <span key={index}>{part.text}</span>;
        if (props.view === 'redacted') {
          return part.replacement ? (
            <mark key={index} className="cur-label">
              {part.replacement}
            </mark>
          ) : (
            <span key={index}>{part.text}</span>
          );
        }
        return (
          <mark key={index} className={part.replacement ? undefined : 'cur-kept'}>
            {part.text}
            <span className="cur-type">
              {' '}
              {part.title}
              {part.replacement ? '' : ', stays in the text'}
            </span>
          </mark>
        );
      })}
    </div>
  );
}
