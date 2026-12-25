/** Change the policy. No request uses the draft before it is activated as a whole. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ConfirmDialog,
  Dialog,
  EmptyState,
  ErrorState,
  Form,
  formatDateTime,
  Load,
  Notice,
  type Problem,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { ComparisonView, Findings } from './ComparisonView';
import { useDecision } from './Decision';
import { type Editing, PartForm, titleOf } from './PolicyForms';
import { PolicyParts } from './PolicyParts';
import type { DraftView, Overview, Policy, Review } from './policy';
import { ReplayCard } from './ReplayCard';
import { projectOf, RouterFrame, useEvery } from './RouterFrame';
import { TestField } from './TestField';

export function DraftScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const navigate = useNavigate();
  const [discarding, setDiscarding] = useState(false);
  const policy = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/policy', { signal })),
    [],
  );
  // Somebody can change the active policy, or this draft, in another window.
  useEvery(5, policy.status === 'ready' ? policy.reload : null);
  const reload = () => {
    if (policy.status !== 'loading') policy.reload();
  };
  const back = () =>
    navigate(`/router/policy${projectId ? `?project=${encodeURIComponent(projectId)}` : ''}`);
  const actions = (
    <>
      <Button onClick={back}>Back to the active policy</Button>
      <Button variant="danger" onClick={() => setDiscarding(true)}>
        Discard the draft
      </Button>
    </>
  );
  return (
    <RouterFrame active="/router/policy" projectId={projectId} actions={actions}>
      <Load
        state={policy}
        loadingLabel="Loading the draft"
        isEmpty={(overview) => overview.draft === null}
        whenEmpty={
          <EmptyState title="There is no draft">
            It was activated or discarded. Go back to the active policy to begin a new one.
          </EmptyState>
        }
      >
        {(overview) =>
          overview.draft && (
            <DraftEditor
              overview={overview}
              draft={overview.draft}
              projectId={projectId}
              onChanged={reload}
              onActivated={back}
            />
          )
        }
      </Load>
      <ConfirmDialog
        open={discarding}
        title="Discard the draft?"
        confirmLabel="Discard the draft"
        danger
        onClose={() => setDiscarding(false)}
        onConfirm={async () => {
          await unwrap(engine.DELETE('/api/v1/router/policy/draft'));
          setDiscarding(false);
          back();
        }}
      >
        All changes in it are lost. The active policy stays as it is.
      </ConfirmDialog>
    </RouterFrame>
  );
}

function DraftEditor(props: {
  overview: Overview;
  draft: DraftView;
  projectId: string | null;
  onChanged: () => void;
  onActivated: () => void;
}) {
  const { overview, projectId, onChanged, onActivated } = props;
  const { draft, words } = props.draft;
  const active = overview.active.version;
  const [editing, setEditing] = useState<Editing | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const review = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/policy/draft/review', { signal })),
    [draft.revision, active.id],
  );

  async function save(policy: Policy, basedOn: string | null = null) {
    const body = { policy, revision: draft.revision, based_on: basedOn };
    await unwrap(engine.PUT('/api/v1/router/policy/draft', { body }));
    onChanged();
  }

  async function change(policy: Policy, basedOn: string | null = null) {
    setProblem(null);
    try {
      await save(policy, basedOn);
    } catch (error) {
      setProblem(toProblem(error));
      onChanged();
    }
  }

  return (
    <>
      <Notice tone="info" title="This is a draft. No request uses it yet.">
        Saved on {formatDateTime(draft.updated_at)}. Version {active.number} is active.
      </Notice>
      {problem && <ErrorState problem={problem} compact />}
      {review.status === 'ready' && review.data.active_changed && (
        <Notice
          tone="warn"
          title={`Version ${active.number} became active after this draft was begun.`}
          action={
            <Button onClick={() => change(draft.policy, active.id)}>
              Keep my draft, and compare it with version {active.number}
            </Button>
          }
        >
          <p>This is what became different in the active policy:</p>
          <ComparisonView comparison={review.data.active_changed} />
          <p>When you activate your draft, it replaces all of this. See the list below.</p>
        </Notice>
      )}
      <PolicyParts policy={draft.policy} words={words} edit={{ open: setEditing, change }} />
      <Card title={`What the draft changes against version ${active.number}`}>
        <Load state={review} loadingLabel="Checking the draft">
          {(found) => (
            <div className="nx-stack">
              <Findings findings={found.findings} />
              <ComparisonView comparison={found.against_active} />
            </div>
          )}
        </Load>
      </Card>
      <TestField policy={draft.policy} useDraft key={draft.revision} />
      <ReplayCard revision={draft.revision} />
      <Activation
        revision={draft.revision}
        review={review.status === 'ready' ? review.data : null}
        onActivated={onActivated}
      />
      <Dialog
        open={editing !== null}
        title={editing ? titleOf(editing) : ''}
        onClose={() => setEditing(null)}
      >
        {editing && (
          <PartForm
            editing={editing}
            policy={draft.policy}
            projectId={projectId}
            onCancel={() => setEditing(null)}
            onSave={async (policy) => {
              await save(policy);
              setEditing(null);
            }}
          />
        )}
      </Dialog>
    </>
  );
}

function Activation(props: { revision: number; review: Review | null; onActivated: () => void }) {
  const { revision, review, onActivated } = props;
  const [activated, setActivated] = useState(false);
  const { notice, orWait } = useDecision();
  const form = useForm({
    initial: { reason: '' },
    validate: ({ reason }) => ({ reason: reason.trim() ? null : 'Write why you change it.' }),
    onSubmit: async ({ reason }) => {
      const body = { revision, reason: reason.trim() };
      const step = unwrap(engine.POST('/api/v1/router/policy/draft/activate', { body }));
      if (await orWait(step)) setActivated(true);
    },
  });
  // Only when the form counts as saved. Else the app asks if the changes may be lost.
  const done = activated && !form.dirty;
  const leave = useRef(onActivated);
  useEffect(() => {
    leave.current = onActivated;
  });
  useEffect(() => {
    if (done) leave.current();
  }, [done]);
  return (
    <Card title="Activate the draft">
      {notice}
      <Form
        form={form}
        submitLabel="Activate all of it"
        blockedReason={blockedReason(revision, review)}
      >
        <TextField
          label="Reason"
          hint="It stands beside the version for good. You can return to the version before with one button."
          maxLength={500}
          {...form.field('reason')}
        />
      </Form>
    </Card>
  );
}

function blockedReason(revision: number, review: Review | null): string | null {
  if (review === null || review.revision !== revision) return 'The draft is being checked.';
  if (review.can_activate) return null;
  return review.active_changed
    ? 'Another version became active. Look at both first, at the top of this page.'
    : 'The check found a problem. Correct it first.';
}
