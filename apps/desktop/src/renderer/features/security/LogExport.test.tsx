import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { LogExportScreen } from './LogExportScreen';
import { type Answer, open, playEngine } from './play-engine';

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

// Every name, address and number in this file is made up.
const ID = '01900000-0000-7000-8000-0000000000e1';
const siem = {
  id: ID,
  name: 'Company SIEM',
  kind: 'splunk',
  url: 'https://splunk.example.com:8088',
  internal: true,
  header: 'Authorization',
  short_names: false,
  is_on: true,
  added_at: '2026-12-24T09:00:00Z',
  last_sent_at: '2026-12-25T09:00:00Z',
  waiting_entries: 0,
  waiting_mb: 0,
  oldest_waiting_at: null,
  failing_since: null,
  problem: null,
  next_step: null,
};
const down = {
  ...siem,
  waiting_entries: 12_400,
  waiting_mb: 9.5,
  oldest_waiting_at: '2026-12-22T09:00:00Z',
  failing_since: '2026-12-22T09:00:00Z',
  problem: 'The other side did not answer.',
  next_step: 'Check whether it runs.',
};
const found = (...targets: unknown[]): Answer => [200, { targets, limit_mb: 1000 }];
const known = {
  'GET /log-targets': () => found(),
  'GET /alerts': (): Answer => [200, { place: null, not_arrived: 0 }],
};
const problem = (detail: string): Answer => [
  422,
  { title: 'Not sent', status: 422, code: 'security.log_not_sent', detail, next_step: null },
];

it('adds a SIEM, and shows why the first entry did not arrive', async () => {
  const sent: unknown[] = [];
  let added = false;
  playEngine({
    ...known,
    'GET /log-targets': () => (added ? found(siem) : found()),
    'POST /log-targets': (body) => {
      sent.push(JSON.parse(body ?? ''));
      if (sent.length === 1) return problem('Splunk does not know this token.');
      added = true;
      return [201, siem];
    },
  });
  open(<LogExportScreen />);
  await screen.findByText('The log stays in this app');
  fireEvent.click(screen.getByRole('button', { name: 'Add a SIEM' }));
  const form = within(await screen.findByRole('dialog'));
  const send = form.getByRole('button', { name: 'Send a first entry and add it' });
  fireEvent.click(send);
  await form.findByText('Enter the token of the HTTP Event Collector.');
  expect(sent).toEqual([]);

  fireEvent.change(form.getByLabelText('Name'), { target: { value: 'Company SIEM' } });
  fireEvent.change(form.getByLabelText('Address'), { target: { value: siem.url } });
  fireEvent.change(form.getByLabelText('Token'), { target: { value: 'made-up' } });
  fireEvent.click(form.getByLabelText('It is inside your network'));
  fireEvent.click(send);
  await form.findByText('Splunk does not know this token.');
  fireEvent.click(send);
  await screen.findByRole('row', { name: /Company SIEM .* Works/ });
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(sent[1]).toEqual({
    kind: 'splunk',
    name: 'Company SIEM',
    url: siem.url,
    internal: true,
    header: 'Authorization',
    short_names: false,
    token: 'made-up',
    from_start: false,
  });
});

it('says what waits while the SIEM is down, and tries again', async () => {
  let works = false;
  playEngine({
    ...known,
    'GET /log-targets': () => found(works ? siem : down),
    [`POST /log-targets/${ID}/try`]: () => {
      works = true;
      return [200, siem];
    },
  });
  open(<LogExportScreen />);
  await screen.findByText(/Nothing arrives at “Company SIEM”. The other side did not answer./);
  screen.getByText(/12,400 entries wait, about 9.5 MB of at most 1,000 MB. Check whether it runs./);
  fireEvent.click(screen.getByRole('button', { name: 'Try now' }));
  await screen.findByRole('row', { name: /Company SIEM .* Works/ });
  expect(screen.queryByText(/entries wait, about/)).toBeNull();
});

it('keeps the token that nobody entered again', async () => {
  const sent: unknown[] = [];
  playEngine({
    ...known,
    'GET /log-targets': () => found(siem),
    [`PUT /log-targets/${ID}`]: (body) => {
      sent.push(JSON.parse(body ?? ''));
      return [200, siem];
    },
  });
  open(<LogExportScreen />);
  fireEvent.click(await screen.findByRole('button', { name: 'Change Company SIEM' }));
  const form = within(await screen.findByRole('dialog'));
  fireEvent.click(form.getByLabelText('Send entries'));
  fireEvent.click(form.getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]).toMatchObject({ is_on: false, token: null, name: 'Company SIEM' });
});

it('asks before a SIEM is removed', async () => {
  const request = playEngine({
    ...known,
    'GET /log-targets': () => found(siem),
    [`DELETE /log-targets/${ID}`]: () => [204, null],
  });
  const removed = () => request.mock.calls.filter(([one]) => one.method === 'DELETE').length;
  open(<LogExportScreen />);
  fireEvent.click(await screen.findByRole('button', { name: 'Remove Company SIEM' }));
  const asks = within(await screen.findByRole('alertdialog'));
  expect(removed()).toBe(0);
  fireEvent.click(asks.getByRole('button', { name: 'Remove' }));
  await waitFor(() => expect(removed()).toBe(1));
});

it('looks up the short form of a name', async () => {
  playEngine({
    ...known,
    'GET /log-targets': () => found({ ...siem, short_names: true }),
    'POST /log-targets/short-form': () => [200, { short_form: '~0123456789ab' }],
  });
  open(<LogExportScreen />);
  const name = await screen.findByLabelText('Whose short form do you need?');
  fireEvent.change(name, { target: { value: 'Ana Diaz' } });
  fireEvent.click(screen.getByRole('button', { name: 'Show the short form' }));
  await screen.findByText('~0123456789ab');
});

it('refuses a limit that makes no sense', async () => {
  const request = playEngine({ ...known, 'GET /log-targets': () => found(siem) });
  open(<LogExportScreen />);
  const limit = await screen.findByLabelText(/How much may wait/);
  fireEvent.change(limit, { target: { value: '3' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save the limit' }));
  await screen.findByText('Enter a whole number from 10 to 1,000,000.');
  expect(request.mock.calls.some(([one]) => one.method === 'PUT')).toBe(false);
});

it('says when alerts did not go out, and takes another address', async () => {
  let place = { host: 'chat.example.com', port: 443 };
  const sent: unknown[] = [];
  playEngine({
    ...known,
    'GET /alerts': () => [200, { place, not_arrived: 2 }],
    'PUT /alerts/address': (body) => {
      sent.push(JSON.parse(body ?? ''));
      place = { host: 'other.example.com', port: 8443 };
      return [200, { place, not_arrived: 0 }];
    },
  });
  open(<LogExportScreen />);
  await screen.findByText('Not every alert of the last day has arrived.');
  screen.getByText('They go to chat.example.com.');
  fireEvent.click(screen.getByRole('button', { name: 'Enter another address' }));
  const form = within(await screen.findByRole('dialog'));
  const url = 'https://other.example.com:8443/made-up';
  fireEvent.change(form.getByLabelText('Web address for messages'), { target: { value: url } });
  fireEvent.click(form.getByRole('button', { name: 'Send a first message and save' }));
  await screen.findByText('They go to other.example.com:8443.');
  expect(sent).toEqual([{ url, internal: false }]);
});
