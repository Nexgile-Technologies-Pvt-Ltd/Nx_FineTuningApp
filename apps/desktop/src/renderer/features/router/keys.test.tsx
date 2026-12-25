import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { BudgetCard } from './BudgetCard';
import { KeysCard } from './KeysCard';
import { type Budget, budgetState, type Key, type KeyUse, keyState, limitProblem } from './keys';
import { EMPTY_POLICY } from './policy';
import type { Agent } from './words';

// The simulated browser has no dialogs yet.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
};

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

// Every name and number in this file is made up.
const key: Key = {
  id: 'k1',
  agent_id: 'a1',
  ending: 'wxyz',
  is_test: false,
  tasks: ['Claims triage'],
  requests_per_minute: 60,
  tokens_per_minute: 100_000,
  expensive_per_hour: null,
  replaces: null,
  created_at: '2026-12-01T09:00:00Z',
  expires_at: '2099-01-31T10:30:00Z',
  revoked_at: null,
  last_used_at: '2026-12-24T12:00:00Z',
};
const ended: Key = { ...key, id: 'k0', ending: 'abcd', expires_at: '2026-12-02T09:00:00Z' };
const usd = (amount_micros: number) => ({ amount_micros: String(amount_micros), currency: 'USD' });
const use: KeyUse = {
  key_id: 'k1',
  requests: 1_250,
  refused: 12,
  failed: 3,
  input_tokens: 500_000,
  output_tokens: 80_000,
  costs: [usd(1_230_000), { amount_micros: '500000', currency: 'EUR' }],
};
const budget: Budget = {
  id: 'b1',
  name: 'Sample: Claims agent',
  scope: 'agent',
  scope_id: 'a1',
  scope_label: 'Sample: Claims agent',
  spending: null,
  period: 'month',
  limit: usd(50_000_000),
  spent: usd(20_000_000),
  held: usd(1_000_000),
  left: usd(29_000_000),
  percent_used: 42,
  open_entries: 0,
  when_reached: 'stop',
  cheaper_model: null,
  switch_at_percent: 80,
};

function agentWith(...keys: Key[]): Agent {
  return {
    agent: {
      id: 'a1',
      name: 'Sample: Claims agent',
      project_id: 'p1',
      address: 'http://127.0.0.1:17860/agents/sample-claims/v1',
      created_at: '2026-12-01T09:00:00Z',
      archived_at: null,
      details: {},
    },
    model: 'line:l1',
    model_name: 'Sample: Claims triage v3',
    model_problem: null,
    data_class: null,
    region: null,
    user_group: null,
    speaks_for: null,
    keys,
  };
}

/** Play the engine. The key is the method and the end of the path, without the query. */
function playEngine(answers: Record<string, unknown>) {
  const sent: Array<{ call: string; body: unknown }> = [];
  const policy = { ...EMPTY_POLICY, tasks: [{ name: 'Claims triage', line_id: 'l1' }] };
  const all: Record<string, unknown> = {
    'GET /router/policy': { active: { version: { policy } } },
    'GET /router/agents/a1/key-use': [use],
    ...answers,
  };
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    // A real engine takes a moment, and the screen draws itself meanwhile.
    await new Promise((resolve) => setTimeout(resolve, 5));
    const call = `${method} ${path.split('?')[0]?.replace('/api/v1', '')}`;
    if (method !== 'GET') sent.push({ call, body: body ? JSON.parse(body) : null });
    const known = call in all;
    return {
      status: known ? 200 : 503,
      contentType: 'application/json',
      body: JSON.stringify(known ? all[call] : { title: 'Not available', status: 503 }),
    };
  });
  window.nx = { request };
  return sent;
}

async function openKey(ending: string) {
  fireEvent.click(await screen.findByText(`…${ending}`));
  return await screen.findByRole('dialog', { name: `Key …${ending}` });
}

const fill = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(new RegExp(`^${label}`)), { target: { value } });

it('shows what came with each key, and never adds up two currencies', async () => {
  playEngine({});
  render(<KeysCard agent={agentWith(key, ended)} onChanged={() => {}} />);
  await screen.findByText('1,250 requests, 12 refused');
  screen.getByText('Ended');
  const dialog = await openKey('wxyz');
  within(dialog).getByText('60 requests and 100,000 tokens a minute');
  within(dialog).getByText('500,000 tokens in, 80,000 tokens out');
  within(dialog).getByText(/1\.23 and .*0\.50/);
});

it('offers no change for a key that has ended', async () => {
  playEngine({});
  render(<KeysCard agent={agentWith(ended)} onChanged={() => {}} />);
  const dialog = await openKey('abcd');
  await within(dialog).findByText('No request came with this key.');
  for (const name of [/^Change/, /^Replace/, /^Take back/]) {
    expect(within(dialog).getByRole('button', { name }).getAttribute('aria-disabled')).toBe('true');
  }
});

it('says so when the numbers cannot be read, and the keys stay there', async () => {
  window.nx = {
    request: vi.fn(async () => ({ status: 503, contentType: 'application/json', body: '{}' })),
  };
  render(<KeysCard agent={agentWith(key)} onChanged={() => {}} />);
  await screen.findByText('The app cannot say now what came with each key.');
  screen.getByText('…wxyz');
});

