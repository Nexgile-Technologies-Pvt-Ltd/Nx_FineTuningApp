/** The list of what the model refuses, and with which words. */
import {
  announce,
  Button,
  Card,
  Dialog,
  ErrorState,
  Form,
  plural,
  TextAreaField,
  TextField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { lines, type Mix, type MixSettings, type RefusalTopic, saveMix, useAction } from './api';

function TopicForm(props: {
  versionId: string;
  settings: MixSettings;
  /** The entry to change. Null for a new one. */
  topic: RefusalTopic | null;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const { settings, topic } = props;
  const others = settings.refusals.filter((it) => it !== topic);
  const form = useForm({
    initial: {
      topic: topic?.topic ?? '',
      answer: topic?.answer ?? '',
      examples: topic?.examples.join('\n') ?? '',
    },
    validate: (values) => ({
      topic: !values.topic.trim()
        ? 'Say what to refuse.'
        : others.some((it) => it.topic.toLowerCase() === values.topic.trim().toLowerCase())
          ? 'This is on the list already.'
          : null,
      answer: values.answer.trim() ? null : 'Write what the model says then.',
    }),
    onSubmit: async (values) => {
      const next = {
        topic: values.topic.trim(),
        answer: values.answer.trim(),
        examples: lines(values.examples),
      };
      await saveMix(props.versionId, {
        ...settings,
        refusals: topic
          ? settings.refusals.map((it) => (it === topic ? next : it))
          : [...settings.refusals, next],
      });
      announce('The list is saved.');
      props.onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save entry" onCancel={props.onCancel}>
      <TextField
        label="What to refuse"
        hint="For example “Advice on taxes”."
        maxLength={300}
        {...form.field('topic')}
      />
      <TextAreaField
        label="What the model says then"
        hint="Every row of this entry has exactly these words."
        maxLength={2000}
        {...form.field('answer')}
      />
      <TextAreaField
        label="Examples of such messages"
        hint="One on each line. They become rows as they are."
        optional
        {...form.field('examples')}
      />
    </Form>
  );
}

export function RefusalList(props: {
  versionId: string;
  mix: Mix;
  draft: boolean;
  onSaved: () => void;
}) {
  const { versionId, draft, onSaved } = props;
  const { settings } = props.mix.plan;
  const [editing, setEditing] = useState<RefusalTopic | 'new' | null>(null);
  const action = useAction();
  return (
    <Card
      title="What the model refuses"
      actions={
        draft && (
          <Button icon="add" onClick={() => setEditing('new')}>
            Add entry
          </Button>
        )
      }
    >
      <div className="nx-stack">
        {action.problem && <ErrorState problem={action.problem} compact />}
        {settings.refusals.length === 0 ? (
          <p>The list is empty. The model then learns no refusal from this dataset.</p>
        ) : (
          <ul className="ds-trail">
            {settings.refusals.map((it) => (
              <li key={it.topic} className="nx-stack">
                <strong dir="auto">{it.topic}</strong>
                <p className="ds-text ds-quote" dir="auto">
                  {it.answer}
                </p>
                <p>{plural(it.examples.length, 'example', 'examples')}</p>
                {draft && (
                  <div className="nx-row">
                    <Button
                      size="small"
                      aria-label={`Change ${it.topic}`}
                      onClick={() => setEditing(it)}
                    >
                      Change
                    </Button>
                    <Button
                      size="small"
                      busy={action.busy}
                      aria-label={`Remove ${it.topic} from the list`}
                      onClick={() =>
                        void action.run(async () => {
                          await saveMix(versionId, {
                            ...settings,
                            refusals: settings.refusals.filter((other) => other !== it),
                          });
                          announce('The entry is removed. Its rows stay.');
                          onSaved();
                        })
                      }
                    >
                      Remove
                    </Button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
      <Dialog
        open={editing !== null}
        title={editing === 'new' ? 'Add something to refuse' : 'Change the entry'}
        onClose={() => setEditing(null)}
      >
        <TopicForm
          versionId={versionId}
          settings={settings}
          topic={editing === 'new' ? null : editing}
          onCancel={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            onSaved();
          }}
        />
      </Dialog>
    </Card>
  );
}
