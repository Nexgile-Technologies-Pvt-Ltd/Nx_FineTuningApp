/** Make rows from the list of what the model refuses, and let a teacher write more like them. */
import { unwrap } from '@nexgile/api-client';
import { announce, Button, EmptyState, Load, Notice, NumberField, parseNumber } from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { type Mix, type RefusalPreview, useMix, type Version } from './api';
import { Estimate } from './Estimate';
import { added } from './labels';
import { type ChosenModel, ModelField } from './ModelField';
import { TryAndStart } from './TryAndStart';

function PreviewTopics({ preview }: { preview: RefusalPreview }) {
  return (
    <ul className="ds-trail" aria-label="What the model would refuse">
      {preview.topics.map((it) => (
        <li key={it.topic} className="nx-stack">
          <strong dir="auto">{it.topic}</strong>
          {it.failure && <Notice tone="bad">{it.failure}</Notice>}
          <ul className="ds-points">
            {it.messages.map((message) => (
              <li key={message} dir="auto">
                {message}
              </li>
            ))}
          </ul>
          <p className="ds-text ds-quote" dir="auto">
            {it.answer}
          </p>
        </li>
      ))}
    </ul>
  );
}

function Settings(props: {
  version: Version;
  mix: Mix;
  onStarted: () => void;
  onAdded: () => void;
}) {
  const { version, mix } = props;
  const [model, setModel] = useState<ChosenModel | null>(null);
  const [each, setEach] = useState('20');
  const [preview, setPreview] = useState<RefusalPreview | null>(null);
  const [result, setResult] = useState<string | null>(null);
  const most = parseNumber(each);
  const eachError =
    most === null || !Number.isInteger(most) || most < 1 || most > 1000
      ? 'Enter a whole number from 1 to 1,000.'
      : null;
  const wrong =
    model && model.allowed !== true ? 'The licence gate has not allowed this teacher.' : eachError;
  const request = {
    params: { path: { version_id: version.id } },
    body: { model_id: model?.id ?? null, per_topic: most ?? 0 },
  };
  return (
    <div className="nx-stack">
      <Notice tone="info">
        A few refusals are enough. When a model sees too many, it also refuses normal questions, so
        at most {mix.plan.settings.most_refusals}% of all rows may be refusals. You can change this
        on “Categories”.
      </Notice>
      <ModelField
        label="Teacher"
        hint="The model that writes more messages like your examples. The answers are always the ones from your list."
        purpose="teacher"
        projectId={version.project_id}
        lineId={version.line_id}
        none="No teacher, only my examples"
        value={model}
        onChange={(next) => {
          if (next?.id !== model?.id) setPreview(null);
          setModel(next);
        }}
      />
      <NumberField
        label="Rows for each entry of the list, at most"
        value={each}
        error={eachError}
        onChange={(value) => {
          setEach(value);
          setPreview(null);
        }}
      />
      {result && <Notice tone="good">{result}</Notice>}
      <TryAndStart
        wrong={wrong}
        tryLabel="Show a preview"
        tryIt={() => {
          setResult(null);
          return unwrap(
            engine.POST('/api/v1/datasets/versions/{version_id}/refusals/preview', request),
          );
        }}
        startLabel="Add refusals"
        start={async () => {
          const done = await unwrap(
            engine.POST('/api/v1/datasets/versions/{version_id}/refusals', request),
          );
          const said = [added(done.added), done.run && 'The teacher writes more now.']
            .filter(Boolean)
            .join(' ');
          setResult(said);
          announce(said);
          if (done.run) props.onStarted();
          if (done.added > 0) props.onAdded();
        }}
        tried={preview !== null}
        onTried={setPreview}
      />
      {preview && (
        <section className="nx-stack" aria-label="Preview of the refusals">
          {preview.estimate ? (
            <Estimate
              estimate={preview.estimate}
              steps={{ title: 'Requests to the teacher', one: 'request', many: 'requests' }}
              warnings={preview.warnings}
            />
          ) : (
            preview.warnings.map((warning) => (
              <Notice key={warning} tone="warn">
                {warning}
              </Notice>
            ))
          )}
          <p>Your examples give {preview.examples === 1 ? '1 row' : `${preview.examples} rows`}.</p>
          <PreviewTopics preview={preview} />
        </section>
      )}
    </div>
  );
}

export function RefusalsForm(props: {
  version: Version;
  onStarted: () => void;
  onAdded: () => void;
  onShowMix: () => void;
}) {
  const mix = useMix(props.version);
  return (
    <Load
      state={mix}
      loadingLabel="Loading your list"
      isEmpty={(found) => found.plan.settings.refusals.length === 0}
      whenEmpty={
        <EmptyState
          title="Your list of refusals is empty"
          action={<Button onClick={props.onShowMix}>Write the list</Button>}
        >
          Say first what the model should refuse, and with which words.
        </EmptyState>
      }
    >
      {(found) => (
        <Settings
          version={props.version}
          mix={found}
          onStarted={props.onStarted}
          onAdded={props.onAdded}
        />
      )}
    </Load>
  );
}
