import { announce, Dialog, Form, plural, TextAreaField, useForm } from '@nexgile/ui';
import { doubtGrader, type ToDoubt } from './failures';

interface Props {
  projectId: string;
  which: ToDoubt;
  /** The answers that a grader found bad. Null: nobody knows before it is sent. */
  count: number | null;
  onSent: () => void;
}

/** Sends grades to the people who write the tests, because the grader is wrong. */
export function DoubtDialog(props: Props & { open: boolean; onClose: () => void }) {
  const { open, onClose, ...rest } = props;
  return (
    <Dialog open={open} title="The grader is wrong" onClose={onClose}>
      <DoubtForm {...rest} onCancel={onClose} />
    </Dialog>
  );
}

function DoubtForm({
  projectId,
  which,
  count,
  onSent,
  onCancel,
}: Props & { onCancel: () => void }) {
  const form = useForm({
    initial: { note: '' },
    onSubmit: async ({ note }) => {
      const { sent } = await doubtGrader(projectId, which, note.trim());
      announce(`${plural(sent, 'answer', 'answers')} sent.`);
      onSent();
    },
  });
  return (
    <Form form={form} submitLabel="Send it" onCancel={onCancel}>
      <p>
        {count === null
          ? 'Those of the answers that a grader found bad go'
          : count === 1
            ? 'This answer goes'
            : `${plural(count, 'answer', 'answers')} go`}{' '}
        to the people who write the tests. If they agree, it is no failure of the model any more,
        and they can repair the grader.
      </p>
      <TextAreaField
        label="Why the grader is wrong"
        optional
        maxLength={500}
        hint="Such as “The answer is right, only the order of the words is another one”."
        {...form.field('note')}
      />
    </Form>
  );
}
