/** Make up rows for thin categories, or questions that the documents do not answer. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  CheckboxField,
  EmptyState,
  formatNumber,
  Load,
  Notice,
  NumberField,
  parseNumber,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { type Mix, type Preview, useMix, type Version } from './api';
import { Estimate } from './Estimate';
import { type ChosenModel, ModelField } from './ModelField';
import { PreviewPassages } from './PreviewPassages';
import { TryAndStart } from './TryAndStart';

type What = 'made_up' | 'unanswered';

const TITLE: Record<What, string> = {
  made_up: 'Make up rows',
  unanswered: 'Write questions',
};

function Settings(props: { version: Version; what: What; mix: Mix; onStarted: () => void }) {
  const { version, what, mix, onStarted } = props;
  const [model, setModel] = useState<ChosenModel | null>(null);
  const [chosen, setChosen] = useState<ReadonlySet<string>>(new Set());
  const [count, setCount] = useState('20');
  const [preview, setPreview] = useState<Preview | null>(null);
  const names = mix.categories.flatMap((it) =>
    it.name !== null && it.training_passages > 0 && (what === 'unanswered' || it.missing > 0)
      ? [{ name: it.name, missing: it.missing }]
      : [],
  );
  const wanted = parseNumber(count);
  const countError =
    what === 'unanswered' && (wanted === null || !Number.isInteger(wanted) || wanted < 1)
      ? 'Enter a whole number of 1 or more.'
      : null;
  const wrong = !model
    ? 'Choose a teacher first.'
    : model.allowed !== true
      ? 'The licence gate has not allowed this teacher.'
      : countError;
  const path = { params: { path: { version_id: version.id } } };
  const body = { model_id: model?.id ?? '', categories: [...chosen] };
  const questions = { ...body, count: wanted ?? 0 };

  return (
    <div className="nx-stack">
      <Notice tone="info">
        {what === 'made_up'
          ? 'The rows come only from passages on the training side. They stay marked as made up in the table, in every export and in all counts.'
          : 'The check on “Checks” then looks for each question in all documents of the project. A question that a document answers is left out.'}
      </Notice>
      <ModelField
        label="Teacher"
        hint={
          what === 'made_up'
            ? 'The model that makes up who asks and why, and answers from your passages. Its terms have to allow this.'
            : 'The model that writes the questions. Its terms have to allow this.'
        }
        purpose="teacher"
        projectId={version.project_id}
        lineId={version.line_id}
        value={model}
        onChange={(next) => {
          if (next?.id !== model?.id) setPreview(null);
          setModel(next);
        }}
      />
      {names.length > 0 && (
        <fieldset className="nx-field nx-fieldset">
          <legend className="nx-label">Categories</legend>
          <div className="nx-hint">
            {what === 'made_up'
              ? 'Choose none to fill all that miss their goal.'
              : 'Choose none to ask about all of them.'}
          </div>
          <div className="ds-choices">
            {names.map(({ name, missing }) => (
              <CheckboxField
                key={name}
                label={what === 'made_up' ? `${name} (${formatNumber(missing)} missing)` : name}
                checked={chosen.has(name)}
                onChange={(on) => {
                  setChosen(
                    new Set(on ? [...chosen, name] : [...chosen].filter((it) => it !== name)),
                  );
                  setPreview(null);
                }}
              />
            ))}
          </div>
        </fieldset>
      )}
      {what === 'unanswered' && (
        <NumberField
          label="Questions, at most"
          hint={`At most ${mix.plan.settings.most_unanswered}% of all rows may be such questions. You can change this on “Categories”.`}
          value={count}
          error={countError}
          onChange={(value) => {
            setCount(value);
            setPreview(null);
          }}
        />
      )}
      <TryAndStart
        wrong={wrong}
        tryLabel="Try five passages"
        tryIt={() =>
          unwrap(
            what === 'made_up'
              ? engine.POST('/api/v1/datasets/versions/{version_id}/made-up/preview', {
                  ...path,
                  body,
                })
              : engine.POST('/api/v1/datasets/versions/{version_id}/unanswered/preview', {
                  ...path,
                  body: questions,
                }),
          )
        }
        startLabel={
          preview?.estimate.rows
            ? `${TITLE[what]}, about ${formatNumber(preview.estimate.rows)}`
            : TITLE[what]
        }
        start={async () => {
          await unwrap(
            what === 'made_up'
              ? engine.POST('/api/v1/datasets/versions/{version_id}/made-up', { ...path, body })
              : engine.POST('/api/v1/datasets/versions/{version_id}/unanswered', {
                  ...path,
                  body: questions,
                }),
          );
          announce('The run has started.');
          onStarted();
        }}
        tried={preview !== null}
        onTried={setPreview}
      />
      {preview && (
        <section className="nx-stack" aria-label="Preview">
          <Estimate
            estimate={preview.estimate}
            steps={{ title: 'Requests to the teacher', one: 'request', many: 'requests' }}
            warnings={preview.warnings}
          />
          <PreviewPassages preview={preview} />
        </section>
      )}
    </div>
  );
}

export function FillForm(props: {
  version: Version;
  what: What;
  onStarted: () => void;
  onShowMix: () => void;
}) {
  const { version, what, onShowMix } = props;
  const mix = useMix(version);
  const nothing = (found: Mix) =>
    !found.categories.some(
      (it) =>
        it.training_passages > 0 && (what === 'unanswered' || (it.name !== null && it.missing > 0)),
    );
  return (
    <Load
      state={mix}
      loadingLabel="Counting the rows of each category"
      isEmpty={nothing}
      whenEmpty={
        <EmptyState
          title={
            what === 'made_up' ? 'No category can be filled' : 'No passage on the training side'
          }
          action={<Button onClick={onShowMix}>Show the categories</Button>}
        >
          {what === 'made_up'
            ? 'Each category has reached its goal, or has no document that the rows could come from.'
            : 'Add documents to this project and cut them into passages first.'}
        </EmptyState>
      }
    >
      {(found) => (
        <Settings
          key={what}
          version={version}
          what={what}
          mix={found}
          onStarted={props.onStarted}
        />
      )}
    </Load>
  );
}
