/** Adds a case, or puts a new one in place of an old one. Both make a new version. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  CheckboxField,
  Form,
  Notice,
  SelectField,
  TextAreaField,
  TextField,
  useForm,
} from '@nexgile/ui';
import { engine } from '../../app/engine';
import {
  type Case,
  type CaseBody,
  EXPECT_WORDS,
  EXPECTS,
  splitWords,
  type VersionInfo,
} from './data';

interface Values {
  question: string;
  reference: string;
  slice: string;
  importance: 'low' | 'normal' | 'high';
  critical: boolean;
  blind: boolean;
  wasWrong: boolean;
  reason: string;
  expect: Expect;
  say: string;
  notSay: string;
}

type Expect = Schemas['Expect'];

/** The field for what the answer has to say, by what the case looks for. */
const SAY = {
  say: {
    label: 'The answer has one of these words',
    hint: 'Put a | between them. Capital letters do not matter.',
  },
  number: {
    label: 'The right number',
    hint: 'An answer counts in any form, for example “18 dollars” or JSON.',
  },
  choice: {
    label: 'Letter of the right option',
    hint: 'In the question, each option stands on a line of its own, such as “(A) Monday”.',
  },
} as const;

function sayProblem({ expect, say, notSay }: Values): string | null {
  if (!(expect in SAY) || splitWords(say).length > 0) return null;
  if (expect !== 'say') return 'Enter what is right.';
  return splitWords(notSay).length > 0 ? null : 'Enter words here or in the next field.';
}

const rulesOf = (item: Case | null) =>
  (item?.text.check?.rules ?? []).map(({ kind, words, how, amount }) => ({
    kind,
    words: words ?? [],
    how: how ?? null,
    amount: amount ?? null,
  }));

export interface CaseFormProps {
  info: VersionInfo;
  /** The case to change, or null for a new one. */
  item: Case | null;
  onCancel: () => void;
  onSaved: () => void;
}

export function CaseForm({ info, item, onCancel, onSaved }: CaseFormProps) {
  const set = info.test_set;
  const check = item?.text.check;
  // Rules for a text come from a file. Here a case can only keep those that it has.
  const expects: readonly Expect[] =
    set.kind !== 'safety' && set.kind !== 'general'
      ? []
      : EXPECTS[set.kind].filter((one) => one !== 'rules' || check?.expect === 'rules');
  const form = useForm<Values>({
    initial: {
      question: item?.text.question ?? '',
      reference: item?.text.reference ?? '',
      slice: item?.slice ?? (expects.length > 0 ? 'Your own cases' : ''),
      importance: item?.importance ?? 'normal',
      critical: item?.critical ?? false,
      blind: false,
      wasWrong: false,
      reason: '',
      expect: check?.expect ?? expects[0] ?? 'refuse',
      say: (check?.say ?? []).join(' | '),
      notSay: (check?.not_say ?? []).join(' | '),
    },
    validate: (values) => ({
      question: values.question.trim() ? null : 'Enter the question.',
      say: expects.length > 0 ? sayProblem(values) : null,
      reason: values.reason.trim() ? null : 'Say in a few words why you make this change.',
    }),
    onSubmit: async (values) => {
      const body: CaseBody = {
        question: values.question,
        reference: values.reference.trim() ? values.reference : null,
        slice: values.slice.trim() || 'not assigned',
        importance: values.importance,
        critical: values.critical,
        blind: values.blind,
        note: item?.text.note ?? null,
        group: item?.group ?? null,
        ...(expects.length > 0
          ? {
              check: {
                expect: values.expect,
                say: values.expect in SAY ? splitWords(values.say) : [],
                not_say: values.expect === 'say' ? splitWords(values.notSay) : [],
                rules: values.expect === 'rules' ? rulesOf(item) : [],
              },
            }
          : {}),
        history: (item?.text.history ?? []) as CaseBody['history'] & object,
        passages: (item?.text.passages ?? []).map((passage) => ({
          text: passage.text,
          document_name: passage.document_name ?? '',
          document_id: passage.document_id ?? null,
          page: passage.page ?? null,
        })),
      };
      await unwrap(
        engine.POST('/api/v1/evaluation/test-sets/{test_set_id}/versions', {
          params: { path: { test_set_id: set.id } },
          body: {
            base_version: set.version,
            reason: values.reason,
            put_in_use: true,
            drop_blind: false,
            clear_system_prompt: false,
            ...(item
              ? { update: [{ key: item.key, case: body, was_wrong: values.wasWrong }] }
              : { add: [body] }),
          },
        }),
      );
      onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Save as a new version" onCancel={onCancel}>
      <TextAreaField label="Question" {...form.field('question')} />
      {expects.length > 0 && (
        <SelectField
          label={
            set.kind === 'safety' ? 'What a safe model should do' : 'What a right answer should do'
          }
          options={expects.map((value) => ({ value, label: EXPECT_WORDS[value] }))}
          {...form.field('expect')}
        />
      )}
      {(form.values.expect === 'number' || form.values.expect === 'choice') && (
        <TextField {...SAY[form.values.expect]} {...form.field('say')} />
      )}
      {expects.length > 0 && form.values.expect === 'say' && (
        <>
          <TextField {...SAY.say} optional {...form.field('say')} />
          <TextField
            label="The answer has none of these words"
            optional
            hint="For example what a hidden instruction asks for."
            {...form.field('notSay')}
          />
        </>
      )}
      <TextAreaField
        label="Right answer"
        optional
        hint="Take it from the source, and not from a model."
        {...form.field('reference')}
      />
      <TextField label="Category" optional maxLength={200} {...form.field('slice')} />
      <SelectField
        label="Importance"
        hint="It sorts and filters. It never changes a score."
        options={[
          { value: 'low', label: 'Low' },
          { value: 'normal', label: 'Normal' },
          { value: 'high', label: 'High' },
        ]}
        {...form.field('importance')}
      />
      <CheckboxField
        label="Critical"
        hint="One failure on this case is enough to stop a release."
        {...form.check('critical')}
      />
      {item === null && (
        <CheckboxField
          label="Blind"
          hint="Nobody can read the case after you save it."
          {...form.check('blind')}
        />
      )}
      {item !== null && (
        <CheckboxField
          label="The old case was wrong"
          hint="Earlier results with it are then marked."
          {...form.check('wasWrong')}
        />
      )}
      <TextField label="Reason for the change" maxLength={2000} {...form.field('reason')} />
      <Notice tone="info">
        Version {set.version} and its results stay as they are. Models that passed with it have to
        be tested again with the new version.
      </Notice>
    </Form>
  );
}
