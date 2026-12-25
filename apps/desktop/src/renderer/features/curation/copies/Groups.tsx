import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  CheckboxField,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatNumber,
  Load,
  Notice,
  plural,
  type Problem,
  SelectField,
  SidePanel,
  toProblem,
  Toolbar,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import { asPage } from '../requests';
import { type Copy, CopyState, type Group, likeness, likeText } from './words';

type Filter = 'open' | 'look' | 'removed' | 'all';

/** Every group of copies. Open one to compare its documents. */
export function Groups(props: { projectId: string; first: Filter; onChanged: () => void }) {
  const { projectId, first, onChanged } = props;
  const [filter, setFilter] = useState<Filter>(first);
  const [open, setOpen] = useState<Group | null>(null);
  const rows = useCursorRows<Group>(
    ({ cursor, limit, signal }) =>
      asPage(
        unwrap(
          engine.GET('/api/v1/curation/duplicates/groups', {
            params: {
              query: {
                project_id: projectId,
                show: filter,
                limit,
                ...(cursor ? { cursor } : {}),
              },
            },
            signal,
          }),
        ),
      ),
    [projectId, filter],
    50,
  );

  const columns: Array<Column<Group>> = [
    {
      id: 'kept',
      header: 'Document that stays',
      cell: (row) => row.documents[0]?.name ?? '',
      minWidth: 12,
      grow: 3,
    },
    { id: 'because', header: 'Why this one', cell: (row) => row.kept_text, minWidth: 12, grow: 3 },
    {
      id: 'documents',
      header: 'Documents',
      cell: (row) => formatNumber(row.document_count),
      align: 'end',
      minWidth: 6.5,
    },
    {
      id: 'suggested',
      header: 'Suggested',
      cell: (row) => formatNumber(row.suggested),
      align: 'end',
      minWidth: 6.5,
    },
    {
      id: 'look',
      header: 'Compare',
      cell: (row) => formatNumber(row.look),
      align: 'end',
      minWidth: 6.5,
    },
    {
      id: 'removed',
      header: 'Removed',
      cell: (row) => formatNumber(row.removed),
      align: 'end',
      minWidth: 6.5,
    },
    {
      id: 'weakest',
      header: 'Weakest link',
      cell: (row) => likeness(row.weakest.likeness),
      align: 'end',
      minWidth: 6.5,
    },
  ];

  return (
    <Card title="Groups of duplicates">
      <Toolbar label="Filters">
        <SelectField<Filter>
          label="Show"
          value={filter}
          onChange={setFilter}
          options={[
            { value: 'open', label: 'Groups to decide' },
            { value: 'look', label: 'Groups to compare by a person' },
            { value: 'removed', label: 'Groups with removed documents' },
            { value: 'all', label: 'All groups' },
          ]}
        />
      </Toolbar>
      <DataTable
        label="Groups of duplicates"
        columns={columns}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={setOpen}
        whenEmpty={
          <EmptyState title={filter === 'all' ? 'No duplicates were found' : 'No group matches'} />
        }
      />
      <SidePanel
        open={open !== null}
        title={open ? `Group ${formatNumber(open.number)}` : ''}
        size="large"
        onClose={() => setOpen(null)}
      >
        {open && (
          <GroupDetails
            key={open.id}
            projectId={projectId}
            groupId={open.id}
            onChanged={() => {
              rows.reload();
              onChanged();
            }}
          />
        )}
      </SidePanel>
    </Card>
  );
}

