import { expect, it, vi } from 'vitest';
import { ON_THIS_COMPUTER } from '../../../preload/contract';
import { engine as where } from '../../app/engine';
import { engine } from './here';

vi.mock('../../app/engine', () => ({
  engine: Object.fromEntries(
    ['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((method) => [method, vi.fn()]),
  ),
}));

it('always asks the engine on this computer, also while the user works on a team server', () => {
  const headers = { [ON_THIS_COMPUTER]: '1' };
  void engine.GET('/api/v1/core/workspaces');
  expect(where.GET).toHaveBeenCalledWith('/api/v1/core/workspaces', { headers });
  const body = { folder: '/data/legal' };
  void engine.POST('/api/v1/core/workspaces/open-folder', { body, headers: { 'x-other': '2' } });
  expect(where.POST).toHaveBeenCalledWith('/api/v1/core/workspaces/open-folder', {
    body,
    headers: { 'x-other': '2', ...headers },
  });
});
