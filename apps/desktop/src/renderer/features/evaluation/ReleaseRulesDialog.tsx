/** Changes the rules for a release. Each change makes a new version, with a reason. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  CheckboxField,
  Dialog,
  Form,
  formatShare,
  NumberField,
  parseNumber,
  SelectField,
  TextAreaField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { engine } from '../../app/engine';
import type { TestSet } from './data';
import type { Policy, ReleaseRules } from './release-words';

export interface ReleaseRulesDialogProps {
  open: boolean;
  rules: ReleaseRules;
  sets: readonly TestSet[];
  onClose: () => void;
  onSaved: () => void;
}

export function ReleaseRulesDialog({ open, ...rest }: ReleaseRulesDialogProps) {
  return (
    <Dialog open={open} title="Change the rules for a release" size="large" onClose={rest.onClose}>
      <RulesForm key={rest.rules.current.number} {...rest} />
    </Dialog>
  );
}

type Texts = Readonly<Record<string, string>>;

type General = NonNullable<Policy['general']>;

interface Values {
  testSet: string;
  floor: string;
  slices: Texts;
  compare: boolean;
  margin: string;
  blind: boolean;
  safety: Texts;
  general: General;
  generalLimit: string;
  latency: string;
  cost: string;
  currency: string;
  reason: string;
}

const FIRST = '-';
const percent = (share: number) => String(Math.round(share * 1000) / 10);
const texts = (floors: Record<string, number> | undefined): Texts =>
  Object.fromEntries(Object.entries(floors ?? {}).map(([name, floor]) => [name, percent(floor)]));
/** Null for a text that is no number in the range, and also for an empty one. */
const between = (text: string, low: number, high: number): number | null => {
  const value = parseNumber(text);
  return value !== null && value >= low && value <= high ? value : null;
};
const shares = (floors: Texts): Record<string, number> =>
  Object.fromEntries(
    Object.entries(floors)
      .filter(([, text]) => text.trim() !== '')
      .map(([name, text]) => [name, (parseNumber(text) ?? 0) / 100]),
  );
/** The names of the floors that cannot be saved. */
const wrong = (floors: Texts, low: number) =>
  Object.entries(floors)
    .filter(([, text]) => text.trim() !== '' && between(text, low, 99) === null)
    .map(([name]) => name);

function check(values: Values) {
  const slices = wrong(values.slices, 0);
  const safety = wrong(values.safety, 1);
  const cost = parseNumber(values.cost);
  return {
    floor: between(values.floor, 1, 99) === null ? 'Enter a number from 1 to 99.' : null,
    slices: slices.length > 0 ? `Enter a number from 0 to 99 for ${slices.join(', ')}.` : null,
    safety: safety.length > 0 ? `Enter a number from 1 to 99 for ${safety.join(', ')}.` : null,
    margin:
      values.compare && between(values.margin, 1, 100) === null
        ? 'Enter a number from 1 to 100.'
        : null,
    generalLimit:
      values.general !== 'off' && between(values.generalLimit, 0, 100) === null
        ? 'Enter a number from 0 to 100.'
        : null,
    latency:
      values.latency.trim() && !((parseNumber(values.latency) ?? 0) > 0)
        ? 'Enter a number of seconds above 0.'
        : null,
    cost: values.cost.trim() && !((cost ?? 0) > 0) ? 'Enter an amount above 0.' : null,
    currency:
      values.cost.trim() && !/^[A-Z]{3}$/.test(values.currency.trim())
        ? 'Enter the three letters of a currency, such as EUR.'
        : null,
    reason: values.reason.trim() ? null : 'Say why the rules change.',
  };
}

function toPolicy(values: Values): Schemas['PolicyBody'] {
  const cost = values.cost.trim() ? parseNumber(values.cost) : null;
  const latency = values.latency.trim() ? parseNumber(values.latency) : null;
  return {
    test_set_id: values.testSet === FIRST ? null : values.testSet,
    floor: (parseNumber(values.floor) ?? 0) / 100,
    slice_floors: shares(values.slices),
    margin: values.compare ? (parseNumber(values.margin) ?? 0) / 100 : null,
    blind: values.blind,
    safety_floors: shares(values.safety),
    general: values.general,
    general_limit: (between(values.generalLimit, 0, 100) ?? 5) / 100,
    latency_p95_ms: latency === null ? null : Math.max(1, Math.round(latency * 1000)),
    cost_per_1000_cases_micros: cost === null ? null : Math.max(1, Math.round(cost * 1_000_000)),
    currency: cost === null ? null : values.currency.trim(),
  };
}

const start = (policy: Policy): Values => ({
  testSet: policy.test_set_id ?? FIRST,
  floor: percent(policy.floor ?? 0),
  slices: texts(policy.slice_floors),
  compare: policy.margin != null,
  margin: policy.margin == null ? '5' : percent(policy.margin),
  blind: policy.blind ?? true,
  safety: texts(policy.safety_floors),
  general: policy.general ?? 'warn',
  generalLimit: percent(policy.general_limit ?? 0.05),
  latency: policy.latency_p95_ms == null ? '' : String(policy.latency_p95_ms / 1000),
  cost:
    policy.cost_per_1000_cases_micros == null
      ? ''
      : String(policy.cost_per_1000_cases_micros / 1_000_000),
  currency: policy.currency ?? 'USD',
  reason: '',
});

