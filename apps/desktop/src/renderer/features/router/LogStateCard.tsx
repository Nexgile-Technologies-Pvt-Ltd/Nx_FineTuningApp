/** How long single entries stay, and where entries are missing. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  Dialog,
  Form,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Notice,
  NumberField,
  parseNumber,
  plural,
  RadioField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import type { LogState } from './log';
import { useEvery } from './RouterFrame';

const LEAST_DAYS = 7;
const MOST_DAYS = 3650;

export function useLogState() {
  const state = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/router/log/state', { signal })),
    [],
  );
  useEvery(5, state.status === 'ready' ? state.reload : null);
  return state;
}

/** What a person has to know before trusting the list below. */
export function LogNotices({ log }: { log: LogState }) {
  return (
    <>
      {log.problem && (
        <Notice tone="bad" title={log.problem}>
          The agents still get their answers. Make room on the disk, or look at the log file of the
          app. {plural(log.waiting_entries, 'entry waits', 'entries wait')} now.
        </Notice>
      )}
      {log.ledger_problem && (
        <Notice tone="warn" title="The costs of the latest requests are not in the ledger yet.">
          {log.ledger_problem} {plural(log.without_cost, 'request waits', 'requests wait')}. The app
          tries again by itself, and counts each request once.
        </Notice>
      )}
      {log.gaps.length > 0 && (
        <Notice
          tone="warn"
          title={`${plural(log.gaps.length, 'place', 'places')} in the log where entries are missing or can be missing`}
        >
          <ul>
            {log.gaps.map((gap) => (
              <li key={`${gap.until} ${gap.reason} ${gap.lost}`}>{gapWords(gap)}</li>
            ))}
          </ul>
        </Notice>
      )}
    </>
  );
}

export function LogTimeCard({ log, onChanged }: { log: LogState; onChanged: () => void }) {
  const [changing, setChanging] = useState(false);
  return (
    <>
      <Card
        title="What the log keeps"
        actions={<Button onClick={() => setChanging(true)}>Change the time</Button>}
      >
        <KeyValueList
          items={[
            {
              label: 'Single decisions stay for',
              value: log.days === null ? 'Good' : plural(log.days, 'day', 'days'),
            },
            { label: 'Oldest single decision', value: formatDateTime(log.oldest_at) },
            {
              label: 'Older ones',
              value: log.summarised_until
                ? `Only sums for each hour, up to ${formatDateTime(log.summarised_until)}`
                : 'Become sums for each hour. Totals of tokens and costs stay exact',
            },
          ]}
        />
      </Card>
      <Dialog
        open={changing}
        title="How long single decisions stay"
        onClose={() => setChanging(false)}
      >
        <TimeForm
          days={log.days}
          onCancel={() => setChanging(false)}
          onSaved={() => {
            setChanging(false);
            onChanged();
          }}
        />
      </Dialog>
    </>
  );
}

function gapWords(gap: LogState['gaps'][number]): string {
  const until = formatDateTime(gap.until, { seconds: true });
  if (gap.lost !== null) {
    return `${plural(gap.lost, 'entry', 'entries')} before ${until}: the gateway had no more room while the app could not store them.`;
  }
  const since = gap.since
    ? `Between ${formatDateTime(gap.since, { seconds: true })} and`
    : 'Before';
  return `${since} ${until}: the gateway ended without a warning. The entries of its last second can be missing.`;
}

function TimeForm(props: { days: number | null; onSaved: () => void; onCancel: () => void }) {
  const form = useForm({
    initial: { keep: props.days === null ? 'all' : 'some', days: String(props.days ?? 90) },
    validate: (values) => {
      const days = parseNumber(values.days) ?? 0;
      const right = Number.isInteger(days) && days >= LEAST_DAYS && days <= MOST_DAYS;
      return {
        days:
          values.keep === 'all' || right
            ? null
            : `Enter a number from ${LEAST_DAYS} to ${formatNumber(MOST_DAYS)}.`,
      };
    },
    onSubmit: async (values) => {
      const days = values.keep === 'all' ? null : parseNumber(values.days);
      await unwrap(engine.PUT('/api/v1/router/log/time', { body: { days } }));
      props.onSaved();
    },
  });
  const shorter =
    form.values.keep === 'some' && (parseNumber(form.values.days) ?? 0) < (props.days ?? Infinity);
  return (
    <Form form={form} submitLabel="Save" onCancel={props.onCancel}>
      <RadioField
        label="Single decisions"
        options={[
          { value: 'some', label: 'Stay for some days, then become sums for each hour' },
          { value: 'all', label: 'Stay for good. One million decisions need about 1 GB' },
        ]}
        {...form.field('keep')}
      />
      {form.values.keep === 'some' && (
        <NumberField label="How long" unit="days" {...form.field('days')} />
      )}
      {shorter && (
        <Notice tone="warn" title="Older decisions go within an hour">
          Nobody can see then why a single old request went to its model. This cannot be undone.
        </Notice>
      )}
    </Form>
  );
}
