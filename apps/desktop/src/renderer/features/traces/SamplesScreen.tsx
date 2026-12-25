import {
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  formatNumber,
  Load,
  PageHeader,
  useRequest,
} from '@nexgile/ui';
import { Link, useNavigate } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { inWords } from './filter';
import { useNames } from './names';
import { address, NoProject, projectOf } from './project';
import { loadSamples, type Sample } from './requests';
import { BALANCE } from './SampleForm';

/** The samples that somebody took in this project. */
export function SamplesScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  return projectId ? <Samples projectId={projectId} /> : <NoProject />;
}

function Samples({ projectId }: { projectId: string }) {
  const navigate = useNavigate();
  const names = useNames(projectId);
  const samples = useRequest((signal) => loadSamples(projectId, signal), [projectId]);
  const columns: Array<Column<Sample>> = [
    { id: 'at', header: 'When', cell: (row) => formatDateTime(row.made_at), minWidth: 12 },
    { id: 'from', header: 'From', cell: (row) => inWords(row.filter, names), grow: 3 },
    {
      id: 'by',
      header: 'Balanced by',
      cell: (row) => (row.balance_by ? BALANCE[row.balance_by] : 'Not balanced'),
    },
    {
      id: 'count',
      header: 'Conversations',
      cell: (row) => formatNumber(row.count),
      align: 'end',
    },
    { id: 'who', header: 'Taken by', cell: (row) => row.made_by },
  ];
  return (
    <div className="nx-stack">
      <PageHeader
        title="Samples of traces"
        trail={<Link to={address('', projectId)}>Agent traces</Link>}
      >
        A sample is a part of the free conversations, chosen by chance. Use all of it for training
        or for testing.
      </PageHeader>
      <Load state={samples} loadingLabel="Loading the samples">
        {(rows) => (
          <DataTable
            label="Samples"
            columns={columns}
            rows={rows}
            rowId={(row) => row.id}
            onOpenRow={(row) => navigate(address(`/samples/${row.id}`, projectId))}
            whenEmpty={
              <EmptyState
                title="No samples yet"
                action={<Link to={address('', projectId)}>Go to the traces</Link>}
              >
                Set the filters in the list of traces, then take a sample.
              </EmptyState>
            }
          />
        )}
      </Load>
    </div>
  );
}
