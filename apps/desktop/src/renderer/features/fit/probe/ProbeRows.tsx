/** The rows that were asked, by group. Chosen rows can be taken out of the dataset. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  type Column,
  DataTable,
  Dialog,
  ErrorState,
  KeyValueList,
  Notice,
  plural,
  SelectField,
  SidePanel,
  StatusLabel,
  Toolbar,
  useCursorRows,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { useWork } from '../watch/useWork';
import type { Line } from '../WithLine';
import { GROUP_ORDER, GROUPS, type Group, OUTCOMES, type Probe, type ProbeRow } from './words';

const GONE = 'This row is no longer in the dataset';

const COLUMNS: ReadonlyArray<Column<ProbeRow>> = [
  { id: 'question', header: 'Question', grow: 3, cell: (it) => it.question ?? GONE },
  { id: 'reference', header: 'Answer in the dataset', grow: 2, cell: (it) => it.reference ?? '' },
  { id: 'said', header: 'The model said', grow: 2, cell: (it) => it.answers[0]?.text || 'nothing' },
  {
    id: 'right',
    header: 'Right',
    align: 'end',
    cell: (it) => `${it.right} of ${it.answers.length}`,
  },
  { id: 'group', header: 'Group', cell: (it) => GROUPS[it.group].label },
];

const NONE: ReadonlySet<string> = new Set();

export function ProbeRows(props: { line: Line; projectId: string; probe: Probe }) {
  const { line, projectId, probe } = props;
  const [group, setGroup] = useState<Group | 'all'>('all');
  const [selected, setSelected] = useState(NONE);
  const [opened, setOpened] = useState<ProbeRow | null>(null);
  const [asking, setAsking] = useState(false);
  const [draft, setDraft] = useState<Draft | null>(null);
  const path = { probe_id: probe.id };
  const rows = useCursorRows<ProbeRow>(
    async ({ cursor, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/fit/probes/{probe_id}/rows', {
          params: {
            path,
            query: {
              group: group === 'all' ? null : group,
              cursor: cursor === null ? null : Number(cursor),
            },
          },
          signal,
        }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [probe.id, probe.asked, group, draft?.id],
  );
  const count = (it: Group) => probe.result.shares.find((one) => one.group === it)?.rows ?? 0;
  const all = useWork(async () => {
    if (group === 'all') return;
    const ids = await unwrap(
      engine.GET('/api/v1/fit/probes/{probe_id}/row-ids', { params: { path, query: { group } } }),
    );
    setSelected(new Set(ids));
    announce(`${plural(ids.length, 'row', 'rows')} selected.`);
  });
  return (
    <div className="nx-stack">
      <Toolbar label="Which rows are shown">
        <SelectField<Group | 'all'>
          label="Group"
          value={group}
          onChange={(next) => {
            setGroup(next);
            setSelected(NONE);
          }}
          options={[
            { value: 'all', label: `All groups (${probe.asked})` },
            ...GROUP_ORDER.filter((it) => count(it) > 0).map((it) => ({
              value: it,
              label: `${GROUPS[it].label} (${count(it)})`,
            })),
          ]}
        />
        {group !== 'all' && !line.is_archived && (
          <Button busy={all.busy} onClick={() => void all.run()}>
            Select {count(group) === 1 ? 'this row' : `all ${count(group)}`}
          </Button>
        )}
      </Toolbar>
      {all.problem && <ErrorState problem={all.problem} />}
      {draft && (
        <Notice
          tone="good"
          title={`${plural(draft.rows, 'row was', 'rows were')} taken out of ${draft.name}`}
        >
          <Link to={`/datasets/versions/${draft.id}`}>Open the draft</Link>. You can put the rows
          back there. Nothing else has changed.
        </Notice>
      )}
      <DataTable
        label="Rows that were asked"
        columns={COLUMNS}
        rows={rows}
        rowId={(it) => it.row_id}
        onOpenRow={setOpened}
        maxHeight="24rem"
        {...(line.is_archived ? {} : { selected, onSelectedChange: setSelected })}
        selectionActions={<Button onClick={() => setAsking(true)}>Take out of the dataset</Button>}
      />
      <SidePanel open={opened !== null} title="What the model said" onClose={() => setOpened(null)}>
        {opened && <OneRow row={opened} />}
      </SidePanel>
      {asking && (
        <TakeOut
          projectId={projectId}
          probe={probe}
          ids={[...selected]}
          draft={draft}
          onClose={() => setAsking(false)}
          onDone={(made) => {
            setAsking(false);
            setSelected(NONE);
            setDraft(made);
          }}
        />
      )}
    </div>
  );
}

function OneRow({ row }: { row: ProbeRow }) {
  return (
    <div className="nx-stack">
      <KeyValueList
        items={[
          { label: 'Question', value: row.question ?? GONE },
          ...(row.reference === null
            ? []
            : [{ label: 'Answer in the dataset', value: row.reference }]),
          ...(row.category ? [{ label: 'Category', value: row.category }] : []),
          { label: 'Group', value: `${GROUPS[row.group].label}. ${GROUPS[row.group].means}` },
        ]}
      />
      <ol className="nx-stack">
        {row.answers.map((it, number) => (
          // the answers of a row never change their order
          <li key={number}>
            <StatusLabel tone={OUTCOMES[it.outcome].tone}>{OUTCOMES[it.outcome].label}</StatusLabel>
            <p>{it.text || 'No text.'}</p>
            <p className="nx-hint">{it.reason}</p>
          </li>
        ))}
      </ol>
    </div>
  );
}

interface Draft {
  id: string;
  name: string;
  rows: number;
}

/** A frozen version never changes, so its rows are left out of a draft of the next version. */
function TakeOut(props: {
  projectId: string;
  probe: Probe;
  ids: string[];
  /** The draft that was made a moment ago. More rows go out of the same one. */
  draft: Draft | null;
  onClose: () => void;
  onDone: (draft: Draft) => void;
}) {
  const { projectId, probe, ids, draft, onClose, onDone } = props;
  const { busy, problem, run } = useWork(async () => {
    const target = draft?.id ?? probe.dataset_version_id;
    let { version } = await unwrap(
      engine.GET('/api/v1/datasets/versions/{version_id}', {
        params: { path: { version_id: target } },
      }),
    );
    if (version.state !== 'draft')
      version = await unwrap(
        engine.POST('/api/v1/datasets/versions', {
          body: { project_id: projectId, parent_version_id: version.id },
        }),
      );
    const { count } = await unwrap(
      engine.POST('/api/v1/datasets/versions/{version_id}/rows/leave-out', {
        params: { path: { version_id: version.id } },
        body: { row_ids: ids },
      }),
    );
    const name = `${version.dataset_name}, version ${version.number}`;
    announce(`${plural(count, 'row', 'rows')} taken out of ${name}.`);
    onDone({ id: version.id, name, rows: count });
  });
  return (
    <Dialog
      open
      title={`Take ${plural(ids.length, 'row', 'rows')} out of the dataset?`}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" busy={busy} onClick={() => void run()}>
            Take out
          </Button>
        </>
      }
    >
      <div className="nx-stack">
        <p>
          A frozen version never changes. If {probe.dataset_name} is frozen, the app starts a draft
          of the next version and leaves these rows out there. A draft is changed directly.
        </p>
        <p>You can put the rows back in the dataset. Rows that were not asked stay in.</p>
        {problem && <ErrorState problem={problem} />}
      </div>
    </Dialog>
  );
}
