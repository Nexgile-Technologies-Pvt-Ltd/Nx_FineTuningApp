/** Let a teacher model write questions and answers from passages: settings, preview, start. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  CheckboxField,
  EmptyState,
  ErrorState,
  formatDuration,
  formatMoney,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  parseNumber,
  plural,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { engine } from '../../app/engine';
import {
  type PairSettings,
  type PassageGroup,
  type Preview,
  type QuestionKind,
  useAction,
  type Version,
} from './api';
import { messageText, QUESTION_KINDS } from './labels';
import { type ChosenModel, ModelField } from './ModelField';

/** What a few calls say about the whole run. */
export function Estimate({ preview }: { preview: Preview }) {
  const counted = preview.pairs_expected !== null;
  return (
    <>
      <KeyValueList
        items={[
          { label: 'Passages', value: formatNumber(preview.passages_in_all) },
          { label: 'Rows, about', value: formatNumber(preview.pairs_expected) },
          { label: 'Tokens to the model, about', value: formatNumber(preview.input_tokens) },
          { label: 'Tokens from the model, about', value: formatNumber(preview.output_tokens) },
          {
            label: 'Cost, about',
            value: formatMoney(preview.cost_micros, preview.currency ?? 'USD'),
          },
          { label: 'Time, at most about', value: formatDuration(preview.seconds) },
        ]}
      />
      <p>
        {counted
          ? 'Counted up from the passages below. Longer passages cost more, so the end can differ.'
          : 'No passage worked, so there is nothing to count from.'}
      </p>
      {preview.warnings.map((warning) => (
        <Notice key={warning} tone="warn">
          {warning}
        </Notice>
      ))}
    </>
  );
}

export function PreviewPassages({ preview }: { preview: Preview }) {
  return (
    <ol className="ds-trail" aria-label="Passages of the preview">
      {preview.passages.map((passage) => (
        <li key={passage.chunk_id} className="nx-stack">
          <strong>{[passage.document_name, passage.heading].filter(Boolean).join(', ')}</strong>
          <blockquote>
            <p className="ds-text" dir="auto">
              {passage.text}
            </p>
          </blockquote>
          {passage.failure && <Notice tone="bad">{passage.failure}</Notice>}
          {!passage.failure && passage.pairs.length === 0 && (
            <p>No question. The passage holds too little for one, and that is fine.</p>
          )}
          {passage.pairs.length > 0 && (
            <dl className="ds-pairs">
              {passage.pairs.map((messages) => (
                <div key={messages.map(messageText).join('\n')}>
                  <dt dir="auto">{messages[0] && messageText(messages[0])}</dt>
                  <dd dir="auto">{messages[1] && messageText(messages[1])}</dd>
                </div>
              ))}
            </dl>
          )}
        </li>
      ))}
    </ol>
  );
}

const KINDS = Object.keys(QUESTION_KINDS) as QuestionKind[];
const NO_CATEGORY = '';

