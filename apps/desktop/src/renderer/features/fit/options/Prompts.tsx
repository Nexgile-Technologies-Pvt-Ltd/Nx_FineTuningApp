/** The prompts of a model line, as versions that never change. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  Dialog,
  Form,
  formatDateTime,
  NumberField,
  SelectField,
  SidePanel,
  TextAreaField,
  TextField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import type { Line } from '../WithLine';
import type { Setup } from './OptionsTab';

export type Prompt = Schemas['FitPrompt'];

const SOURCES: Record<Prompt['source'], string> = {
  typed: 'Written by a person',
  plain: 'Plain prompt by the app',
  improved: 'Improved by the app',
};

const COLUMNS: ReadonlyArray<Column<Prompt>> = [
  { id: 'number', header: 'Version', cell: (it) => `Prompt ${it.number}` },
  { id: 'source', header: 'Made', cell: (it) => SOURCES[it.source] },
  { id: 'note', header: 'Note', grow: 3, cell: (it) => it.note },
  { id: 'created', header: 'Saved', cell: (it) => formatDateTime(it.created_at) },
];

type Task = { do: 'write'; from: Prompt | null } | { do: 'improve'; from: Prompt } | null;

export function Prompts(props: {
  line: Line;
  prompts: Prompt[];
  setup: Setup;
  onChanged: () => void;
}) {
  const { line, prompts, setup, onChanged } = props;
  const [task, setTask] = useState<Task>(null);
  const [opened, setOpened] = useState<Prompt | null>(null);
  const newest = prompts[0];
  const archived = line.is_archived ? 'This model line is archived. Restore it first.' : null;
  const finish = () => {
    setTask(null);
    setOpened(null);
    onChanged();
  };
  return (
    <Card
      title="Prompts"
      actions={
        <>
          {newest && (
            <Button
              onClick={() => setTask({ do: 'improve', from: newest })}
              blockedReason={
                archived ??
                (setup.datasets.length === 0
                  ? 'This needs a frozen dataset with questions and answers.'
                  : null)
              }
            >
              Improve prompt
            </Button>
          )}
          <Button
            onClick={() => setTask({ do: 'write', from: newest ?? null })}
            blockedReason={archived}
          >
            Write prompt
          </Button>
        </>
      }
    >
      {newest ? (
        <DataTable
          label="Prompts"
          layout="fit"
          columns={COLUMNS}
          rows={prompts}
          rowId={(it) => it.id}
          onOpenRow={setOpened}
        />
      ) : (
        <p>
          There is no prompt yet. Add the one that you use today. Without it, the test starts from a
          plain prompt that only repeats what this model line is for.
        </p>
      )}
      <SidePanel
        open={opened !== null && task === null}
        size="large"
        title={opened ? `Prompt ${opened.number}` : ''}
        onClose={() => setOpened(null)}
      >
        {opened && (
          <div className="nx-stack">
            <p>{opened.note || SOURCES[opened.source]}</p>
            <pre className="fit-prompt" dir="auto">
              {opened.text}
            </pre>
            <div>
              <Button
                onClick={() => setTask({ do: 'write', from: opened })}
                blockedReason={archived}
              >
                Write a new version from this
              </Button>
            </div>
          </div>
        )}
      </SidePanel>
      {task?.do === 'write' && (
        <WriteDialog line={line} from={task.from} onClose={() => setTask(null)} onDone={finish} />
      )}
      {task?.do === 'improve' && (
        <ImproveDialog
          prompts={prompts}
          from={task.from}
          setup={setup}
          onClose={() => setTask(null)}
          onDone={finish}
        />
      )}
    </Card>
  );
}

function WriteDialog(props: {
  line: Line;
  from: Prompt | null;
  onClose: () => void;
  onDone: () => void;
}) {
  const { line, from, onClose, onDone } = props;
  const form = useForm({
    initial: { text: from?.text ?? '', note: '' },
    validate: ({ text }) => ({ text: text.trim() ? null : 'Write what the model shall do.' }),
    onSubmit: async ({ text, note }) => {
      await unwrap(
        engine.POST('/api/v1/fit/prompts', {
          body: { line_id: line.id, text, note, based_on: from?.id ?? null },
        }),
      );
      onDone();
    },
  });
  return (
    <Dialog open size="large" title="Write prompt" onClose={onClose}>
      <Form form={form} submitLabel="Save as a new version" onCancel={onClose}>
        <TextAreaField
          label="Prompt"
          hint="The model gets it before each question."
          {...form.field('text')}
          rows={14}
        />
        <TextField label="What is different" optional {...form.field('note')} maxLength={300} />
      </Form>
    </Dialog>
  );
}

function ImproveDialog(props: {
  prompts: Prompt[];
  from: Prompt;
  setup: Setup;
  onClose: () => void;
  onDone: () => void;
}) {
  const { prompts, from, setup, onClose, onDone } = props;
  const form = useForm({
    initial: { from: from.id, dataset: setup.datasets[0]?.id ?? '', examples: '5', model: '' },
    validate: ({ dataset, examples }) => ({
      dataset: dataset ? null : 'Choose a dataset.',
      examples:
        /^\d+$/.test(examples) && Number(examples) >= 1 && Number(examples) <= 20
          ? null
          : 'Enter a number from 1 to 20.',
    }),
    onSubmit: async ({ from: prompt_id, dataset, examples, model }) => {
      await unwrap(
        engine.POST('/api/v1/fit/prompts/{prompt_id}/improve', {
          params: { path: { prompt_id } },
          body: {
            dataset_version_id: dataset,
            examples: Number(examples),
            model_id: model || null,
          },
        }),
      );
      onDone();
    },
  });
  return (
    <Dialog open title="Improve prompt" onClose={onClose}>
      <Form form={form} submitLabel="Improve prompt" onCancel={onClose}>
        <p>
          The app adds correct examples from the training part of a dataset. It never reads the test
          set, because the test would then prove nothing.
        </p>
        <SelectField<string>
          label="Start from"
          {...form.field('from')}
          options={prompts.map((it) => ({ value: it.id, label: `Prompt ${it.number}` }))}
        />
        <SelectField<string>
          label="Dataset"
          {...form.field('dataset')}
          options={setup.datasets.map((it) => ({ value: it.id, label: it.name }))}
        />
        <NumberField label="Examples" {...form.field('examples')} />
        <SelectField<string>
          label="Model that rewrites the instructions"
          optional
          placeholder="None, only add examples"
          hint="The prompt and these examples are sent to it. A model at a provider costs money, and your budget applies."
          {...form.field('model')}
          options={setup.models.map((it) => ({ value: it.id, label: it.name }))}
        />
      </Form>
    </Dialog>
  );
}
