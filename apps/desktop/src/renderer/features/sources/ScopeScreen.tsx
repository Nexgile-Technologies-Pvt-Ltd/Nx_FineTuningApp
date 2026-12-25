import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  Dialog,
  EmptyState,
  ErrorState,
  Form,
  formatBytes,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  LoadingState,
  Notice,
  PageHeader,
  plural,
  type Problem,
  TextAreaField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useCallback, useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { changeSource, startSync } from './requests';
import { SyncProblem } from './SyncProblem';

type Source = Schemas['SourceInfo'];
type Preview = Schemas['PreviewInfo'];
type Count = Schemas['PreviewCount'];
type Rules = Required<Schemas['RulesModel']>;

const LOOK_EVERY_MS = 1000;
/** A pause in typing. Then the rules are counted. */
const TYPING_MS = 300;
const NO_RULES: Rules = { include: [], exclude: [], media_types: [] };

/** What a source brings in, and the rules that decide it (SRC-4). */
export function ScopeScreen({ params }: ScreenProps) {
  const sourceId = params['sourceId'] ?? '';
  const state = useRequest(
    async (signal) => {
      const path = { params: { path: { source_id: sourceId } }, signal };
      const [source, preview] = await Promise.all([
        unwrap(engine.GET('/api/v1/sources/connections/{source_id}', path)),
        unwrap(engine.GET('/api/v1/sources/connections/{source_id}/preview', path)),
      ]);
      return { source, preview };
    },
    [sourceId],
  );
  const reloadNow = state.status === 'loading' ? undefined : state.reload;
  const reload = useCallback(() => reloadNow?.(), [reloadNow]);
  return (
    <Load state={state} loadingLabel="Loading the source">
      {({ source, preview }) => (
        <div className="nx-stack">
          <PageHeader
            title={`Files of “${source.name}”`}
            trail={
              <Link to={`/sources/connections/${source.id}?project=${source.project_id}`}>
                {source.name}
              </Link>
            }
          >
            What comes in from this source. Nothing is stored before you start a sync.
          </PageHeader>
          <Look source={source} preview={preview ?? null} reload={reload} />
        </div>
      )}
    </Load>
  );
}

/** Starts a look when there was none, and follows it to its end. */
function Look(props: { source: Source; preview: Preview | null; reload: () => void }) {
  const { source, preview, reload } = props;
  const [problem, setProblem] = useState<Problem | null>(null);
  const asked = useRef(false);

  const look = useCallback(async () => {
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/sources/connections/{source_id}/preview', {
          params: { path: { source_id: source.id } },
        }),
      );
      reload();
    } catch (error) {
      setProblem(toProblem(error));
    }
  }, [source.id, reload]);

  useEffect(() => {
    if (preview || asked.current) return;
    asked.current = true;
    void look();
  }, [preview, look]);

  const waits = preview?.state === 'running';
  useEffect(() => {
    if (!waits) return undefined;
    const timer = setInterval(reload, LOOK_EVERY_MS);
    return () => clearInterval(timer);
  }, [waits, reload]);

  if (problem) return <ErrorState problem={problem} onRetry={() => void look()} />;
  if (!preview || waits) {
    const found = preview?.found ?? 0;
    return (
      <LoadingState
        label={
          found > 0
            ? `Looking at the source: ${plural(found, 'file', 'files')} so far`
            : 'Looking at the source'
        }
        {...(preview ? { since: Date.parse(preview.started_at) } : {})}
      />
    );
  }
  const again = (
    <Button icon="refresh" onClick={() => void look()}>
      Look again
    </Button>
  );
  if (preview.state === 'failed') {
    return (
      <Notice tone="bad" title={preview.error ?? 'The look did not work.'} action={again}>
        {preview.error_next_step}
      </Notice>
    );
  }
  if (!preview.count) {
    return (
      <EmptyState title="The look at the source was stopped" action={again}>
        Look again to see how many files there are.
      </EmptyState>
    );
  }
  return <Choice key={preview.id} source={source} preview={preview} again={again} />;
}

function lines(text: string): string[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean);
}

