/** What a person decides about the live traffic: the sample, an expected change, a new start. */
import { unwrap } from '@nexgile/api-client';
import {
  CheckboxField,
  Dialog,
  Form,
  formatNumber,
  NumberField,
  parseNumber,
  RadioField,
  TextAreaField,
  TextField,
  useForm,
} from '@nexgile/ui';
import { engine } from '../../app/engine';
import { INPUT_KINDS, type InputKind, type Traffic, type TrafficKind } from './traffic';

interface DialogProps {
  traffic: Traffic;
  onClose: () => void;
  onSaved: () => void;
}

/** The engine refuses more, too. */
const MOST_A_DAY = 1000;
const MICROS = 1_000_000;

/** "claims-status 20%" in each line. Null when a line cannot be read. */
export function readTaskShares(text: string): Record<string, number> | null {
  const shares: Record<string, number> = {};
  for (const line of text.split('\n').filter((it) => it.trim())) {
    const parts = /^(.+?)[\s:=]+([\d.,]+)\s*%?$/.exec(line.trim());
    const percent = parseNumber(parts?.[2] ?? '');
    if (!parts?.[1] || percent === null || percent < 0 || percent > 100) return null;
    shares[parts[1].trim()] = percent / 100;
  }
  return shares;
}

const asPercent = (share: number) =>
  formatNumber(share * 100, { useGrouping: false, maximumFractionDigits: 4 }, 'en');

export function SampleDialog({ traffic, onClose, onSaved }: DialogProps) {
  const { sample, budget } = traffic;
  const form = useForm({
    initial: {
      is_on: sample.is_on ?? false,
      percent: asPercent(sample.rate ?? 0.05),
      tasks: Object.entries(sample.task_rates ?? {})
        .map(([task, share]) => `${task} ${asPercent(share)}%`)
        .join('\n'),
      most_a_day: String(sample.most_a_day ?? 40),
      amount: budget ? String(Number(budget.amount_micros) / MICROS) : '',
      currency: budget?.currency ?? 'USD',
    },
    validate: (values) => {
      const percent = parseNumber(values.percent);
      const most = parseNumber(values.most_a_day);
      const amount = parseNumber(values.amount);
      return {
        percent:
          percent === null || percent < 0 || percent > 100 ? 'Enter a number from 0 to 100.' : null,
        tasks: readTaskShares(values.tasks)
          ? null
          : 'Write one task in each line, then its share, for example “refunds 20%”.',
        most_a_day:
          most === null || !Number.isInteger(most) || most < 1 || most > MOST_A_DAY
            ? `Enter a whole number from 1 to ${formatNumber(MOST_A_DAY)}.`
            : null,
        amount:
          (values.amount || values.is_on) && (amount === null || amount <= 0)
            ? 'Enter an amount above zero. Scoring stops when it is used up.'
            : null,
        currency: /^[A-Za-z]{3}$/.test(values.currency) ? null : 'Use three letters, such as EUR.',
      };
    },
    onSubmit: async (values) => {
      const amount = parseNumber(values.amount);
      await unwrap(
        engine.PUT('/api/v1/monitoring/lines/{line_id}/traffic/sample', {
          params: { path: { line_id: traffic.line_id } },
          body: {
            is_on: values.is_on,
            rate: (parseNumber(values.percent) ?? 0) / 100,
            task_rates: readTaskShares(values.tasks) ?? {},
            most_a_day: parseNumber(values.most_a_day) ?? 1,
            budget:
              amount === null
                ? null
                : {
                    amount_micros: String(Math.round(amount * MICROS)),
                    currency: values.currency.toUpperCase(),
                  },
          },
        }),
      );
      onSaved();
    },
  });
  return (
    <Dialog open title={`Live sample of ${traffic.line_name}`} onClose={onClose}>
      <Form form={form} submitLabel="Save the sample" onCancel={onClose}>
        <p>
          The app draws some of the stored requests. The reference model of this line answers the
          same questions, and a judge says whether the live answer is as good. If one of them is a
          hosted model, its provider gets these texts.
        </p>
        <CheckboxField label="Score a sample of the live answers" {...form.check('is_on')} />
        <NumberField
          label="Share of the requests"
          unit="%"
          hint="Only from requests that may be stored."
          {...form.field('percent')}
        />
        <TextAreaField
          label="Another share for single tasks"
          optional
          hint="One task in each line, for example “refunds 20%”."
          rows={3}
          {...form.field('tasks')}
        />
        <NumberField label="At most each day" unit="answers" {...form.field('most_a_day')} />
        <NumberField
          label="Budget for each month"
          hint="When it is used up, scoring stops until the next month, and you get an alert."
          {...form.field('amount')}
        />
        <TextField label="Currency" maxLength={3} {...form.field('currency')} />
      </Form>
    </Dialog>
  );
}

