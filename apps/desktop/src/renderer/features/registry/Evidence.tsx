/** The signed evidence packs of a version, and the charts that go into the next one. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ErrorState,
  formatBytes,
  formatDateTime,
  KeyValueList,
  Load,
  type Loadable,
  Notice,
  type Problem,
  StatusLabel,
  toProblem,
} from '@nexgile/ui';
import type { ChartAttachment } from '@nexgile/ui/charts';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { saveFile } from './save';

type Evidence = Schemas['VersionEvidence'];
type Pack = Schemas['EvidencePackView'];
type AttachedChart = Schemas['EvidenceChartView'];

const API = '/api/v1/registry/evidence';
const CHECK_PAGE = 'check-evidence.html';

export const loadEvidence = (versionId: string, signal: AbortSignal) =>
  unwrap(
    engine.GET('/api/v1/registry/versions/{version_id}/evidence', {
      params: { path: { version_id: versionId } },
      signal,
    }),
  );

/** Puts a chart of the kit into the next evidence pack, with its picture and its numbers. */
export async function attachChart(versionId: string, chart: ChartAttachment): Promise<void> {
  await unwrap(
    engine.POST('/api/v1/registry/versions/{version_id}/charts', {
      params: { path: { version_id: versionId } },
      body: {
        chart_id: chart.chartId,
        title: chart.title,
        finding: chart.finding,
        png_base64: await base64(chart.png),
        table_csv: await chart.csv.text(),
      },
    }),
  );
}

async function base64(content: Blob): Promise<string> {
  const bytes = new Uint8Array(await content.arrayBuffer());
  let text = '';
  // `fromCharCode` takes only so many arguments at once.
  for (let start = 0; start < bytes.length; start += 0x8000) {
    text += String.fromCharCode(...bytes.subarray(start, start + 0x8000));
  }
  return btoa(text);
}

export function EvidenceCard({ evidence }: { evidence: Loadable<Evidence> }) {
  const [problem, setProblem] = useState<Problem>();
  const [saved, setSaved] = useState('');

  /** Says what happened, for a file that was saved and for one that was not. */
  async function act(step: () => Promise<string>) {
    setProblem(undefined);
    setSaved('');
    try {
      setSaved(await step());
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  const save = (path: string, name: string, size?: number) =>
    act(async () => ((await saveFile(`${API}/${path}`, {}, name, size)) ? `Saved ${name}.` : ''));

  return (
    <Card
      title="Evidence for an auditor"
      actions={<Button onClick={() => save('check-page', CHECK_PAGE)}>Save the check page</Button>}
    >
      <p>
        Each release makes one signed file. It can be read and checked on any computer, without this
        app. Send the check page in another way than the evidence pack, so that nobody can change
        both.
      </p>
      {problem && <ErrorState problem={problem} compact />}
      <p role="status">{saved}</p>
      <Load state={evidence} loadingLabel="Loading the evidence">
        {({ packs, charts }) => (
          <>
            {packs.length === 0 && (
              <p>There is no evidence pack yet, because nobody has released this version.</p>
            )}
            {packs.map((pack) => (
              <PackPart key={pack.id} pack={pack} onSave={save} />
            ))}
            <Charts
              charts={charts}
              onRemove={(chart) =>
                act(async () => {
                  await unwrap(
                    engine.DELETE('/api/v1/registry/charts/{chart_id}', {
                      params: { path: { chart_id: chart.id } },
                    }),
                  );
                  evidence.reload();
                  return `“${chart.title}” is not in the next evidence pack.`;
                })
              }
            />
          </>
        )}
      </Load>
    </Card>
  );
}

const STATE = {
  ok: <StatusLabel tone="good">Signed, and not changed</StatusLabel>,
  changed: <StatusLabel tone="bad">The file was changed</StatusLabel>,
  missing: <StatusLabel tone="bad">The file is missing</StatusLabel>,
} as const;

function PackPart(props: {
  pack: Pack;
  onSave: (path: string, name: string, size?: number) => Promise<void>;
}) {
  const { pack, onSave } = props;
  const name = `Evidence pack of ${formatDateTime(pack.made_at)}`;
  return (
    <section aria-label={name} className="nx-stack">
      <h3>{name}</h3>
      <div>{STATE[pack.state]}</div>
      {pack.missing.length > 0 && (
        <Notice tone="warn" title="The app could not read a part of the evidence">
          The pack names what is missing, and why: {pack.missing.join('; ')}.
        </Notice>
      )}
      <KeyValueList
        items={[
          { label: 'File', value: `${pack.file_name}, ${formatBytes(pack.size_bytes)}` },
          { label: 'Key', value: <code>{pack.fingerprint}</code> },
        ]}
      />
      {pack.notes.length > 0 && (
        <details>
          <summary>What happened after this release</summary>
          <ul>
            {pack.notes.map((note) => (
              <li key={`${note.at} ${note.what}`}>
                {formatDateTime(note.at)}, {note.by}: {note.what} {note.reason}
              </li>
            ))}
          </ul>
        </details>
      )}
      <div className="nx-row">
        <Button
          icon="download"
          blockedReason={
            pack.state === 'ok'
              ? null
              : 'It is not the file that was signed. Restore it from a backup of this workspace.'
          }
          onClick={() => onSave(`${pack.id}/file`, pack.file_name, pack.size_bytes)}
        >
          Save the evidence pack
        </Button>
        {pack.notes.length > 0 && (
          <Button
            icon="download"
            onClick={() =>
              onSave(`${pack.id}/notes`, pack.file_name.replace(/^evidence-/, 'notes-'))
            }
          >
            Save the later notes
          </Button>
        )}
      </div>
    </section>
  );
}

function Charts(props: {
  charts: readonly AttachedChart[];
  onRemove: (chart: AttachedChart) => Promise<void>;
}) {
  const { charts, onRemove } = props;
  if (charts.length === 0) {
    return (
      <p>
        To add a chart to the next evidence pack, choose “Attach to evidence pack” under “Export” at
        the chart.
      </p>
    );
  }
  return (
    <section aria-label="Charts for the next evidence pack">
      <h3>Charts for the next evidence pack</h3>
      <ul>
        {charts.map((chart) => (
          <li key={chart.id}>
            {chart.title} {chart.finding}. Attached {formatDateTime(chart.attached_at)}.{' '}
            <Button
              size="small"
              aria-label={`Remove the chart “${chart.title}”`}
              onClick={() => onRemove(chart)}
            >
              Remove
            </Button>
          </li>
        ))}
      </ul>
    </section>
  );
}
