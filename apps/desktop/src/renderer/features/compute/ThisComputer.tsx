/** What this computer has, and which methods and model sizes run on it (DSK-5). */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  type Column,
  DataTable,
  ErrorState,
  formatBytes,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  type Problem,
  RadioField,
  SidePanel,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useMemo, useState } from 'react';
import { engine } from '../../app/engine';
import {
  ABILITIES,
  freeOf,
  type Gpu,
  formatMemory,
  METHODS,
  type Report,
  SYSTEMS,
  summarise,
  type Verdict,
} from './words';

export function ThisComputer() {
  const report = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/compute/probe', { signal })),
    [],
  );
  return (
    <Load state={report} loadingLabel="Checking this computer">
      {(first) => <Checked key={first.checked_at} first={first} />}
    </Load>
  );
}

type Action = 'check' | 'choose' | 'copy';

function Checked({ first }: { first: Report }) {
  const [report, setReport] = useState(first);
  const [busy, setBusy] = useState<Action | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [open, setOpen] = useState<Verdict | null>(null);

  async function act(action: Action, work: () => Promise<Report | undefined>, done: string) {
    setBusy(action);
    setProblem(null);
    try {
      const fresh = await work();
      if (fresh) setReport(fresh);
      announce(done);
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(null);
    }
  }

  const checkAgain = () =>
    act('check', () => unwrap(engine.POST('/api/v1/compute/probe')), 'The computer was checked.');
  const choose = (gpu: string) =>
    act(
      'choose',
      () => unwrap(engine.PUT('/api/v1/compute/probe/gpu', { body: { gpu_id: gpu } })),
      'The GPU was changed.',
    );
  const copy = () =>
    act(
      'copy',
      async () => {
        const file = await unwrap(engine.GET('/api/v1/compute/probe/support-copy'));
        await navigator.clipboard.writeText(file.content);
        return undefined;
      },
      'Copied. It holds no names and no folders.',
    );

  const summary = summarise(report);
  return (
    <>
      <Notice
        tone={summary.tone}
        title={summary.title}
        action={
          <>
            <Button icon="copy" busy={busy === 'copy'} onClick={copy}>
              Copy for support
            </Button>{' '}
            <Button icon="refresh" busy={busy === 'check'} onClick={checkAgain}>
              Check again
            </Button>
          </>
        }
      >
        {summary.text}
      </Notice>
      {problem && <ErrorState problem={problem} compact />}
      {report.changes && report.changes.length > 0 && (
        <Notice tone="info" title="Changed since the last check">
          {report.changes.join(' ')}
        </Notice>
      )}
      {report.notes && report.notes.length > 0 && (
        <Notice tone="warn" title="Please note">
          {report.notes.join(' ')}
        </Notice>
      )}
      <Card title="What runs here">
        <p>Choose a result to see the reason, the numbers and what you can do instead.</p>
        <WhatRuns verdicts={report.verdicts} onOpen={setOpen} />
      </Card>
      <Card title="This computer">
        <MachineFacts report={report} />
      </Card>
      <Card title="GPU">
        <Gpus report={report} busy={busy === 'choose'} onChoose={choose} />
      </Card>
      <SidePanel
        open={open !== null}
        title={open ? `${METHODS[open.method].name}: ${open.model_size} model` : ''}
        onClose={() => setOpen(null)}
      >
        {open && <VerdictDetails verdict={open} />}
      </SidePanel>
    </>
  );
}

function WhatRuns({
  verdicts,
  onOpen,
}: {
  verdicts: readonly Verdict[];
  onOpen: (verdict: Verdict) => void;
}) {
  const { rows, columns } = useMemo(() => {
    const methods = [...new Set(verdicts.map((verdict) => verdict.method))];
    const sizes = [...new Set(verdicts.map((verdict) => verdict.model_size))];
    const find = (method: Verdict['method'], size: string) =>
      verdicts.find((verdict) => verdict.method === method && verdict.model_size === size);
    const columns: Column<Verdict['method']>[] = [
      {
        id: 'method',
        header: 'Method',
        minWidth: 13,
        grow: 2,
        cell: (method) => (
          <>
            <strong>{METHODS[method].name}</strong>
            <br />
            {METHODS[method].note}
          </>
        ),
      },
      ...sizes.map((size) => ({
        id: size,
        header: size,
        minWidth: 7.5,
        cell: (method: Verdict['method']) => {
          const verdict = find(method, size);
          if (!verdict) return null;
          const { tone, word, short } = ABILITIES[verdict.ability];
          return (
            <Button
              size="small"
              variant="quiet"
              aria-label={`${METHODS[method].name}, ${size}: ${word}. Show why`}
              onClick={() => onOpen(verdict)}
            >
              <StatusLabel tone={tone}>{short}</StatusLabel>
            </Button>
          );
        },
      })),
    ];
    return { rows: methods, columns };
  }, [verdicts, onOpen]);
  return (
    <DataTable
      label="Methods and model sizes"
      layout="fit"
      columns={columns}
      rows={rows}
      rowId={(method) => method}
    />
  );
}

