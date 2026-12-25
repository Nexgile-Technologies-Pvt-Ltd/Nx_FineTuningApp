/** Dialogs around the test cases: put the decisions in, open blind cases, ask a model (MON-7). */
import { unwrap } from '@nexgile/api-client';
import {
  Dialog,
  ErrorState,
  Form,
  Notice,
  plural,
  Refusal,
  SelectField,
  TextAreaField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';

interface Props {
  lineId: string;
  onClose: () => void;
  onDone: () => void;
}

export function ApplyDialog({ lineId, count, onClose, onDone }: Props & { count: number }) {
  const form = useForm({
    initial: { reason: '' },
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/monitoring/lines/{line_id}/test-cases/apply', {
          params: { path: { line_id: lineId } },
          body: { reason: values.reason.trim() },
        }),
      );
      onDone();
    },
  });
  return (
    <Dialog open title="Change the test set" onClose={onClose}>
      <Form form={form} submitLabel="Make the new version" onCancel={onClose}>
        <p>
          {plural(count, 'decision goes', 'decisions go')} into a new version of the test set, and
          it is in use at once. The versions before keep their cases and their results. A release
          then asks for a new test run.
        </p>
        <TextAreaField
          label="Reason"
          hint="Without one, the test set names the documents that changed."
          optional
          maxLength={2000}
          {...form.field('reason')}
        />
      </Form>
    </Dialog>
  );
}

export function OpenBlindDialog({ lineId, count, onClose, onDone }: Props & { count: number }) {
  const form = useForm({
    initial: { reason: '' },
    validate: (values) => ({ reason: values.reason.trim() ? null : 'Write a reason.' }),
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/monitoring/lines/{line_id}/test-cases/open-blind', {
          params: { path: { line_id: lineId } },
          body: { reason: values.reason.trim() },
        }),
      );
      onDone();
    },
  });
  const cases = plural(count, 'blind case', 'blind cases');
  return (
    <Dialog open title={`Open ${cases}`} onClose={onClose}>
      <Form form={form} submitLabel="Open them" onCancel={onClose}>
        <p>
          Everybody who may read test cases sees them after that, so they are not blind any more.
          This cannot be undone. All other blind cases stay hidden.
        </p>
        <TextAreaField
          label="Reason"
          hint="It is kept with the test set and in the activity log."
          maxLength={2000}
          {...form.field('reason')}
        />
      </Form>
    </Dialog>
  );
}

export function AskModelDialog(
  props: Props & {
    projectId: string;
    suggestionIds: readonly string[];
    /** The model of the last time. */
    chosen: string;
    onChoose: (modelId: string) => void;
  },
) {
  const { lineId, projectId, suggestionIds, chosen, onChoose, onClose, onDone } = props;
  const [allowed, setAllowed] = useState<string>();
  const models = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/catalogue/models', {
          params: { query: { project_id: projectId, use: ['chat'] } },
          signal,
        }),
      ),
    [projectId],
  );
  const decision = useRequest(
    async (signal) => {
      if (!chosen) return null;
      const answer = await unwrap(
        engine.POST('/api/v1/catalogue/check', {
          body: {
            model_id: chosen,
            purpose: 'judge_reporting',
            project_id: projectId,
            line_id: lineId,
          },
          signal,
        }),
      );
      if (!signal.aborted && answer.allowed) setAllowed(chosen);
      return answer;
    },
    [chosen, projectId, lineId],
  );
  const form = useForm({
    initial: {},
    onSubmit: async () => {
      await unwrap(
        engine.POST('/api/v1/monitoring/lines/{line_id}/test-cases/drafts', {
          params: { path: { line_id: lineId } },
          body: { model_id: chosen, suggestion_ids: [...suggestionIds] },
        }),
      );
      onDone();
    },
  });
  const answer = decision.status === 'ready' ? decision.data : null;
  const many = suggestionIds.length > 1;
  let blocked: string | null = null;
  if (!chosen) blocked = 'Choose a model first.';
  else if (allowed !== chosen)
    blocked = 'The licence of this model does not allow it, or it is being checked.';
  return (
    <Dialog
      open
      title={many ? 'Let a model write the drafts' : 'Let a model write a draft'}
      onClose={onClose}
    >
      <Form
        form={form}
        submitLabel={many ? `Write ${plural(suggestionIds.length, 'draft', 'drafts')}` : 'Write it'}
        blockedReason={blocked}
        onCancel={onClose}
      >
        <p>
          The model gets the old question, its answer and both passages. A draft is no decision: you
          read each one, and it is marked with the name of the model, also in the test set.
        </p>
        <SelectField
          label="Model"
          placeholder={models.status === 'loading' ? 'Loading models' : 'Choose a model'}
          value={chosen}
          onChange={onChoose}
          options={(models.status === 'ready' ? models.data.items : []).map((it) => ({
            value: it.id,
            label: it.sample_data ? `${it.name} (sample data)` : it.name,
          }))}
        />
        {models.status === 'error' && (
          <ErrorState problem={models.problem} onRetry={models.reload} compact />
        )}
        {decision.status === 'error' && (
          <ErrorState problem={decision.problem} onRetry={decision.reload} compact />
        )}
        {answer && !answer.allowed && (
          <Refusal
            title="This model is locked for this purpose"
            rule={answer.terms_name ?? 'Terms are not known'}
            because={answer.reason}
            nextStep={answer.next_step}
          />
        )}
        {answer?.allowed && answer.warnings.length > 0 && (
          <Notice tone="warn" title={answer.reason}>
            {answer.warnings.join(' ')}
          </Notice>
        )}
      </Form>
    </Dialog>
  );
}