const KINDS = Object.keys(INPUT_KINDS) as InputKind[];

/** The end of a day on this computer. */
const endOf = (day: string) => {
  const end = new Date(`${day}T00:00:00`);
  end.setDate(end.getDate() + 1);
  return end;
};

export function ExpectDialog({ traffic, onClose, onSaved }: DialogProps) {
  const changed = new Set(traffic.inputs?.moves?.map((it) => it.kind));
  const form = useForm({
    initial: {
      task: changed.has('task'),
      agent: changed.has('agent'),
      length: changed.has('length'),
      words: changed.has('words'),
      day: '',
      reason: '',
    },
    validate: (values) => ({
      task: KINDS.some((it) => values[it]) ? null : 'Choose at least one.',
      day: values.day && endOf(values.day) > new Date() ? null : 'Choose today or a later day.',
      reason: values.reason.trim() ? null : 'Write what is going on.',
    }),
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/monitoring/lines/{line_id}/traffic/expected', {
          params: { path: { line_id: traffic.line_id } },
          body: {
            kinds: KINDS.filter((it) => values[it]),
            until: endOf(values.day).toISOString(),
            reason: values.reason.trim(),
          },
        }),
      );
      onSaved();
    },
  });
  return (
    <Dialog open title="A change is expected" onClose={onClose}>
      <Form form={form} submitLabel="Expect this change" onCancel={onClose}>
        <p>
          For a campaign or a season. Until its last day, a change in what you choose here gives no
          alert. A change in anything else still does. The answers are judged as before.
        </p>
        <CheckboxField label={INPUT_KINDS.task} {...form.check('task')} />
        <CheckboxField label={INPUT_KINDS.agent} {...form.check('agent')} />
        <CheckboxField label={INPUT_KINDS.length} {...form.check('length')} />
        <CheckboxField label={INPUT_KINDS.words} {...form.check('words')} />
        <TextField label="Last day" type="date" {...form.field('day')} />
        <TextAreaField
          label="What is going on?"
          hint="It is shown beside the change and kept in the activity log."
          maxLength={2000}
          {...form.field('reason')}
        />
      </Form>
    </Dialog>
  );
}

export function NewStartDialog({ traffic, onClose, onSaved }: DialogProps) {
  const form = useForm({
    initial: { kind: 'inputs' as TrafficKind, reason: '' },
    validate: (values) => ({ reason: values.reason.trim() ? null : 'Write a reason.' }),
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/monitoring/lines/{line_id}/traffic/start', {
          params: { path: { line_id: traffic.line_id } },
          body: { kind: values.kind, reason: values.reason.trim() },
        }),
      );
      onSaved();
    },
  });
  return (
    <Dialog open title="Start the comparison anew" onClose={onClose}>
      <Form form={form} submitLabel="Start anew" onCancel={onClose}>
        <p>
          For a change that stays. The app measures a new start from today on. That takes at least
          seven days, and until then it finds no change.
        </p>
        <RadioField
          label="What starts anew?"
          options={[
            { value: 'inputs', label: 'What people ask' },
            { value: 'quality', label: 'How good the answers are' },
          ]}
          {...form.field('kind')}
        />
        <TextAreaField
          label="Reason"
          hint="Why the old start says nothing any more. It is kept in the activity log."
          maxLength={2000}
          {...form.field('reason')}
        />
      </Form>
    </Dialog>
  );
}
