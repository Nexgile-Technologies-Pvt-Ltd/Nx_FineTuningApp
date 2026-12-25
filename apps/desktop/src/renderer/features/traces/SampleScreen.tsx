import {
  Button,
  Card,
  type Column,
  DataTable,
  ErrorState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  plural,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { useRights } from '../../app/rights';
import { inWords } from './filter';
import { useNames } from './names';
import { address, NoProject, projectOf } from './project';
import { loadSample, loadSampledCases, type Sample, type SampledCase } from './requests';
import { RewriteDialog } from './RewriteForm';
import { BALANCE } from './SampleForm';
import { useAssign } from './useAssign';
import { SideLabel, StateLabel } from './words';
import './traces.css';

const columns: Array<Column<SampledCase>> = [
  {
    id: 'question',
    header: 'Question',
    cell: ({ trace }) =>
      trace ? <span dir="auto">{trace.question || 'No text'}</span> : 'Deleted since then',
    grow: 3,
    minWidth: 11,
  },
  {
    id: 'answer',
    header: 'Answer',
    cell: ({ trace }) => trace && <span dir="auto">{trace.answer}</span>,
    grow: 3,
    minWidth: 10,
  },
  {
    id: 'state',
    header: 'State',
    cell: ({ trace }) => trace && <StateLabel state={trace.state} />,
  },
  { id: 'side', header: 'Use', cell: ({ trace }) => trace && <SideLabel side={trace.side} /> },
  {
    id: 'at',
    header: 'When',
    cell: ({ trace }) => trace && formatDateTime(trace.at),
    minWidth: 12,
  },
];

export function SampleScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const sampleId = props.params['sampleId'] ?? '';
  const state = useRequest((signal) => loadSample(sampleId, signal), [sampleId]);
  if (!projectId) return <NoProject />;
  return (
    <div className="nx-stack">
      <Load state={state} loadingLabel="Loading the sample">
        {(sample) => <Taken sample={sample} projectId={projectId} />}
      </Load>
    </div>
  );
}

function Taken({ sample, projectId }: { sample: Sample; projectId: string }) {
  const navigate = useNavigate();
  const can = useRights();
  const names = useNames(projectId);
  const rows = useCursorRows<SampledCase>((at) => loadSampledCases(sample.id, at), [sample.id]);
  const [asking, setAsking] = useState(false);
  const assign = useAssign(projectId, () => ({ sample_id: sample.id }), rows.reload);
  return (
    <>
      <PageHeader
        title={`Sample of ${plural(sample.count, 'conversation', 'conversations')}`}
        trail={<Link to={address('/samples', projectId)}>Samples of traces</Link>}
        actions={
          can('build', projectId) && (
            <>
              <Button onClick={() => setAsking(true)}>Ask a teacher</Button>
              {assign.buttons()}
            </>
          )
        }
      >
        Choose what all of them are for. Those that already have another use stay as they are.
      </PageHeader>
      {assign.problem && <ErrorState problem={assign.problem} compact />}
      {assign.said && <Notice tone="good" title={assign.said} />}
      {sample.count < sample.size && (
        <Notice
          tone="info"
          title={`You asked for ${formatNumber(sample.size)}, and only ${formatNumber(sample.available)} fitted`}
        >
          Take a sample with fewer filters, or wait for more traces.
        </Notice>
      )}
      <Card title="How it was taken">
        {sample.explanation && <p>{sample.explanation}</p>}
        <KeyValueList
          items={[
            { label: 'From', value: inWords(sample.filter, names) },
            {
              label: 'Could be chosen',
              value:
                plural(sample.available, 'free conversation', 'free conversations') +
                (sample.copies > 0
                  ? `, without ${plural(sample.copies, 'near copy', 'near copies')}`
                  : ''),
            },
            {
              label: 'Balanced by',
              value: sample.balance_by ? BALANCE[sample.balance_by] : 'Not balanced',
            },
            { label: 'Seed', value: String(sample.seed) },
            { label: 'Taken', value: `${formatDateTime(sample.made_at)} by ${sample.made_by}` },
          ]}
        />
        {sample.parts.length > 1 && (
          <details>
            <summary>What it took of each</summary>
            <div className="traces-scroll">
              <table className="traces-numbers">
                <thead>
                  <tr>
                    <td />
                    <th scope="col">Free</th>
                    <th scope="col">In the sample</th>
                  </tr>
                </thead>
                <tbody>
                  {sample.parts.map((part) => (
                    <tr key={part.value}>
                      <th scope="row">{part.name}</th>
                      <td>{formatNumber(part.available)}</td>
                      <td>{formatNumber(part.taken)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        )}
      </Card>
      <DataTable
        label="Conversations of the sample"
        columns={columns}
        rows={rows}
        rowId={(row) => row.case_id}
        onOpenRow={({ trace }) => trace && navigate(address(`/items/${trace.id}`, projectId))}
      />
      <RewriteDialog
        open={asking}
        projectId={projectId}
        chosen={{ sample_id: sample.id }}
        count={sample.count}
        onClose={() => setAsking(false)}
        onStarted={(run) => navigate(address(`/rewrites/${run.id}`, projectId))}
      />
    </>
  );
}
