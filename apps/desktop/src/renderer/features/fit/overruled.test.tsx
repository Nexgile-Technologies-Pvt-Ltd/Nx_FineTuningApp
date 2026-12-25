/** The override of a "no", in sight on every screen of the project, and the age of an answer (#64). */
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { OpenProjectProvider } from '../../app/projects';
import { ago } from './days';
import { OverruledNow } from './OverruledNow';

const PROJECT = { id: 'made-up', name: 'Sample', businessUnit: 'Sample', archived: false };
const one = (line_name: string) => ({
  line_id: `line-${line_name}`,
  line_name,
  approver: 'Sample Approver',
  ends_on: '2027-01-24',
});

function open(active: unknown[], status = 200) {
  const asked: string[] = [];
  const request: Bridge['request'] = async ({ path }) => {
    asked.push(path);
    return { status, contentType: 'application/json', body: JSON.stringify(active) };
  };
  window.nx = { request, api: {}, files: {}, events: { subscribe: () => () => {} } } as never;
  const { container } = render(
    <MemoryRouter>
      <OpenProjectProvider
        projects={{ status: 'ready', data: [PROJECT], reload: () => {} } as never}
      >
        <OverruledNow />
      </OpenProjectProvider>
    </MemoryRouter>,
  );
  return { asked, container };
}
afterEach(cleanup);

it('names the line, the person and the last day, and leads to the fit check', async () => {
  open([one('Letters')]);
  const link = await screen.findByRole('link', {
    name: /^Letters: Sample Approver overruled the “no” of the fit check until .*2027/,
  });
  expect(link.getAttribute('href')).toBe('#/fit?project=made-up&line=line-Letters');
});

it('lists the lines when there are several', async () => {
  open([one('Letters'), one('Triage')]);
  fireEvent.click(await screen.findByRole('button', { name: '“No” overruled for 2 model lines' }));
  expect(screen.getAllByRole('menuitem')).toHaveLength(2);
  expect(screen.getByRole('menuitem', { name: /^Triage: Sample Approver/ })).toBeTruthy();
});

it('takes no room when nobody has overruled anything, or when it cannot be read', async () => {
  for (const status of [200, 500]) {
    const { asked, container } = open([], status);
    await waitFor(() => expect(asked).toEqual(['/api/v1/fit/overrides/active?project_id=made-up']));
    expect(container.textContent).toBe('');
    cleanup();
  }
});

it.each([
  ['2026-12-25T00:30:00', 'today'],
  ['2026-12-24T23:30:00', 'yesterday'],
  ['2026-12-20T10:00:00', '5 days ago'],
  ['2026-12-04T10:00:00', '3 weeks ago'],
  ['2026-10-25T10:00:00', '2 months ago'],
  ['2024-12-20T10:00:00', '2 years ago'],
  ['2026-12-26T10:00:00', 'today'], // the clock was changed
])('says how old %s is', (at, words) => {
  expect(ago(at, new Date('2026-12-25T10:00:00'))).toBe(words);
});
