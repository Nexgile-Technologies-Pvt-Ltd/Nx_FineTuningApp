import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { DiagnosticsCard } from './DiagnosticsCard';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it('opens the window of the diagnostics file', async () => {
  const open = vi.fn().mockRejectedValueOnce(new Error('no')).mockResolvedValue(undefined);
  vi.stubGlobal('nx', { diagnostics: { open } });
  render(<DiagnosticsCard />);
  const button = screen.getByRole('button', { name: 'Create a diagnostics file' });
  fireEvent.click(button);
  expect(await screen.findByRole('alert')).toBeTruthy();
  fireEvent.click(button);
  await vi.waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
  expect(open).toHaveBeenCalledTimes(2);
});

it('is not there in a browser', () => {
  const { container } = render(<DiagnosticsCard />);
  expect(container.textContent).toBe('');
});
