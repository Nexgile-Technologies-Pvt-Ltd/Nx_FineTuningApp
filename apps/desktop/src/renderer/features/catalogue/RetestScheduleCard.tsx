/** Look for new base models each month or each quarter. The app asks before it costs anything. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  CheckboxField,
  ErrorState,
  formatDateTime,
  SelectField,
  TextField,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { EVERY } from './retestWords';
import { useAction } from './useAction';
import type { RetestPage } from './words';

type Every = 'never' | 'month' | 'quarter';

const OPTIONS = [
  { value: 'never', label: 'Only when somebody asks' },
  { value: 'month', label: EVERY.month },
  { value: 'quarter', label: EVERY.quarter },
] as const;

export function RetestScheduleCard({ page, onSaved }: { page: RetestPage; onSaved: () => void }) {
  const { schedule } = page;
  const [every, setEvery] = useState<Every>(schedule.every ?? 'never');
  const [tune, setTune] = useState(schedule.tune ?? false);
  const [alone, setAlone] = useState(schedule.starts_alone ?? false);
  const [most, setMost] = useState(
    schedule.most_cost ? String(Number(schedule.most_cost.amount_micros) / 1_000_000) : '',
  );
  const currency = schedule.most_cost?.currency ?? 'USD';
  const amount = Number(most.replace(',', '.'));
  const isAmount = most.trim() !== '' && Number.isFinite(amount) && amount >= 0;
  const starts = every !== 'never' && alone;
  const save = useAction(async () => {
    await unwrap(
      engine.PUT('/api/v1/catalogue/retests/lines/{line_id}/schedule', {
        params: { path: { line_id: page.line_id } },
        body: {
          every: every === 'never' ? null : every,
          starts_alone: starts,
          tune: every !== 'never' && tune,
          most_cost: starts
            ? { amount_micros: String(Math.round(amount * 1_000_000)), currency }
            : null,
        },
      }),
    );
    announce('The schedule is saved.');
    onSaved();
  });
  return (
    <Card title="Look for new models by itself">
      <SelectField<Every>
        label="How often"
        value={every}
        onChange={setEvery}
        options={OPTIONS}
        hint="The app looks for models that nobody tested yet, that run on this computer and are close in size to the base model of today. It takes three at most."
      />
      {every !== 'never' && (
        <>
          <CheckboxField
            label="Also tune a candidate on each new model"
            checked={tune}
            onChange={setTune}
          />
          <CheckboxField
            label="Start without asking when the cost is within a limit"
            hint="When the cost is higher or not known, the app asks first."
            checked={alone}
            onChange={setAlone}
          />
          {alone && (
            <TextField
              label="The most that one test may cost"
              value={most}
              onChange={setMost}
              unit={currency}
              inputMode="decimal"
              error={isAmount || most === '' ? undefined : 'Enter a number, for example 20.'}
            />
          )}
        </>
      )}
      {schedule.next_at && (
        <p className="nx-hint">
          Next look on {formatDateTime(schedule.next_at)}. {schedule.note}
        </p>
      )}
      {save.problem && <ErrorState problem={save.problem} />}
      <div>
        <Button
          busy={save.busy}
          onClick={() => void save.run(undefined)}
          blockedReason={
            starts && !isAmount
              ? 'The limit is missing. Enter the most a test may cost.'
              : undefined
          }
        >
          Save the schedule
        </Button>
      </div>
    </Card>
  );
}
