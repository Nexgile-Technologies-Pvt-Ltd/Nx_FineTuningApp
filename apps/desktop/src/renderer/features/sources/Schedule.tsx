import type { Schemas } from '@nexgile/api-client';
import {
  Button,
  Card,
  Dialog,
  Form,
  formatDateTime,
  KeyValueList,
  SelectField,
  TextField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { changeSource } from './requests';

type Source = Schemas['SourceInfo'];
type Every = Schemas['Every'];

const EVERY: ReadonlyArray<{ value: Every; label: string }> = [
  { value: 'never', label: 'Only when you press “Sync now”' },
  { value: 'hour', label: 'Every hour' },
  { value: 'six_hours', label: 'Every 6 hours' },
  { value: 'day', label: 'Every day' },
  { value: 'week', label: 'Every week' },
];

/** In the language of the user. 1 January 2024 was a Monday. */
function weekday(day: number): string {
  return new Intl.DateTimeFormat(undefined, { weekday: 'long' }).format(new Date(2024, 0, 1 + day));
}

function scheduleWords({ every = 'never', at, weekday: day = 0 }: Schemas['ScheduleModel']) {
  if (every === 'week') return `Every ${weekday(day)} at ${at}`;
  if (every === 'day') return `Every day at ${at}`;
  return EVERY.find(({ value }) => value === every)?.label ?? every;
}

/** When the source is synced by itself (SRC-5). */
export function ScheduleCard({ source, onSaved }: { source: Source; onSaved: () => void }) {
  const [changing, setChanging] = useState(false);
  const isOn = source.schedule.every !== 'never';
  return (
    <Card
      title="Schedule"
      actions={
        <Button size="small" icon="edit" onClick={() => setChanging(true)}>
          Change the schedule
        </Button>
      }
    >
      <KeyValueList
        items={[
          { label: 'Sync', value: scheduleWords(source.schedule) },
          ...(isOn ? [{ label: 'Next', value: nextWords(source) }] : []),
        ]}
      />
      <Dialog open={changing} title="Change the schedule" onClose={() => setChanging(false)}>
        <ScheduleForm
          source={source}
          onCancel={() => setChanging(false)}
          onSaved={() => {
            setChanging(false);
            onSaved();
          }}
        />
      </Dialog>
    </Card>
  );
}

function nextWords({ last_sync, next_sync_at }: Source): string {
  if (!last_sync) return 'After you have started the first sync yourself';
  if (!next_sync_at) return 'Not known yet';
  return Date.parse(next_sync_at) > Date.now()
    ? formatDateTime(next_sync_at)
    : 'As soon as the sync before it has ended';
}

function ScheduleForm(props: { source: Source; onSaved: () => void; onCancel: () => void }) {
  const { schedule } = props.source;
  const form = useForm({
    initial: {
      every: schedule.every ?? 'never',
      at: schedule.at ?? '02:00',
      weekday: String(schedule.weekday ?? 0),
    },
    validate: ({ every, at }) => ({
      at: ['day', 'week'].includes(every) && !at ? 'Choose a time.' : null,
    }),
    onSubmit: async ({ every, at, weekday: day }) => {
      await changeSource(props.source.id, {
        schedule: { every, at: at || '02:00', weekday: Number(day) },
      });
      props.onSaved();
    },
  });
  const { every } = form.values;
  return (
    <Form form={form} submitLabel="Save the schedule" onCancel={props.onCancel}>
      <SelectField
        label="Sync"
        hint="Only new, changed, moved and deleted files are read. When the computer was off at the time, one sync runs when the app opens again."
        name="every"
        value={every}
        onChange={(value) => form.set('every', value)}
        options={EVERY}
      />
      {every === 'week' && (
        <SelectField
          label="Day"
          name="weekday"
          value={form.values.weekday}
          onChange={(value) => form.set('weekday', value)}
          options={[0, 1, 2, 3, 4, 5, 6].map((day) => ({
            value: String(day),
            label: weekday(day),
          }))}
        />
      )}
      {(every === 'day' || every === 'week') && (
        <TextField label="Time" type="time" {...form.field('at')} />
      )}
    </Form>
  );
}
