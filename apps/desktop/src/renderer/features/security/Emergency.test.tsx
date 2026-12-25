import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { EmergencyScreen } from './EmergencyScreen';
import { type Answer, everything, open, playEngine } from './play-engine';

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

// Every name and number in this file is made up.
const USE = '01900000-0000-7000-8000-0000000000f1';
const CODE = '01900000-0000-7000-8000-0000000000f2';
const running = {
  id: USE,
  name: 'Ben Osei',
  signed_in: true,
  place: 'Safe on the second floor',
  why: 'The gateway is down and nobody is there',
  started_at: '2026-12-25T10:00:00Z',
  ends_at: '2026-12-25T11:00:00Z',
  ended_at: null,
  ended_because: null,
  checked_by: null,
  checked_at: null,
};
const over = { ...running, ended_at: '2026-12-25T11:00:00Z', ended_because: 'time' };
const code = {
  id: CODE,
  place: 'Safe on the second floor',
  made_by: 'Ana Diaz',
  made_at: '2026-12-24T10:00:00Z',
  used_at: null,
};
const nothing = {
  codes: [],
  uses: [],
  lasts_minutes: 60,
  lately: 0,
  lately_days: 30,
  is_often: false,
};
const report = {
  use: over,
  done: [{ action: 'security.role_rule_added', result: 'succeeded', count: 2 }],
  entries: [
    {
      number: 41,
      at: '2026-12-25T10:05:00Z',
      action: 'security.role_rule_added',
      result: 'succeeded',
      object_type: 'role_rule',
      object_id: 'claims-team',
    },
  ],
  alerts: [
    { about: 'security.emergency_started', state: 'sent' },
    { about: 'security.emergency_ended', state: 'waiting' },
  ],
};
const signedIn = { ...everything, people_sign_in: true };
const known = {
  'GET /my-rights': (): Answer => [200, signedIn],
  'GET /emergency': (): Answer => [200, nothing],
  'GET /emergency/mine': (): Answer => [200, { use: null, lasts_minutes: 60 }],
};

it('lets somebody without any right begin and end it', async () => {
  let use: unknown = null;
  const sent: unknown[] = [];
  playEngine({
    'GET /my-rights': () => [200, { ...signedIn, everywhere: [] }],
    'GET /emergency/mine': () => [200, { use, lasts_minutes: 60 }],
    'POST /emergency/mine': (body) => {
      sent.push(JSON.parse(body ?? ''));
      use = running;
      return [201, { use, lasts_minutes: 60 }];
    },
    'DELETE /emergency/mine': () => {
      use = null;
      return [204, null];
    },
  });
  open(<EmergencyScreen />);
  fireEvent.click(await screen.findByRole('button', { name: 'Begin emergency access' }));
  await screen.findByText('Enter the code.');
  screen.getByText('Say why, in 10 letters or more.');
  expect(sent).toEqual([]);
  fireEvent.change(screen.getByLabelText('Code'), { target: { value: ' made-up-code ' } });
  const why = screen.getByLabelText('Why do you need it?');
  fireEvent.change(why, { target: { value: running.why } });
  fireEvent.click(screen.getByRole('button', { name: 'Begin emergency access' }));
  await screen.findByText(/Your emergency access runs until/);
  screen.getByText(/You cannot approve anything now/);
  expect(sent).toEqual([{ code: 'made-up-code', why: running.why }]);
  expect(screen.queryByText('Codes')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'End it now' }));
  await screen.findByRole('button', { name: 'Begin emergency access' });
});

it('shows a new code once, and never again', async () => {
  let codes: unknown[] = [];
  playEngine({
    ...known,
    'GET /emergency': () => [200, { ...nothing, codes }],
    'POST /emergency/codes': () => {
      codes = [code];
      return [201, { ...code, code: 'MADE-UPCO-DE00' }];
    },
  });
  open(<EmergencyScreen />);
  await screen.findByText('There is no code');
  fireEvent.click(screen.getByRole('button', { name: 'Make a code' }));
  const place = await screen.findByLabelText('Where will you keep it?');
  fireEvent.change(place, { target: { value: code.place } });
  fireEvent.click(screen.getByRole('button', { name: 'Make the code' }));
  const dialog = await screen.findByRole('dialog', { name: 'Your new code' });
  within(dialog).getByText('MADE-UPCO-DE00');
  fireEvent.click(within(dialog).getByRole('button', { name: /Close/ }));
  await waitFor(() => expect(screen.queryByText('MADE-UPCO-DE00')).toBeNull());
  screen.getByRole('row', { name: /Safe on the second floor Ana Diaz .* Ready/ });
});

