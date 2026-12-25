/** Makes a test set from a file, or from the test part of a dataset version. */
import { unwrap } from '@nexgile/api-client';
import {
  CheckboxField,
  Dialog,
  ErrorState,
  FileDrop,
  Form,
  NumberField,
  parseNumber,
  type Problem,
  RadioField,
  TextField,
  toProblem,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { type ImportCheck, type TestSet, toCaseFile } from './data';
import { ImportSummary } from './ImportSummary';

const MAX_FILE = 50_000_000;

export interface NewTestSetDialogProps {
  open: boolean;
  lineId: string;
  onClose: () => void;
  onMade: (testSet: TestSet) => void;
}

export function NewTestSetDialog({ open, ...rest }: NewTestSetDialogProps) {
  return (
    <Dialog open={open} title="New test set" size="large" onClose={rest.onClose}>
      <NewTestSetForm {...rest} />
    </Dialog>
  );
}

interface Values {
  name: string;
  from: 'file' | 'dataset';
  file: File | null;
  dataset: string;
  hide: boolean;
  share: string;
  leaveOut: boolean;
}

function NewTestSetForm({ lineId, onClose, onMade }: Omit<NewTestSetDialogProps, 'open'>) {
  const [check, setCheck] = useState<ImportCheck | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);

  const form = useForm<Values>({
    initial: {
      name: '',
      from: 'file',
      file: null,
      dataset: '',
      hide: true,
      share: '20',
      leaveOut: false,
    },
    validate: (values) => {
      const share = parseNumber(values.share);
      return {
        name: values.name.trim() ? null : 'Give the test set a name.',
        file: values.from === 'file' && !values.file ? 'Choose a file.' : null,
        dataset:
          values.from === 'dataset' && !values.dataset.trim()
            ? 'Enter the ID of a dataset version.'
            : null,
        share:
          values.hide && (share === null || share <= 0 || share >= 100)
            ? 'Enter a number between 0 and 100.'
            : null,
        leaveOut:
          values.from === 'file' && check && check.problem_count > 0 && !values.leaveOut
            ? 'Correct the file, or choose to leave these lines out.'
            : null,
      };
    },
    onSubmit: async (values) => {
      const common = {
        line_id: lineId,
        name: values.name.trim(),
        grader_rule: 'all' as const,
        blind_run_limit: 10,
        hide: values.hide ? { share: (parseNumber(values.share) ?? 0) / 100, seed: 0 } : null,
        leave_out_problems: values.leaveOut,
      };
      const made = await (values.from === 'file' && values.file
        ? unwrap(
            engine.POST('/api/v1/evaluation/test-sets/from-file', {
              body: { ...common, file: await toCaseFile(values.file) },
            }),
          )
        : unwrap(
            engine.POST('/api/v1/evaluation/test-sets/from-dataset', {
              body: { ...common, dataset_version_id: values.dataset.trim() },
            }),
          ));
      onMade(made);
    },
  });
  const { values } = form;

  async function take([file]: File[]) {
    if (!file) return;
    form.set('file', file);
    if (!values.name.trim()) form.set('name', file.name.replace(/\.[^.]+$/, ''));
    setCheck(null);
    setProblem(null);
    try {
      const body = { ...(await toCaseFile(file)), line_id: lineId };
      setCheck(await unwrap(engine.POST('/api/v1/evaluation/test-sets/check-file', { body })));
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  return (
    <Form form={form} submitLabel="Create test set" onCancel={onClose}>
      <TextField label="Name" maxLength={200} {...form.field('name')} />
      <RadioField
        label="Where the cases come from"
        inline
        options={[
          { value: 'file', label: 'A file' },
          { value: 'dataset', label: 'The test part of a dataset' },
        ]}
        {...form.field('from')}
      />
      {values.from === 'file' ? (
        <FileDrop
          label="File with cases"
          accept={['.csv', '.tsv', '.jsonl']}
          maxBytes={MAX_FILE}
          multiple={false}
          onFiles={(files) => void take(files)}
        >
          <p className="nx-hint">
            One case for each line, with the columns question and answer. The columns category,
            critical and blind are used when they are there.
          </p>
          {values.file && <p dir="auto">{values.file.name}</p>}
          {form.errors.file && <p className="nx-field-error">{form.errors.file}</p>}
        </FileDrop>
      ) : (
        <TextField label="ID of the dataset version" {...form.field('dataset')} />
      )}
      {problem && <ErrorState problem={problem} compact />}
      {values.from === 'file' && check && <ImportSummary check={check} />}
      {values.from === 'file' && check && check.problem_count > 0 && (
        <CheckboxField
          label="Leave out the lines that cannot be used"
          {...form.check('leaveOut')}
        />
      )}
      <CheckboxField
        label="Hide a part of the cases"
        hint="Nobody can read the hidden cases, not even you. They show whether the model is also good at questions that nobody tuned it for."
        {...form.check('hide')}
      />
      {values.hide && (
        <NumberField label="Share to hide" unit="%" maxLength={5} {...form.field('share')} />
      )}
    </Form>
  );
}
