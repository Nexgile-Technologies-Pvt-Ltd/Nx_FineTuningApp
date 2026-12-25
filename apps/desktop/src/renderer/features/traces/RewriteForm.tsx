import {
  Dialog,
  Form,
  Notice,
  plural,
  type Problem,
  TextAreaField,
  toProblem,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { type Rewrite, startRewrite } from './answers';
import { ModelChoice } from './ModelChoice';

export type Chosen = { trace_ids: string[] } | { sample_id: string };

interface Props {
  projectId: string;
  /** Which requests it is about, and how many. */
  chosen: Chosen;
  count: number;
  onStarted: (rewrite: Rewrite) => void;
}

/** Lets a teacher write better answers to the chosen requests. */
export function RewriteDialog(props: Props & { open: boolean; onClose: () => void }) {
  const { open, onClose, ...rest } = props;
  return (
    <Dialog open={open} title="Let a teacher write better answers" onClose={onClose}>
      <RewriteForm {...rest} onCancel={onClose} />
    </Dialog>
  );
}

function RewriteForm({
  projectId,
  chosen,
  count,
  onStarted,
  onCancel,
}: Props & {
  onCancel: () => void;
}) {
  const [gate, setGate] = useState<Problem | null>(null);
  const form = useForm({
    initial: { teacher: '', judge: '', wishes: '' },
    validate: ({ teacher, judge }) => ({
      teacher: teacher ? null : 'Choose the model that writes the answers.',
      judge: judge && judge === teacher ? 'Choose another model than the teacher.' : null,
    }),
    onSubmit: async ({ teacher, judge, wishes }) => {
      setGate(null);
      try {
        onStarted(
          await startRewrite({
            project_id: projectId,
            teacher_id: teacher,
            judge_id: judge || null,
            wishes: wishes.trim(),
            ...('sample_id' in chosen
              ? { sample_id: chosen.sample_id }
              : { trace_ids: chosen.trace_ids }),
          }),
        );
      } catch (error) {
        const problem = toProblem(error);
        // A decision that is missing is not an error, only one step more.
        if (problem.code !== 'registry.gate_open') throw error;
        setGate(problem);
      }
    },
  });
  return (
    <Form form={form} submitLabel="Write better answers" onCancel={onCancel}>
      <p>
        The teacher gets {plural(count, 'request', 'requests')} with the first{' '}
        {count === 1 ? 'answer' : 'answers'}. What it writes waits in the review, and the first
        answer stays as it is.
      </p>
      <ModelChoice
        label="Teacher"
        hint="The model that writes the new answers. Its terms have to allow that a model learns from them."
        purpose="teacher"
        projectId={projectId}
        value={form.values.teacher}
        onChange={(value) => form.set('teacher', value)}
        error={form.errors.teacher ?? null}
      />
      <ModelChoice
        label="Judge"
        hint="Another model that compares each new answer with the first one, and marks those that are worse."
        purpose="judge_shaping"
        projectId={projectId}
        none="No judge"
        value={form.values.judge}
        onChange={(value) => form.set('judge', value)}
        error={form.errors.judge ?? null}
      />
      <TextAreaField
        label="What you want from the new answers"
        optional
        maxLength={2000}
        hint="Such as “Short, and with the phone number of the claims desk: 0800 …”. The teacher has no documents, so write down what it needs to know."
        {...form.field('wishes')}
      />
      {gate && (
        <Notice
          tone="info"
          title="This model needs a decision first"
          action={<Link to="/registry/gates">Open “Decisions”</Link>}
        >
          In this project, a person has to say yes before a model writes or judges training data.
          The question is on the page “Decisions”. Start this again after it.
        </Notice>
      )}
    </Form>
  );
}