it('changes the limits and keeps the hour at which the key ends', async () => {
  const sent = playEngine({ 'PUT /router/keys/k1': key });
  const changed = vi.fn();
  render(<KeysCard agent={agentWith(key)} onChanged={changed} />);
  await openKey('wxyz');
  fireEvent.click(screen.getByRole('button', { name: 'Change tasks, end and limits' }));
  await screen.findByRole('button', { name: 'Save' });
  fill('Most requests in a minute', '0');
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  await screen.findByText(/^Enter a whole number from 1 on/);
  fill('Most requests in a minute', '1,000');
  fill('Most tokens in a minute', '');
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(changed).toHaveBeenCalled());
  expect(sent).toEqual([
    {
      call: 'PUT /router/keys/k1',
      body: {
        tasks: ['Claims triage'],
        expires_at: '2099-01-31T10:30:00Z',
        requests_per_minute: 1000,
        tokens_per_minute: null,
        expensive_per_hour: null,
      },
    },
  ]);
});

it('replaces a key, shows the new one once, and says how long the old one works', async () => {
  const next: Key = { ...key, id: 'k2', ending: 'next', replaces: 'k1', expires_at: null };
  const sent = playEngine({
    'POST /router/keys/k1/replace': { info: next, key: 'nx-sample-key-next' },
  });
  const view = render(<KeysCard agent={agentWith(key)} onChanged={() => {}} />);
  await openKey('wxyz');
  fireEvent.click(screen.getByRole('button', { name: 'Replace' }));
  fill('The old key goes on working', '168');
  fireEvent.click(screen.getByRole('button', { name: 'Make the new key' }));
  await screen.findByText('nx-sample-key-next');
  expect(sent[0]?.body).toEqual({ overlap_hours: 168, expires_at: null });
  view.rerender(<KeysCard agent={agentWith(key, next)} onChanged={() => {}} />);
  screen.getByText(/^The key …wxyz still works until .*2099/);
  fireEvent.click(screen.getByRole('button', { name: 'I have stored it' }));
  expect(screen.queryByText('nx-sample-key-next')).toBeNull();
  const dialog = await openKey('next');
  within(dialog).getByText('Shares its limits with');
});

it('takes a key back only after a question', async () => {
  const sent = playEngine({ 'DELETE /router/keys/k1': { ...key, revoked_at: key.created_at } });
  const changed = vi.fn();
  render(<KeysCard agent={agentWith(key)} onChanged={changed} />);
  await openKey('wxyz');
  fireEvent.click(screen.getByRole('button', { name: 'Take back' }));
  await screen.findByText(/^Programs that use it get an error/);
  expect(sent).toEqual([]);
  fireEvent.click(screen.getByRole('button', { name: 'Take back the key' }));
  await waitFor(() => expect(changed).toHaveBeenCalled());
  expect(sent[0]?.call).toBe('DELETE /router/keys/k1');
});

function showBudgets(...items: Budget[]) {
  const sent = playEngine({ 'GET /cost/budgets': { items }, 'POST /cost/budgets': budget });
  render(
    <MemoryRouter>
      <BudgetCard agent={agentWith()} />
    </MemoryRouter>,
  );
  return sent;
}

it('shows the budgets that count for the requests of this agent', async () => {
  showBudgets(
    budget,
    { ...budget, id: 'b2', scope: 'project', scope_id: 'p1', name: 'Sample: Project' },
    { ...budget, id: 'b3', name: 'Sample: Training', spending: 'training' },
    { ...budget, id: 'b4', scope_id: 'a2', name: 'Sample: Another agent' },
  );
  await screen.findByText('For this agent: “Sample: Claims agent”');
  screen.getByText('For the whole project: “Sample: Project”');
  expect(screen.queryByText(/Sample: Training|Sample: Another agent/)).toBeNull();
  expect(screen.getAllByText(/20.00 of .*50.00 spent this month, and .*1.00 kept/)).toHaveLength(2);
  expect(screen.queryByRole('button', { name: 'Set a budget' })).toBeNull();
  const link = screen.getByRole('link', { name: /on the screen “Costs”/ });
  expect(link.getAttribute('href')).toBe('/cost?view=budgets');
});

it('sets a budget for each month', async () => {
  const sent = showBudgets();
  await screen.findByText('No budget yet');
  fireEvent.click(screen.getByRole('button', { name: 'Set a budget' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Set the budget' }));
  await screen.findByText('Enter an amount of 0 or more.');
  fill('Limit for each month', '1,250.50');
  fireEvent.click(screen.getByRole('button', { name: 'Set the budget' }));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]?.body).toMatchObject({
    scope: 'agent',
    scope_id: 'a1',
    limit: '1250.5',
    currency: 'USD',
    period: 'month',
    when_reached: 'stop',
  });
});

it('has words for every state', () => {
  const at = Date.parse('2026-12-25T00:00:00Z');
  expect(keyState({ ...key, expires_at: null }, at).words).toBe('Works');
  expect(keyState({ ...key, revoked_at: key.created_at }, at).words).toBe('Taken back');
  expect(keyState(ended, at)).toMatchObject({ words: 'Ended', works: false });
  const cheaper: Budget = {
    ...budget,
    when_reached: 'use_cheaper_model',
    cheaper_model: 'sample-small',
    percent_used: 81,
  };
  expect(budgetState(cheaper).words).toBe('Only sample-small now');
  expect(budgetState({ ...budget, percent_used: 81 }).words).toBe('Nearly used up');
  expect(budgetState({ ...budget, percent_used: 100 }).words).toBe('Used up');
  for (const wrong of ['0', '-1', '1.5', 'many']) expect(limitProblem(wrong)).not.toBeNull();
  for (const right of ['', ' ', '1', '10,000']) expect(limitProblem(right)).toBeNull();
});
