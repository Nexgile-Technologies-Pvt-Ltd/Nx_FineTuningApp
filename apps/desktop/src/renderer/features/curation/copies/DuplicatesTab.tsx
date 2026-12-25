import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  CheckboxField,
  ConfirmDialog,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  plural,
  type Problem,
  SelectField,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useCallback, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { pathTo } from '../project';
import { RunNotice } from '../RunNotice';
import { useRun } from '../requests';
import { Groups } from './Groups';
import { type Limits, likeness, loadOverview, type Overview } from './words';

type Lost = Schemas['LostDocument'];
type Step = Schemas['DuplicateStep'];

const copies = (count: number) => plural(count, 'copy', 'copies');

export function DuplicatesTab({ projectId }: { projectId: string }) {
  const state = useRequest(
    async (signal) => {
      const query = { params: { query: { project_id: projectId } }, signal };
      const [overview, lost, steps] = await Promise.all([
        loadOverview(projectId, signal),
        unwrap(engine.GET('/api/v1/curation/duplicates/lost', query)),
        unwrap(engine.GET('/api/v1/curation/duplicates/steps', query)),
      ]);
      return { overview, lost, steps };
    },
    [projectId],
  );
  return (
    <Load state={state} loadingLabel="Loading the duplicates">
      {(data) => (
        <Found
          projectId={projectId}
          {...data}
          reload={state.status === 'ready' ? state.reload : () => undefined}
        />
      )}
    </Load>
  );
}

function Found(props: {
  projectId: string;
  overview: Overview;
  lost: Lost[];
  steps: Step[];
  reload: () => void;
}) {
  const { projectId, overview, lost, steps, reload } = props;
  const [round, setRound] = useState(0);
  const refresh = useCallback(() => {
    reload();
    setRound((now) => now + 1);
  }, [reload]);
  const { run, problem, start, stop } = useRun(overview.run, refresh);
  const { report } = overview;

  return (
    <div className="nx-stack">
      <Card
        title="Duplicates"
        actions={
          <>
            <Link to={pathTo('/duplicates/templates', projectId)}>Template parts</Link>
            <Button
              variant={report === null ? 'primary' : 'secondary'}
              icon="search"
              busy={run?.state === 'running'}
              onClick={() =>
                void start(() =>
                  unwrap(
                    engine.POST('/api/v1/curation/duplicates/runs', {
                      body: { project_id: projectId },
                    }),
                  ),
                )
              }
            >
              {report === null ? 'Look for duplicates' : 'Look again'}
            </Button>
          </>
        }
      >
        <RunNotice
          run={run}
          problem={problem}
          label="Comparing documents"
          onStop={() => void stop()}
        />
        {report === null ? (
          <EmptyState title="Nobody has looked for duplicates yet">
            The app compares the text, the word groups and the meaning. Looking removes nothing.
          </EmptyState>
        ) : (
          <>
            <KeyValueList
              items={[
                { label: 'Documents compared', value: formatNumber(report.documents) },
                { label: 'Groups', value: formatNumber(overview.groups) },
                { label: 'Suggested for removal', value: formatNumber(overview.suggested) },
                { label: 'To compare by a person', value: formatNumber(overview.look) },
                { label: 'Removed', value: formatNumber(overview.removed) },
              ]}
            />
            <Reported report={report} />
            {lost.map((row) => (
              <LostKept
                key={row.kept_document_id}
                row={row}
                projectId={projectId}
                onDone={refresh}
              />
            ))}
            <RemoveAll projectId={projectId} overview={overview} onDone={refresh} />
          </>
        )}
      </Card>
      {report !== null && (
        <>
          <LimitsCard
            key={JSON.stringify(overview.limits)}
            projectId={projectId}
            overview={overview}
            onSaved={refresh}
          />
          <Groups
            key={round}
            projectId={projectId}
            first={overview.suggested + overview.look > 0 ? 'open' : 'all'}
            onChanged={reload}
          />
        </>
      )}
      {steps.length > 0 && <Steps projectId={projectId} steps={steps} onDone={refresh} />}
    </div>
  );
}

function Reported({ report }: { report: NonNullable<Overview['report']> }) {
  const left = report.held + report.not_readable;
  return (
    <>
      {report.outdated && (
        <Notice tone="warn" title="These groups are from before a change.">
          The rules for personal data, the languages or the template parts changed. Look again.
        </Notice>
      )}
      {report.meaning === null && (
        <Notice tone="warn" title={`The meaning was skipped. ${report.meaning_skipped ?? ''}`}>
          {`Equal texts and near copies were compared. ${report.meaning_next_step ?? ''}`}
        </Notice>
      )}
      {left > 0 && (
        <Notice tone="info" title={`${plural(left, 'document was', 'documents were')} left out.`}>
          {`${formatNumber(report.held)} on hold because of personal data, ${formatNumber(report.not_readable)} without text.`}
        </Notice>
      )}
    </>
  );
}

function RemoveAll(props: { projectId: string; overview: Overview; onDone: () => void }) {
  const { projectId, overview, onDone } = props;
  const [asking, setAsking] = useState(false);
  if (overview.suggested === 0) return null;
  return (
    <div>
      <Button variant="primary" onClick={() => setAsking(true)}>
        {`Remove ${copies(overview.suggested)}`}
      </Button>
      <ConfirmDialog
        open={asking}
        title={`Remove ${copies(overview.suggested)}?`}
        confirmLabel="Remove"
        onClose={() => setAsking(false)}
        onConfirm={async () => {
          const done = await unwrap(
            engine.POST('/api/v1/curation/duplicates/removals', {
              body: { project_id: projectId, state: overview.state },
            }),
          );
          announce(`${copies(done.documents)} removed.`);
          onDone();
        }}
      >
        <p>
          They are not used for training any more. One document of each group stays, and the files
          themselves are not touched. You can undo this at any time.
        </p>
        {overview.look > 0 && (
          <p>{`${plural(overview.look, 'document', 'documents')} that a person has to compare first will stay.`}</p>
        )}
      </ConfirmDialog>
    </div>
  );
}