function Choice(props: { source: Source; preview: Preview; again: ReactNode }) {
  const { source, preview, again } = props;
  const navigate = useNavigate();
  const isFirst = source.last_sync === null;
  const [question, setQuestion] = useState<Problem | null>(null);
  const [gate, setGate] = useState<Problem | null>(null);
  // Without any rule, so that a type that is left out can be chosen again.
  const all = useCount(source.id, NO_RULES).count;
  const form = useForm({
    initial: {
      include: source.rules.include?.join('\n') ?? '',
      exclude: source.rules.exclude?.join('\n') ?? '',
      types: source.rules.media_types ?? [],
    },
    onSubmit: () => save(),
  });
  const rules: Rules = {
    include: lines(form.values.include),
    exclude: lines(form.values.exclude),
    media_types: form.values.types,
  };
  const { count, problem } = useCount(source.id, rules);

  async function save(knownFiles?: Schemas['KnownFiles']) {
    try {
      await changeSource(source.id, { rules, ...(knownFiles ? { known_files: knownFiles } : {}) });
    } catch (error) {
      const refused = toProblem(error);
      if (refused.code !== 'sources.known_files_outside_rules') throw error;
      setQuestion(refused);
      return;
    }
    try {
      await startSync(source.id);
    } catch (error) {
      const refused = toProblem(error);
      if (refused.code !== 'registry.gate_open') throw error;
      setGate(refused);
      return;
    }
    void navigate(`/sources/connections/${source.id}?project=${source.project_id}`);
  }

  function chooseType(type: string, isWanted: boolean) {
    const every = all?.types.map(({ media_type }) => media_type) ?? [];
    const before = form.values.types.length > 0 ? form.values.types : every;
    const after = isWanted ? [...before, type] : before.filter((other) => other !== type);
    // An empty list means every type, also one that the source gets later.
    form.set('types', every.every((one) => after.includes(one)) ? [] : after);
  }

  const isWanted = (type: string) =>
    form.values.types.length === 0 || form.values.types.includes(type);
  return (
    <>
      <Card title="What comes in" actions={again}>
        <div className="nx-stack" aria-live="polite" aria-busy={count === null}>
          {problem && <ErrorState problem={problem} compact />}
          <Numbers count={count ?? preview.count ?? null} />
          <p className="nx-hint">
            Counted from the list of {formatDateTime(preview.started_at)}, which has{' '}
            {plural(preview.found, 'file', 'files')}.
          </p>
        </div>
      </Card>
      <Card title="Choose the files">
        <Form form={form} submitLabel={isFirst ? 'Start the first sync' : 'Save and sync'}>
          {all && all.types.length > 0 && (
            <fieldset className="nx-fieldset">
              <legend className="nx-label">Types</legend>
              {all.types.map((type) => (
                <CheckboxField
                  key={type.media_type}
                  label={`${type.label}: ${plural(type.files, 'file', 'files')}, ${formatBytes(type.size_bytes)}`}
                  checked={isWanted(type.media_type)}
                  onChange={(wanted) => chooseType(type.media_type, wanted)}
                />
              ))}
            </fieldset>
          )}
          <TextAreaField
            label="Read only these files"
            hint="One pattern on each line, for example *.pdf or Contracts/**. Leave it empty to read everything."
            optional
            rows={3}
            spellCheck={false}
            {...form.field('include')}
          />
          <TextAreaField
            label="Leave these files out"
            hint="One pattern on each line, for example Drafts/** or *.tmp. This counts more than the list above."
            optional
            rows={3}
            spellCheck={false}
            {...form.field('exclude')}
          />
          {gate && <SyncProblem problem={gate} />}
        </Form>
      </Card>
      <KnownFiles
        problem={question}
        onClose={() => setQuestion(null)}
        onAnswer={(answer) => save(answer)}
      />
    </>
  );
}