function Settings(props: {
  version: Version;
  groups: readonly PassageGroup[];
  onStarted: () => void;
}) {
  const { version, groups, onStarted } = props;
  const [model, setModel] = useState<ChosenModel | null>(null);
  const [kinds, setKinds] = useState<ReadonlySet<QuestionKind>>(new Set(KINDS));
  const [perPassage, setPerPassage] = useState('3');
  const [categories, setCategories] = useState<ReadonlySet<string>>(new Set());
  const [skipUsed, setSkipUsed] = useState(true);
  const [preview, setPreview] = useState<Preview | null>(null);
  const action = useAction();

  const count = parseNumber(perPassage);
  const countError =
    count === null || !Number.isInteger(count) || count < 1 || count > 10
      ? 'Enter a whole number from 1 to 10.'
      : null;
  const named = groups.filter((group) => group.category_id !== null);
  const wrong = !model
    ? 'Choose a teacher first.'
    : model.allowed !== true
      ? 'The licence gate has not allowed this teacher.'
      : kinds.size === 0
        ? 'Choose at least one kind of question.'
        : countError;

  // A preview speaks for the settings that it was made with, and for no others.
  const change = <T,>(set: (value: T) => void) => {
    return (value: T) => {
      set(value);
      setPreview(null);
    };
  };
  const toggle = <T,>(old: ReadonlySet<T>, item: T, on: boolean): ReadonlySet<T> => {
    const next = new Set(old);
    if (on) next.add(item);
    else next.delete(item);
    return next;
  };
  const body = (): PairSettings => ({
    model_id: model?.id ?? '',
    kinds: KINDS.filter((kind) => kinds.has(kind)),
    per_passage: count ?? 3,
    category_ids: [...categories],
    document_ids: [],
    skip_used: skipUsed,
  });
  const path = { params: { path: { version_id: version.id } } };

  return (
    <div className="nx-stack">
      <ModelField
        label="Teacher"
        hint="The model that writes the questions and answers. Its terms have to allow this."
        purpose="teacher"
        projectId={version.project_id}
        lineId={version.line_id}
        value={model}
        onChange={(next) => {
          if (next?.id !== model?.id) setPreview(null);
          setModel(next);
        }}
      />
      <fieldset className="nx-field nx-fieldset">
        <legend className="nx-label">Kinds of questions</legend>
        <div className="ds-choices">
          {KINDS.map((kind) => (
            <CheckboxField
              key={kind}
              label={QUESTION_KINDS[kind]}
              checked={kinds.has(kind)}
              onChange={(on) => change(setKinds)(toggle(kinds, kind, on))}
            />
          ))}
        </div>
      </fieldset>
      {named.length > 0 && (
        <fieldset className="nx-field nx-fieldset">
          <legend className="nx-label">Categories</legend>
          <div className="nx-hint">Choose none to use all passages.</div>
          <div className="ds-choices">
            {named.map((group) => {
              const id = group.category_id ?? NO_CATEGORY;
              return (
                <CheckboxField
                  key={id}
                  label={`${group.name ?? id} (${plural(group.without_rows, 'passage', 'passages')} without rows)`}
                  checked={categories.has(id)}
                  onChange={(on) => change(setCategories)(toggle(categories, id, on))}
                />
              );
            })}
          </div>
        </fieldset>
      )}
      <NumberField
        label="Questions for each passage, at most"
        hint="A short passage gives fewer, or none."
        value={perPassage}
        error={countError}
        onChange={change(setPerPassage)}
      />
      <CheckboxField
        label="Leave out passages that already have a row in this draft"
        checked={skipUsed}
        onChange={change(setSkipUsed)}
      />
      {action.problem && <ErrorState problem={action.problem} compact />}
      <div className="nx-row">
        <Button
          busy={action.busy}
          blockedReason={wrong}
          onClick={() =>
            void action.run(async () => {
              setPreview(
                await unwrap(
                  engine.POST('/api/v1/datasets/versions/{version_id}/pairs/preview', {
                    ...path,
                    body: body(),
                  }),
                ),
              );
              announce('The preview is ready.');
            })
          }
        >
          Try five passages
        </Button>
        <Button
          variant="primary"
          busy={action.busy}
          blockedReason={wrong ?? (preview ? null : 'Try five passages first, to see the cost.')}
          onClick={() =>
            void action.run(async () => {
              await unwrap(
                engine.POST('/api/v1/datasets/versions/{version_id}/pairs', {
                  ...path,
                  body: body(),
                }),
              );
              setPreview(null);
              announce('The run has started.');
              onStarted();
            })
          }
        >
          {preview
            ? `Write rows for ${plural(preview.passages_in_all, 'passage', 'passages')}`
            : 'Write rows'}
        </Button>
      </div>
      {preview && (
        <section className="nx-stack" aria-label="Preview">
          <Estimate preview={preview} />
          <PreviewPassages preview={preview} />
        </section>
      )}
    </div>
  );
}

export function PairsForm({ version, onStarted }: { version: Version; onStarted: () => void }) {
  const groups = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}/passages', {
          params: { path: { version_id: version.id } },
          signal,
        }),
      ),
    [version.id],
  );
  const reload = groups.status === 'ready' ? groups.reload : null;
  const rows = useRef(version.row_count);
  useEffect(() => {
    // After a run, count again without closing the form.
    if (rows.current === version.row_count) return;
    rows.current = version.row_count;
    reload?.();
  }, [version.row_count, reload]);
  return (
    <Load
      state={groups}
      loadingLabel="Counting the passages"
      isEmpty={(found) => found.length === 0}
      whenEmpty={
        <EmptyState title="No passages yet">
          Add documents to this project and cut them into passages first.
        </EmptyState>
      }
    >
      {(found) => <Settings version={version} groups={found} onStarted={onStarted} />}
    </Load>
  );
}
