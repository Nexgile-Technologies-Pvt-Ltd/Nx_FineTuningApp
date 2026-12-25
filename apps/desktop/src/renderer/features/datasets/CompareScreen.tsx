/** What changed between two dataset versions. */
import { unwrap } from '@nexgile/api-client';
import {
  type Column,
  DataTable,
  DiffView,
  EmptyState,
  formatDuration,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  SidePanel,
  Tabs,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { type Comparison, page, type RowChange, type Version } from './api';
import './datasets.css';
import { answer, question, SIDE, versionName, wholeText } from './labels';

type Change = RowChange['change'];

const CHANGES: ReadonlyArray<{ id: Change; label: string; none: string }> = [
  { id: 'added', label: 'Added', none: 'No row was added' },
  { id: 'removed', label: 'Removed', none: 'No row was removed' },
  { id: 'changed', label: 'Changed', none: 'No row was changed' },
];

const columns: ReadonlyArray<Column<RowChange>> = [
  {
    id: 'question',
    header: 'Question',
    cell: (it) => {
      const row = it.new ?? it.old;
      return <span dir="auto">{row ? question(row) : 'no data'}</span>;
    },
    minWidth: 14,
    grow: 3,
  },
  {
    id: 'answer',
    header: 'Answer',
    cell: (it) => {
      const row = it.new ?? it.old;
      return <span dir="auto">{row ? answer(row) : 'no data'}</span>;
    },
    minWidth: 14,
    grow: 3,
  },
  {
    id: 'side',
    header: 'Side',
    cell: (it) =>
      it.old && it.new && it.old.split !== it.new.split
        ? `${SIDE[it.old.split]}, now ${SIDE[it.new.split]}`
        : SIDE[(it.new ?? it.old)?.split ?? 'train'],
    minWidth: 8,
  },
];

function Changes({ comparison, change }: { comparison: Comparison; change: Change }) {
  const [open, setOpen] = useState<RowChange | null>(null);
  const rows = useCursorRows<RowChange>(
    ({ cursor, limit, signal }) =>
      page(
        engine.GET('/api/v1/datasets/comparisons/{comparison_id}/rows', {
          params: { path: { comparison_id: comparison.id }, query: { change, cursor, limit } },
          signal,
        }),
      ),
    [comparison.id, change],
  );
  return (
    <>
      <DataTable
        label="Rows that differ"
        columns={columns}
        rows={rows}
        rowId={(it) => `${it.old?.row_id ?? ''}/${it.new?.row_id ?? ''}`}
        onOpenRow={setOpen}
        whenEmpty={<EmptyState title={CHANGES.find((it) => it.id === change)?.none ?? ''} />}
      />
      <SidePanel open={open !== null} title="What changed" onClose={() => setOpen(null)}>
        {open && (
          <DiffView
            label="Row"
            before={open.old ? wholeText(open.old) : ''}
            after={open.new ? wholeText(open.new) : ''}
            beforeLabel="the older version"
            afterLabel="the newer version"
          />
        )}
      </SidePanel>
    </>
  );
}

function Result(props: { comparison: Comparison; older: Version; newer: Version }) {
  const { comparison, older, newer } = props;
  const [change, setChange] = useState<Change>(
    CHANGES.find((it) => comparison[it.id] > 0)?.id ?? 'added',
  );
  const same = comparison.added + comparison.removed + comparison.changed === 0;
  return (
    <div className="nx-stack">
      <PageHeader
        title="Compare dataset versions"
        trail={<Link to={`/datasets/versions/${newer.id}`}>{versionName(newer)}</Link>}
      >
        From {versionName(older)} to {versionName(newer)}.
      </PageHeader>
      {same && (
        <Notice tone="info" title="Both versions have the same rows">
          {comparison.order_changed ? 'Only their order is different.' : 'Nothing differs.'}
        </Notice>
      )}
      <KeyValueList
        items={[
          ...CHANGES.map((it) => ({ label: it.label, value: formatNumber(comparison[it.id]) })),
          { label: 'The same', value: formatNumber(comparison.unchanged) },
          {
            label: 'Time to compare',
            value:
              comparison.milliseconds < 1000
                ? 'under 1 second'
                : formatDuration(comparison.milliseconds / 1000),
          },
        ]}
      />
      <Tabs<Change>
        label="Kinds of change"
        active={change}
        onChange={setChange}
        tabs={CHANGES.map(({ id, label }) => ({ id, label, note: formatNumber(comparison[id]) }))}
      >
        <Changes comparison={comparison} change={change} />
      </Tabs>
    </div>
  );
}

export function CompareScreen({ query }: ScreenProps) {
  const older = query.get('old') ?? '';
  const newer = query.get('new') ?? '';
  const result = useRequest(
    async (signal) => {
      const version = async (id: string) =>
        (
          await unwrap(
            engine.GET('/api/v1/datasets/versions/{version_id}', {
              params: { path: { version_id: id } },
              signal,
            }),
          )
        ).version;
      const [comparison, before, after] = await Promise.all([
        unwrap(
          engine.POST('/api/v1/datasets/comparisons', {
            body: { old_version_id: older, new_version_id: newer },
            signal,
          }),
        ),
        version(older),
        version(newer),
      ]);
      return { comparison, older: before, newer: after };
    },
    [older, newer],
  );
  if (!older || !newer) {
    return (
      <EmptyState title="Choose two versions" action={<Link to="/datasets">Datasets</Link>}>
        Select two versions in the list of datasets, then press “Compare versions”.
      </EmptyState>
    );
  }
  return (
    <Load state={result} loadingLabel="Comparing the versions">
      {(data) => <Result {...data} />}
    </Load>
  );
}
