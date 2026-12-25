/** Chooses the frontier model that every run of a model line is compared with (EVL-4). */
import { unwrap } from '@nexgile/api-client';
import type { Schemas } from '@nexgile/api-client';
import { Dialog, Form, SelectField, TextAreaField, useForm } from '@nexgile/ui';
import { engine } from '../../app/engine';

export interface FrontierDialogProps {
  open: boolean;
  lineId: string;
  choices: Schemas['LineChoices'];
  onClose: () => void;
  onSaved: () => void;
}

export function FrontierDialog({ open, ...rest }: FrontierDialogProps) {
  return (
    <Dialog open={open} title="Frontier model to compare with" onClose={rest.onClose}>
      <FrontierForm {...rest} />
    </Dialog>
  );
}

const NONE = '-';

function FrontierForm({ lineId, choices, onClose, onSaved }: Omit<FrontierDialogProps, 'open'>) {
  const now = choices.frontier;
  const form = useForm({
    initial: { model: now.frontier_model_id ?? NONE, prompt: now.frontier_prompt ?? '' },
    onSubmit: async (values) => {
      await unwrap(
        engine.PUT('/api/v1/evaluation/lines/{line_id}/frontier', {
          params: { path: { line_id: lineId } },
          body: {
            model_id: values.model === NONE ? null : values.model,
            prompt: values.prompt.trim() || null,
          },
        }),
      );
      onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save" onCancel={onClose}>
      <SelectField
        label="Model"
        hint="It shows what the best models reach on the same questions. Its answers are kept and used again, so it costs money only once."
        options={[
          { value: NONE, label: 'No frontier model' },
          ...choices.models.map((model) => ({
            value: model.model_id,
            label: model.hosted ? `${model.name} (outside provider)` : model.name,
          })),
        ]}
        {...form.field('model')}
      />
      <TextAreaField
        label="Instructions for this model"
        optional
        hint="Without your own text it gets the instructions of the test set."
        rows={4}
        maxLength={20_000}
        {...form.field('prompt')}
      />
    </Form>
  );
}