it('shows an admin the report, and notes that they read it', async () => {
  let use: unknown = over;
  playEngine({
    ...known,
    'GET /emergency': () => [200, { ...nothing, uses: [use], lately: 4, is_often: true }],
    [`GET /emergency/uses/${USE}`]: () => [200, report],
    [`POST /emergency/uses/${USE}/checked`]: () => {
      use = { ...over, checked_by: 'Ana Diaz', checked_at: '2026-12-25T12:00:00Z' };
      return [200, use];
    },
  });
  open(<EmergencyScreen />);
  await screen.findByText('It was used 4 times in the last 30 days.');
  screen.getByText('Report not read');
  fireEvent.click(screen.getByRole('button', { name: /^Open the report about Ben Osei/ }));
  const dialog = within(await screen.findByRole('dialog'));
  await dialog.findByText('At the start: sent. At the end: not sent yet, the app keeps trying');
  const done = within(dialog.getByRole('grid', { name: 'What happened, added up' }));
  done.getByRole('row', { name: /Role rule added Done 2/ });
  dialog.getByText(/The time was over/);
  expect(dialog.queryByRole('button', { name: 'End it now' })).toBeNull();
  fireEvent.click(dialog.getByRole('button', { name: 'I have read this report' }));
  await screen.findByText('Report read by Ana Diaz');
});

it('saves all entries of a use as a file', async () => {
  URL.createObjectURL = vi.fn(() => 'blob:made-up');
  URL.revokeObjectURL = vi.fn();
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockReturnValue();
  const request = playEngine({
    ...known,
    'GET /emergency': () => [200, { ...nothing, uses: [over] }],
    [`GET /emergency/uses/${USE}`]: () => [200, report],
    'GET /activity/export': () => [200, 'made up'],
  });
  open(<EmergencyScreen />);
  fireEvent.click(await screen.findByRole('button', { name: /^Open the report about Ben Osei/ }));
  fireEvent.click(await screen.findByRole('button', { name: 'Save all entries as CSV' }));
  await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
  click.mockRestore();
  const asked = request.mock.calls.find(([one]) => one.path.includes('/activity/export'));
  expect(asked?.[0].path).toContain(`text=${USE}`);
});

it('ends the access of somebody else', async () => {
  const request = playEngine({
    ...known,
    'GET /emergency': () => [200, { ...nothing, uses: [running] }],
    [`GET /emergency/uses/${USE}`]: () => [200, { ...report, use: running }],
    [`POST /emergency/uses/${USE}/end`]: () => [200, over],
  });
  open(<EmergencyScreen />);
  await screen.findByText('Runs now');
  fireEvent.click(screen.getByRole('button', { name: /^Open the report about Ben Osei/ }));
  fireEvent.click(await screen.findByRole('button', { name: 'End it now' }));
  await waitFor(() =>
    expect(request.mock.calls.some(([one]) => one.path.endsWith(`/${USE}/end`))).toBe(true),
  );
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
});

it('lets nobody change codes during their own emergency access', async () => {
  playEngine({
    ...known,
    'GET /emergency': () => [200, { ...nothing, codes: [code], uses: [over] }],
    'GET /emergency/mine': () => [200, { use: running, lasts_minutes: 60 }],
    [`GET /emergency/uses/${USE}`]: () => [200, report],
  });
  open(<EmergencyScreen />);
  const make = await screen.findByRole('button', { name: 'Make a code' });
  await waitFor(() => expect(make.getAttribute('aria-disabled')).toBe('true'));
  const remove = screen.getByRole('button', { name: 'Remove the code: Safe on the second floor' });
  expect(remove.getAttribute('aria-disabled')).toBe('true');
  fireEvent.click(screen.getByRole('button', { name: /^Open the report about Ben Osei/ }));
  const read = await screen.findByRole('button', { name: 'I have read this report' });
  expect(read.getAttribute('aria-disabled')).toBe('true');
});