function GroupDetails(props: { projectId: string; groupId: string; onChanged: () => void }) {
  const { projectId, groupId, onChanged } = props;
  const [chosen, setChosen] = useState<ReadonlySet<string> | null>(null);
  const [compared, setCompared] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/curation/duplicates/groups/{group_id}', {
          params: { path: { group_id: groupId } },
          signal,
        }),
      ),
    [groupId],
  );

  async function change(name: string, call: () => Promise<unknown>, done: string) {
    setBusy(name);
    setProblem(null);
    try {
      await call();
      announce(done);
      setChosen(null);
      setCompared(null);
      if (state.status === 'ready') state.reload();
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(null);
    }
  }

  return (
    <Load state={state} loadingLabel="Loading the group">
      {(group) => {
        const kept = group.documents[0];
        const others = group.documents.slice(1);
        const open = others.filter((row) => row.state !== 'removed');
        // What the app suggests is chosen at the start, and nothing else.
        const picked = open.filter((row) =>
          chosen ? chosen.has(row.document_id) : row.state === 'suggested',
        );
        const pick = (id: string, on: boolean) => {
          const next = new Set(picked.map((row) => row.document_id));
          if (on) next.add(id);
          else next.delete(id);
          setChosen(next);
        };
        const { weakest } = group;
        return (
          <div className="nx-stack">
            {problem && <ErrorState problem={problem} compact />}
            {kept && (
              <section>
                <h3>Stays</h3>
                <p>
                  <strong>{kept.name}</strong> <Place row={kept} />
                </p>
                <p className="nx-hint">{`Why: ${group.kept_text}.`}</p>
              </section>
            )}
            {group.document_count > 2 && (
              <Notice
                tone="info"
                title={`Weakest link: ${likeness(weakest.likeness)} in ${weakest.scale === 'meaning' ? 'meaning' : 'word groups'}`}
              >
                {`Between “${weakest.one_name}” and “${weakest.two_name}”. A group can hang together through a document in between.`}
              </Notice>
            )}
            <ul className="cur-plain" aria-label="Other documents of this group">
              {others.map((row) => (
                <li key={row.document_id} className="cur-copy">
                  <div className="cur-copy-head">
                    {row.state === 'removed' ? (
                      <span>{row.name}</span>
                    ) : (
                      <CheckboxField
                        label={row.name}
                        checked={picked.includes(row)}
                        onChange={(on) => pick(row.document_id, on)}
                      />
                    )}
                    <CopyState row={row} />
                  </div>
                  <p className="nx-hint">
                    {`${likeText(row)}. `}
                    <Place row={row} />
                  </p>
                  <div className="cur-put">
                    <Button
                      size="small"
                      aria-expanded={compared === row.document_id}
                      onClick={() =>
                        setCompared(compared === row.document_id ? null : row.document_id)
                      }
                    >
                      {compared === row.document_id ? 'Close the comparison' : 'Compare'}
                    </Button>
                    <Button
                      size="small"
                      busy={busy === `keep ${row.document_id}`}
                      onClick={() =>
                        void change(
                          `keep ${row.document_id}`,
                          () =>
                            unwrap(
                              engine.POST('/api/v1/curation/duplicates/keep', {
                                body: { project_id: projectId, document_id: row.document_id },
                              }),
                            ),
                          `${row.name} stays.`,
                        )
                      }
                    >
                      {row.state === 'removed' ? 'Bring this one back' : 'Keep this one instead'}
                    </Button>
                  </div>
                  {compared === row.document_id && kept && <Difference kept={kept} other={row} />}
                </li>
              ))}
            </ul>
            {group.document_count > group.documents.length && (
              <Notice
                tone="info"
                title={`${formatNumber(group.document_count - group.documents.length)} more documents are not listed here.`}
              >
                “Remove copies” on the overview covers all of them.
              </Notice>
            )}
            <div className="cur-put">
              {open.length > 0 && kept && (
                <Button
                  variant="primary"
                  busy={busy === 'remove'}
                  blockedReason={picked.length > 0 ? null : 'Choose a document first.'}
                  onClick={() =>
                    void change(
                      'remove',
                      () =>
                        unwrap(
                          engine.POST('/api/v1/curation/duplicates/groups/{group_id}/removals', {
                            params: { path: { group_id: group.id } },
                            body: {
                              kept_document_id: kept.document_id,
                              document_ids: picked.map((row) => row.document_id),
                            },
                          }),
                        ),
                      `${plural(picked.length, 'document', 'documents')} removed.`,
                    )
                  }
                >
                  {`Remove ${plural(picked.length, 'document', 'documents')}`}
                </Button>
              )}
              {group.suggested + group.look > 0 && (
                <Button
                  busy={busy === 'all'}
                  onClick={() =>
                    void change(
                      'all',
                      () =>
                        unwrap(
                          engine.POST('/api/v1/curation/duplicates/groups/{group_id}/keep-all', {
                            params: { path: { group_id: group.id } },
                          }),
                        ),
                      'All documents of this group stay.',
                    )
                  }
                >
                  Keep them all
                </Button>
              )}
              {group.removed > 0 && (
                <Button
                  busy={busy === 'undo'}
                  onClick={() =>
                    void change(
                      'undo',
                      () =>
                        unwrap(
                          engine.POST('/api/v1/curation/duplicates/undo', {
                            body: { project_id: projectId, group_id: group.id },
                          }),
                        ),
                      'The removed documents of this group are back.',
                    )
                  }
                >
                  Undo the removal
                </Button>
              )}
            </div>
          </div>
        );
      }}
    </Load>
  );
}

function Place({ row }: { row: Copy }) {
  return (
    <span className="cur-type">
      {[row.source_name, row.path, row.modified_at && formatDateTime(row.modified_at)]
        .filter(Boolean)
        .join(', ')}
    </span>
  );
}

/** The other text next to the one that stays. What differs is marked and also said in words. */
function Difference({ kept, other }: { kept: Copy; other: Copy }) {
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/curation/duplicates/difference', {
          params: { query: { one_id: kept.document_id, two_id: other.document_id } },
          signal,
        }),
      ),
    [kept.document_id, other.document_id],
  );
  return (
    <Load state={state} loadingLabel="Comparing the texts">
      {({ segments, cut_short }) => {
        const differences = segments.filter((row) => row.side !== 'both');
        const important = differences.filter((row) => row.matters);
        return (
          <section>
            <h4>
              {differences.length === 0
                ? 'The texts are the same'
                : `${plural(differences.length, 'difference', 'differences')}`}
            </h4>
            {important.length > 0 && (
              <Notice tone="warn" title="A number or a “not” is different.">
                {important
                  .map((row) => `“${row.text}” (${row.side === 'one' ? 'stays' : 'other'})`)
                  .join(', ')}
              </Notice>
            )}
            {differences.length > 0 && (
              <p className="nx-hint">
                <del>Only in the one that stays</del> <ins>Only in the other one</ins>
              </p>
            )}
            <p className="cur-text">
              {segments.map((row, place) => {
                const key = `${place}`;
                if (row.side === 'both') return <span key={key}>{row.text}</span>;
                const className = row.matters ? 'cur-matters' : undefined;
                return row.side === 'one' ? (
                  <del key={key} className={className}>
                    {row.text}
                  </del>
                ) : (
                  <ins key={key} className={className}>
                    {row.text}
                  </ins>
                );
              })}
            </p>
            {cut_short && <p className="nx-hint">Only the beginning is compared here.</p>}
          </section>
        );
      }}
    </Load>
  );
}