/** Asks again a moment after each change. An older answer never replaces a newer one. */
function useCount(sourceId: string, rules: Rules) {
  const [count, setCount] = useState<Count | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const body = JSON.stringify(rules);
  useEffect(() => {
    const controller = new AbortController();
    const timer = setTimeout(() => {
      unwrap(
        engine.POST('/api/v1/sources/connections/{source_id}/preview/count', {
          params: { path: { source_id: sourceId } },
          body: JSON.parse(body) as Rules,
          signal: controller.signal,
        }),
      ).then(
        (found) => {
          if (controller.signal.aborted) return;
          setProblem(null);
          setCount(found);
        },
        (error: unknown) => {
          if (!controller.signal.aborted) setProblem(toProblem(error));
        },
      );
    }, TYPING_MS);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [sourceId, body]);
  return { count, problem };
}

function Numbers({ count }: { count: Count | null }) {
  if (!count) return <LoadingState label="Counting the files" />;
  const unknown = count.files_without_size;
  return (
    <>
      <KeyValueList
        items={[
          { label: 'Files', value: formatNumber(count.files) },
          {
            label: 'Size',
            value: `${formatBytes(count.size_bytes)}${unknown > 0 ? `, and ${plural(unknown, 'file', 'files')} of unknown size` : ''}`,
          },
          { label: 'Scans and pictures', value: scanWords(count) },
          ...(count.archives > 0
            ? [
                {
                  label: 'Archives',
                  value: `${formatNumber(count.archives)}. The files in them are counted by the sync.`,
                },
              ]
            : []),
          {
            label: 'Left out by your choice',
            value:
              count.left_out > 0
                ? `${formatNumber(count.left_out)}, for example ${count.left_out_examples[0]}`
                : 'None',
          },
        ]}
      />
      {count.files === 0 && (
        <Notice tone="warn" title="No file comes in with these rules.">
          Remove a rule, or choose another type.
        </Notice>
      )}
      {count.skipped.length > 0 && (
        <Notice
          tone="warn"
          title={`The app will skip ${formatNumber(
            count.skipped.reduce((sum, { files }) => sum + files, 0),
          )} of these files.`}
        >
          <ul>
            {count.skipped.map((reason) => (
              <li key={reason.code}>
                {formatNumber(reason.files)}: {reason.message} {reason.next_step}
              </li>
            ))}
          </ul>
        </Notice>
      )}
    </>
  );
}

function scanWords({ scans, pdfs_opened: opened }: Count): string {
  if (scans === null) return 'Not known. No PDF file could be opened to look.';
  if (scans === 0) return 'None seen';
  const about = opened > 0 ? 'About ' : '';
  const how = opened > 0 ? `, estimated from ${plural(opened, 'PDF file', 'PDF files')}` : '';
  return `${about}${formatNumber(scans)}${how}. Reading them takes longer.`;
}

/** The rules leave out files that are documents already. Only the user knows what that means. */
function KnownFiles(props: {
  problem: Problem | null;
  onClose: () => void;
  onAnswer: (answer: Schemas['KnownFiles']) => Promise<void>;
}) {
  const { problem, onClose, onAnswer } = props;
  const [busy, setBusy] = useState<Schemas['KnownFiles'] | null>(null);
  const [failed, setFailed] = useState<Problem | null>(null);

  async function answer(choice: Schemas['KnownFiles']) {
    setBusy(choice);
    setFailed(null);
    try {
      await onAnswer(choice);
      onClose();
    } catch (error) {
      setFailed(toProblem(error));
    } finally {
      setBusy(null);
    }
  }

  return (
    <Dialog
      open={problem !== null}
      title="What happens to documents that are here already?"
      onClose={onClose}
      footer={
        <>
          <Button busy={busy === 'keep'} onClick={() => void answer('keep')}>
            Keep them as they are
          </Button>
          <Button
            variant="primary"
            busy={busy === 'exclude'}
            onClick={() => void answer('exclude')}
          >
            Stop using them
          </Button>
        </>
      }
    >
      <div className="nx-stack">
        <p>{problem?.detail}</p>
        <p>
          If you keep them, they stay in use and are not brought up to date any more. If you stop
          using them, no new dataset gets them. Pairs that were made from them stay, and can still
          open their source.
        </p>
        {failed && <ErrorState problem={failed} compact />}
      </div>
    </Dialog>
  );
}
