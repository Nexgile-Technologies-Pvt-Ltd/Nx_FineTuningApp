import { Dialog, Form, TextAreaField, useForm } from '@nexgile/ui';
import type { ReactNode } from 'react';

interface ReasonDialogProps {
  title: string;
  /** What will happen, before the person writes the reason. */
  children: ReactNode;
  submitLabel: string;
  onSubmit: (reason: string) => Promise<void>;
  onClose: () => void;
}

/** Every decision in the registry needs a reason, and the activity log keeps it. */
export function ReasonDialog({
  title,
  children,
  submitLabel,
  onSubmit,
  onClose,
}: ReasonDialogProps) {
  const form = useForm({
    initial: { reason: '' },
    validate: (values) => ({ reason: values.reason.trim() ? null : 'Write a reason.' }),
    onSubmit: (values) => onSubmit(values.reason.trim()),
  });
  return (
    <Dialog open title={title} onClose={onClose}>
      <Form form={form} submitLabel={submitLabel} onCancel={onClose}>
        {children}
        <TextAreaField
          label="Reason"
          hint="One sentence. It is kept in the history and in the activity log."
          maxLength={2000}
          {...form.field('reason')}
        />
      </Form>
    </Dialog>
  );
}
