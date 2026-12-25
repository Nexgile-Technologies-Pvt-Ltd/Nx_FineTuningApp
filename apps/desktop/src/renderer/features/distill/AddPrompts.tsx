/** Add prompts from a file, from a dataset version or from the passages of the documents. */
import { unwrap } from '@nexgile/api-client';
import {
  CheckboxField,
  FileDrop,
  Form,
  formatNumber,
  RadioField,
  SelectField,
  TextAreaField,
  TextField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { type Options, type PromptSet, toBase64 } from './data';

type Source = PromptSet['source'];

const ENDINGS = ['.txt', '.jsonl', '.json', '.csv', '.tsv'];
const MAX_BYTES = 50_000_000;
const NO_CATEGORY = 'Without a category';

interface NewPrompts {
  source: Source;
  name: string;
  version: string;
  instruction: string;
}

export function AddPrompts(props: {
  lineId: string;
  options: Options;
  onAdded: (set: PromptSet) => void;
  onCancel: () => void;
}) {
  const { lineId, options } = props;
  const [file, setFile] = useState<File | null>(null);
  const [groups, setGroups] = useState<readonly string[]>([]);
  const named = options.passage_groups.filter((it) => it.category_id !== null);
  const passages = options.passage_groups
    .filter((it) => groups.length === 0 || groups.includes(it.category_id ?? ''))
    .reduce((sum, it) => sum + it.passages, 0);

  const form = useForm<NewPrompts>({
    initial: { source: 'file', name: '', version: '', instruction: '' },
    validate: (values) => ({
      name: values.name.trim() ? null : 'Enter a name.',
      source: values.source === 'file' && file === null ? 'Choose a file.' : null,
      version: values.source === 'dataset' && !values.version ? 'Choose a dataset version.' : null,
      instruction:
        values.source === 'passages' && values.instruction.trim().length < 3
          ? 'Say what the teacher does with each passage.'
          : null,
    }),
    onSubmit: async (values) => {
      const same = { line_id: lineId, name: values.name.trim() };
      if (values.source === 'dataset')
        props.onAdded(
          await unwrap(
            engine.POST('/api/v1/distill/prompt-sets/from-dataset', {
              body: { ...same, version_id: values.version },
            }),
          ),
        );
      else if (values.source === 'passages')
        props.onAdded(
          await unwrap(
            engine.POST('/api/v1/distill/prompt-sets/from-passages', {
              body: {
                ...same,
                instruction: values.instruction,
                category_ids: [...groups],
                document_ids: [],
              },
            }),
          ),
        );
      else if (file)
        props.onAdded(
          await unwrap(
            engine.POST('/api/v1/distill/prompt-sets/from-file', {
              body: { ...same, file_name: file.name, content_base64: await toBase64(file) },
            }),
          ),
        );
    },
  });
  const { values } = form;

  return (
    <Form form={form} submitLabel="Add prompts" onCancel={props.onCancel}>
      <RadioField<Source>
        label="Where the prompts come from"
        options={[
          { value: 'file', label: 'A file' },
          {
            value: 'dataset',
            label: 'The questions of a dataset',
            ...(options.datasets.length === 0 && {
              blockedReason: 'This project has no frozen dataset version yet.',
            }),
          },
          {
            value: 'passages',
            label: 'The passages of your documents',
            ...(options.passage_groups.length === 0 && {
              blockedReason: 'This project has no passages yet. Add documents first.',
            }),
          },
        ]}
        {...form.field('source')}
        onChange={(source) => form.set('source', source)}
      />
      {values.source === 'file' && (
        <FileDrop
          label="File with prompts"
          accept={ENDINGS}
          maxBytes={MAX_BYTES}
          multiple={false}
          onFiles={([first]) => {
            if (!first) return;
            setFile(first);
            form.set('source', 'file');
            if (!values.name.trim()) form.set('name', first.name.replace(/\.[^.]+$/, ''));
          }}
        >
          {file
            ? `“${file.name}” is chosen.`
            : 'One prompt for each line. In a table, name the column “prompt”. Answers in the file are not used.'}
        </FileDrop>
      )}
      {values.source === 'dataset' && (
        <SelectField
          label="Dataset version"
          hint="Its answers and its test rows are not used. The teacher writes new answers."
          placeholder="Choose a dataset version"
          options={options.datasets.map((it) => ({
            value: it.version_id,
            label: `${it.name}, ${formatNumber(it.rows)} rows`,
          }))}
          {...form.field('version')}
        />
      )}
      {values.source === 'passages' && (
        <>
          <TextAreaField
            label="What the teacher does with each passage"
            hint="Write {passage} where the passage goes. Without it, the passage comes at the end."
            rows={4}
            {...form.field('instruction')}
          />
          {named.length > 0 && (
            <fieldset className="nx-field nx-fieldset">
              <legend className="nx-label">Only these categories</legend>
              <div className="nx-hint">
                Choose none to take all. {formatNumber(passages)} passages are chosen now.
              </div>
              {named.map((group) => (
                <CheckboxField
                  key={group.category_id}
                  label={`${group.name ?? NO_CATEGORY} (${formatNumber(group.passages)})`}
                  checked={groups.includes(group.category_id ?? '')}
                  onChange={(on) =>
                    setGroups((old) =>
                      on
                        ? [...old, group.category_id ?? '']
                        : old.filter((it) => it !== group.category_id),
                    )
                  }
                />
              ))}
            </fieldset>
          )}
        </>
      )}
      <TextField label="Name of these prompts" maxLength={200} {...form.field('name')} />
    </Form>
  );
}