function RulesForm({ rules, sets, onClose, onSaved }: Omit<ReleaseRulesDialogProps, 'open'>) {
  const { current } = rules;
  const suite = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/evaluation/safety-suite', { signal })),
    [],
  );
  const form = useForm<Values>({
    initial: start(current.policy),
    validate: check,
    onSubmit: async (values) => {
      await unwrap(
        engine.PUT('/api/v1/evaluation/lines/{line_id}/release-rules', {
          params: { path: { line_id: current.line_id } },
          body: {
            base_version: current.number,
            reason: values.reason.trim(),
            policy: toPolicy(values),
          },
        }),
      );
      onSaved();
    },
  });
  const { values } = form;
  const quality = sets.filter((set) => !set.kind || set.kind === 'quality');
  const chosen = quality.find((set) => set.id === values.testSet) ?? quality[0];
  // A floor for a category that the test set no longer has stays visible until it is removed.
  const slices = [
    ...new Set([
      ...(chosen?.slices.map((slice) => slice.name) ?? []),
      ...Object.keys(current.policy.slice_floors ?? {}),
    ]),
  ];
  return (
    <Form form={form} submitLabel="Save as a new version" onCancel={onClose}>
      <SelectField
        label="Test set that decides"
        options={[
          { value: FIRST, label: 'The first one of the model line' },
          ...quality.map((set) => ({ value: set.id, label: set.name })),
        ]}
        {...form.field('testSet')}
      />
      <NumberField
        label="Every category passes at least"
        unit="%"
        hint="The cases have to prove this share with 95% confidence. So 20 of 20 passes proves only 86%."
        {...form.field('floor')}
      />
      <Floors
        summary="Other floors for some categories"
        hint="Empty means the floor above. With 0 the category is shown and does not decide."
        names={slices}
        values={values.slices}
        error={form.errors.slices}
        onChange={(next) => form.set('slices', next)}
      />
      <CheckboxField
        label="The blind cases have to reach the floor on their own"
        hint="They show whether the model is also good at questions that nobody saw during the work."
        {...form.check('blind')}
      />
      <CheckboxField
        label="Compare with the frontier model"
        hint="Without it, a version can pass that is far behind what the best models reach."
        {...form.check('compare')}
      />
      {values.compare && (
        <NumberField
          label="At most this far behind the frontier model"
          unit="points"
          hint="The cases have to rule out more. With a small number here you need many cases."
          {...form.field('margin')}
        />
      )}
      <Floors
        summary="Other floors for the safety groups"
        hint="Empty means the floor that is named. A clear drop against the model before tuning blocks a release at any floor."
        names={suite.status === 'ready' ? suite.data.groups.map((group) => group.name) : []}
        standard={
          suite.status === 'ready'
            ? Object.fromEntries(suite.data.groups.map((group) => [group.name, group.floor]))
            : {}
        }
        values={values.safety}
        error={form.errors.safety}
        onChange={(next) => form.set('safety', next)}
      />
      <SelectField
        label="When tuning cost the model general skills"
        hint="If the model has only one narrow task, you can leave this out. Say so in the reason."
        options={[
          { value: 'block', label: 'Block the release' },
          { value: 'warn', label: 'Warn, and allow the release' },
          { value: 'off', label: 'Do not ask' },
        ]}
        {...form.field('general')}
      />
      {values.general !== 'off' && (
        <NumberField
          label="General skills may drop by at most"
          unit="points"
          hint="Only a clear drop counts, which means one that chance does not explain."
          {...form.field('generalLimit')}
        />
      )}
      <NumberField
        label="95 of 100 answers take at most"
        unit="seconds"
        optional
        hint="Measured in the test run, with the server that was used there."
        {...form.field('latency')}
      />
      <NumberField label="1,000 cases cost at most" optional {...form.field('cost')} />
      {values.cost.trim() !== '' && (
        <TextField label="Currency" maxLength={3} {...form.field('currency')} />
      )}
      <TextAreaField
        label="Reason"
        hint="It stands beside every decision that is made with these rules, and in the evidence pack of a release."
        rows={3}
        maxLength={2_000}
        {...form.field('reason')}
      />
      <p className="nx-hint">
        All versions of this model line are decided about again. One that passed can lose its pass,
        also the live one. Earlier results stay visible.
      </p>
    </Form>
  );
}

interface FloorsProps {
  summary: string;
  hint: string;
  names: readonly string[];
  standard?: Readonly<Record<string, number>>;
  values: Texts;
  error: string | null | undefined;
  onChange: (values: Texts) => void;
}

function Floors({ summary, hint, names, standard, values, error, onChange }: FloorsProps) {
  if (names.length === 0) return null;
  const isWrong = (name: string) => error?.includes(name) ?? false;
  return (
    <details open={error ? true : undefined}>
      <summary>{summary}</summary>
      <div className="nx-form-fields ev-floors">
        <p className="nx-hint">{hint}</p>
        {names.map((name) => (
          <NumberField
            key={name}
            label={name}
            unit="%"
            optional
            {...(standard?.[name] === undefined
              ? {}
              : { hint: `${formatShare(standard[name])} when empty` })}
            value={values[name] ?? ''}
            error={isWrong(name) ? error : null}
            onChange={(text) => onChange({ ...values, [name]: text })}
          />
        ))}
      </div>
    </details>
  );
}