function VerdictDetails({ verdict }: { verdict: Verdict }) {
  const { tone, word } = ABILITIES[verdict.ability];
  const alternatives = verdict.alternatives ?? [];
  return (
    <>
      <p>
        <StatusLabel tone={tone}>{word}</StatusLabel>
      </p>
      <p>{verdict.reason}</p>
      <KeyValueList
        items={[
          ...(verdict.missing ? [{ label: 'Missing', value: verdict.missing }] : []),
          { label: 'Needed, estimated', value: formatMemory(verdict.needed_bytes) },
          { label: 'Free now', value: formatMemory(verdict.available_bytes) },
        ]}
      />
      {alternatives.length > 0 && (
        <>
          <h3>What you can do</h3>
          <ul>
            {alternatives.map((text) => (
              <li key={text}>{text}</li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}

function MachineFacts({ report }: { report: Report }) {
  const { machine } = report;
  const place = [
    machine.is_virtual && 'virtual machine',
    machine.is_remote_session && 'remote session',
  ].filter(Boolean);
  const system = machine.os_version ?? SYSTEMS[machine.os];
  const cores = machine.cores ? `, ${machine.cores} cores` : '';
  return (
    <KeyValueList
      items={[
        { label: 'System', value: place.length ? `${system} (${place.join(', ')})` : system },
        {
          label: 'Processor',
          value: `${machine.processor ?? machine.architecture ?? 'unknown'}${cores}`,
        },
        {
          label: 'Memory',
          value: freeOf(machine.memory_free_bytes, machine.memory_total_bytes),
        },
        {
          label: 'Disk for models',
          value: freeOf(machine.disk_free_bytes, machine.disk_total_bytes, formatBytes),
        },
        { label: 'Checked', value: formatDateTime(report.checked_at) },
      ]}
    />
  );
}

function gpuMemory(gpu: Gpu): string {
  const text = freeOf(gpu.memory_free_bytes, gpu.memory_total_bytes);
  return gpu.shares_system_memory ? `${text}, shared with the system` : text;
}

function Gpus({
  report,
  busy,
  onChoose,
}: {
  report: Report;
  busy: boolean;
  onChoose: (id: string) => void;
}) {
  const gpus = report.machine.gpus ?? [];
  if (gpus.length === 0) {
    return <p>No GPU was found. Training then needs a GPU server.</p>;
  }
  return (
    <>
      {gpus.length > 1 && (
        <RadioField
          label="Use this GPU"
          hint={
            busy
              ? 'Changing the GPU'
              : report.chosen_by_user
                ? 'You chose it.'
                : 'The app chose the strongest one.'
          }
          value={report.chosen_gpu_id ?? ''}
          options={gpus.map((gpu) => ({ value: gpu.id, label: gpu.name, hint: gpuMemory(gpu) }))}
          onChange={onChoose}
        />
      )}
      {gpus.map((gpu) => (
        <section key={gpu.id} aria-label={gpu.name}>
          <h3>{gpu.name}</h3>
          <KeyValueList
            items={[
              { label: 'Memory', value: gpuMemory(gpu) },
              { label: 'Driver', value: gpu.driver_version ?? 'unknown' },
              {
                label: 'Training',
                value: (
                  <StatusLabel tone={gpu.can_train ? 'good' : 'bad'}>
                    {gpu.can_train ? 'Possible' : 'Not possible'}
                  </StatusLabel>
                ),
              },
              {
                label: 'Chat',
                value: (
                  <StatusLabel tone={gpu.can_serve ? 'good' : 'quiet'}>
                    {gpu.can_serve ? 'Uses this GPU' : 'Uses the processor instead'}
                  </StatusLabel>
                ),
              },
            ]}
          />
          {gpu.problem && (
            <Notice tone="warn" title={gpu.problem}>
              {gpu.next_step}
            </Notice>
          )}
        </section>
      ))}
    </>
  );
}
