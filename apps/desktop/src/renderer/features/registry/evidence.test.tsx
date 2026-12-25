import type { Schemas } from '@nexgile/api-client';
import type { Loadable } from '@nexgile/ui';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { NxBridge } from '../../../preload/contract';
import { attachChart, EvidenceCard } from './Evidence';

type Evidence = Schemas['VersionEvidence'];

const VERSION = '01900000-0000-7000-8017-000000000001';

const pack: Schemas['EvidencePackView'] = {
  id: 'p1',
  decision_id: 'd1',
  file_name: 'evidence-claims-v3-2026-12-25.zip',
  size_bytes: 7744,
  digest: 'a'.repeat(64),
  fingerprint: '2A05 A71D',
  made_at: '2026-12-25T09:00:00Z',
  state: 'ok',
  missing: [],
  notes: [],
};

const chart: Schemas['EvidenceChartView'] = {
  id: 'c1',
  chart_id: 'training-loss',
  title: 'Does the model still learn?',
  finding: 'The loss is at its lowest',
  attached_by: 'Local user',
  attached_at: '2026-12-25T08:00:00Z',
};

function show(data: Partial<Evidence>) {
  const reload = vi.fn();
  const evidence = {
    status: 'ready',
    data: { packs: [], charts: [], ...data },
    reload,
  } as unknown as Loadable<Evidence>;
  render(<EvidenceCard evidence={evidence} />);
  return reload;
}

/** The bridge of the desktop app. It keeps what was asked of it. */
function playDesktop(status = 200) {
  const body = new TextEncoder().encode(
    JSON.stringify({ code: 'x', detail: 'The file was changed.', next_step: 'Restore it.' }),
  );
  const download = vi.fn(async () => ({ ok: status === 200, status, body }));
  const request = vi.fn(async (_call: { method: string; path: string; body?: string }) => ({
    status,
    contentType: 'application/json',
    body: '{}',
  }));
  const files = {
    chooseSave: vi.fn(async () => ({ id: 'place', name: 'x', freeBytes: 1e12 })),
    release: vi.fn(async () => undefined),
  };
  window.nx = { request, api: { download }, files } as unknown as NxBridge;
  return { download, request };
}

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('says that there is no pack before the first release', () => {
  show({});
  screen.getByText(/nobody has released this version/);
  expect(screen.queryByRole('button', { name: 'Save the evidence pack' })).toBeNull();
});

it('saves the pack, the later notes and the check page', async () => {
  const { download } = playDesktop();
  const notes = [
    { at: '2026-12-26T09:00:00Z', what: 'The release ended.', reason: 'Wrong.', by: 'Local user' },
  ];
  show({ packs: [{ ...pack, notes }] });
  screen.getByText('Signed, and not changed');
  screen.getByText(/The release ended\. Wrong\./);
  for (const [button, path, name] of [
    ['Save the evidence pack', 'p1/file', pack.file_name],
    ['Save the later notes', 'p1/notes', 'notes-claims-v3-2026-12-25.zip'],
    ['Save the check page', 'check-page', 'check-evidence.html'],
  ] as const) {
    fireEvent.click(screen.getByRole('button', { name: button }));
    await screen.findByText(`Saved ${name}.`);
    expect(download).toHaveBeenLastCalledWith({
      path: `/api/v1/registry/evidence/${path}`,
      query: {},
      to: 'place',
    });
  }
});

it('says why a file was not saved', async () => {
  playDesktop(409);
  show({ packs: [pack] });
  fireEvent.click(screen.getByRole('button', { name: 'Save the evidence pack' }));
  await screen.findByText(/The file was changed/);
  expect(screen.queryByText(/^Saved/)).toBeNull();
});

it('does not offer a pack that changed on the disk', () => {
  const { download } = playDesktop();
  show({ packs: [{ ...pack, state: 'changed' }] });
  screen.getByText('The file was changed');
  const button = screen.getByRole('button', { name: 'Save the evidence pack' });
  expect(button.getAttribute('aria-disabled')).toBe('true');
  fireEvent.click(button);
  expect(download).not.toHaveBeenCalled();
});

it('names the parts that are missing', () => {
  show({ packs: [{ ...pack, missing: ['Scores', 'Cost'] }] });
  screen.getByText(/The pack names what is missing, and why: Scores; Cost\./);
});

it('sends a chart with its picture and its numbers', async () => {
  const { request } = playDesktop();
  const png = new Uint8Array(100_000).map((_, index) => index % 251);
  await attachChart(VERSION, {
    chartId: 'training-loss',
    title: 'Does the model still learn?',
    finding: 'Yes',
    png: { arrayBuffer: async () => png.buffer } as Blob,
    svg: new Blob([]),
    csv: { text: async () => 'Step,Loss\r\n' } as Blob,
  });
  const [call] = request.mock.calls[0] ?? [];
  expect(call?.path).toBe(`/api/v1/registry/versions/${VERSION}/charts`);
  const body = JSON.parse(call?.body ?? '{}');
  expect(Uint8Array.from(atob(body.png_base64), (it) => it.charCodeAt(0))).toEqual(png);
  expect(body).toMatchObject({ chart_id: 'training-loss', table_csv: 'Step,Loss\r\n' });
});

it('removes a chart before the next release', async () => {
  const { request } = playDesktop();
  const reload = show({ charts: [chart] });
  fireEvent.click(screen.getByRole('button', { name: `Remove the chart “${chart.title}”` }));
  await waitFor(() => expect(reload).toHaveBeenCalled());
  expect(request.mock.calls[0]?.[0]).toMatchObject({
    method: 'DELETE',
    path: '/api/v1/registry/charts/c1',
  });
});