function LostKept(props: { row: Lost; projectId: string; onDone: () => void }) {
  const { row, projectId, onDone } = props;
  const [problem, setProblem] = useState<Problem | null>(null);
  async function bringBack() {
    try {
      await unwrap(
        engine.POST('/api/v1/curation/duplicates/keep', {
          body: { project_id: projectId, document_id: row.suggested_id },
        }),
      );
      announce(`${row.suggested_name} is back.`);
      onDone();
    } catch (error) {
      setProblem(toProblem(error));
    }
  }
  return (
    <Notice
      tone="warn"
      title={`The document that you kept for ${copies(row.removed_documents)} is gone from its source.`}
      action={<Button onClick={() => void bringBack()}>{`Keep “${row.suggested_name}”`}</Button>}
    >
      Nothing of this group is used now. Keep another one instead.
      {problem && <ErrorState problem={problem} compact />}
    </Notice>
  );
}

const near = (row: Schemas['DuplicateEffect']) => ({
  value: String(row.limit),
  label: `${likeness(row.limit)}: ${plural(row.groups, 'group', 'groups')}, ${copies(row.copies)}`,
});

/** Every choice says what it would find, before it is used. */
function LimitsCard(props: { projectId: string; overview: Overview; onSaved: () => void }) {
  const { projectId, overview, onSaved } = props;
  const [limits, setLimits] = useState<Limits>(overview.limits);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const changed = JSON.stringify(limits) !== JSON.stringify(overview.limits);
  const compared = overview.report?.meaning != null;

  function set(change: Partial<Limits>) {
    setLimits((now) => ({ ...now, ...change }));
  }

  async function save() {
    setBusy(true);
    setProblem(null);
    try {
      await unwrap(
        engine.PUT('/api/v1/curation/duplicates/limits', {
          body: { project_id: projectId, limits },
        }),
      );
      announce('The groups follow the new limits.');
      onSaved();
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(false);
    }
  }

  return (
    <Card title="Limits">
      <div className="cur-two">
        <SelectField
          label="Near copies from"
          hint="Share of word groups that two texts have in common. A copy is more than one document of a group."
          value={String(limits.near)}
          onChange={(value) => set({ near: Number(value) })}
          options={withNow(overview.near_effects.map(near), limits.near)}
        />
        {limits.use_meaning && (
          <SelectField
            label="Same meaning from"
            hint="Likeness of the content in other words. These are only shown, never suggested."
            value={String(limits.meaning)}
            onChange={(value) => set({ meaning: Number(value) })}
            options={withNow(compared ? overview.meaning_effects.map(near) : [], limits.meaning)}
          />
        )}
      </div>
      <CheckboxField
        label="Compare the meaning too"
        checked={limits.use_meaning}
        onChange={(use_meaning) => set({ use_meaning })}
      />
      {limits.use_meaning && (
        <CheckboxField
          label="Texts in two languages can be duplicates"
          hint="Look again after a change."
          checked={limits.across_languages}
          onChange={(across_languages) => set({ across_languages })}
        />
      )}
      {problem && <ErrorState problem={problem} compact />}
      <div>
        <Button
          variant="primary"
          busy={busy}
          blockedReason={changed ? null : 'Change a limit first.'}
          onClick={() => void save()}
        >
          Use these limits
        </Button>
      </div>
    </Card>
  );
}

function withNow(options: { value: string; label: string }[], now: number) {
  return options.some((row) => row.value === String(now))
    ? options
    : [{ value: String(now), label: likeness(now) }, ...options];
}

function Steps(props: { projectId: string; steps: Step[]; onDone: () => void }) {
  const { projectId, steps, onDone } = props;
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function undo(step: Step | null) {
    setBusy(step?.id ?? 'all');
    setProblem(null);
    try {
      const done = await unwrap(
        engine.POST('/api/v1/curation/duplicates/undo', {
          body: { project_id: projectId, step_id: step?.id ?? null },
        }),
      );
      announce(`${plural(done.documents, 'document is', 'documents are')} back.`);
      onDone();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(null);
    }
  }
  const open = steps.filter((step) => step.removed > 0);

  return (
    <Card
      title="Removals"
      actions={
        open.length > 1 && (
          <Button busy={busy === 'all'} onClick={() => void undo(null)}>
            Undo all
          </Button>
        )
      }
    >
      {problem && <ErrorState problem={problem} compact />}
      <ul className="cur-plain">
        {steps.map((step) => {
          const when = formatDateTime(step.created_at);
          return (
            <li key={step.id} className="cur-step">
              <span>
                {`${when}: ${copies(step.documents)} removed`}
                {step.removed === 0 && ', all back'}
                {step.removed > 0 &&
                  step.removed < step.documents &&
                  `, ${formatNumber(step.documents - step.removed)} back`}
              </span>
              {step.removed > 0 && (
                <Button size="small" busy={busy === step.id} onClick={() => void undo(step)}>
                  {`Undo ${when}`}
                </Button>
              )}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}
