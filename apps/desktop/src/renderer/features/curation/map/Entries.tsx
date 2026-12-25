import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  ConfirmDialog,
  DataTable,
  EmptyState,
  ErrorState,
  formatNumber,
  plural,
  TextField,
  SelectField,
  SidePanel,
  StatusLabel,
  Toolbar,
  useCursorRows,
} from '@nexgile/ui';
import { useDeferredValue, useState } from 'react';
import { engine } from '../../../app/engine';
import { asPage } from '../requests';
import { useOne } from '../useOne';
import { AddTerm } from './AddTerm';
import { OneEntry } from './OneEntry';
import {
  countIn,
  decide,
  type Entry,
  entryText,
  type Filter,
  foundText,
  KINDS,
  type Kind,
  type Overview,
  type State,
  STATES,
  StateLabel,
  sureText,
} from './words';

type Decided = { changed: number; in_loop: number };
type Which = 'all' | 'found' | 'not_found' | 'changed';

/** The entries to review, the least certain first. */
export function Entries(props: { projectId: string; overview: Overview; onChanged: () => void }) {
  const { projectId, overview, onChanged } = props;
  const [state, setState] = useState<State | 'all'>('draft');
  const [kind, setKind] = useState<Kind | 'all'>('all');
  const [which, setWhich] = useState<Which>('all');
  const [typed, setTyped] = useState('');
  const text = useDeferredValue(typed.trim());
  const [open, setOpen] = useState<{ id: string; title: string } | null>(null);
  const [adding, setAdding] = useState(false);
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [all, setAll] = useState(false);
  const filter: Filter = {
    kinds: kind === 'all' ? [] : [kind],
    states: state === 'all' ? [] : [state],
    found: which === 'found' ? 'yes' : which === 'not_found' ? 'no' : null,
    changed: which === 'changed',
    text,
  };
  const rows = useCursorRows<Entry>(
    ({ cursor, limit, signal }) =>
      asPage(
        unwrap(
          engine.GET('/api/v1/curation/map/entries', {
            params: {
              query: {
                project_id: projectId,
                limit,
                ...(cursor ? { cursor } : {}),
                ...(kind === 'all' ? {} : { kind: [kind] }),
                ...(state === 'all' ? {} : { state: [state] }),
                ...(filter.found ? { found: filter.found } : {}),
                changed: which === 'changed',
                text,
              },
            },
            signal,
          }),
        ),
      ),
    [projectId, JSON.stringify(filter)],
    100,
  );
  function changed() {
    setSelected(new Set());
    rows.reload();
    onChanged();
  }
  const { busy, problem, run } = useOne(changed);
  const decideSome = (wanted: State) =>
    run(
      wanted,
      () => decide(projectId, [...selected].slice(0, 200), wanted),
      (it) => told(it, wanted),
    );
  const columns: Array<Column<Entry>> = [
    {
      id: 'entry',
      header: 'Entry',
      cell: (row) => entryText(row),
      minWidth: 16,
      grow: 5,
    },
    { id: 'kind', header: 'Kind', cell: (row) => KINDS[row.kind], minWidth: 7 },
    { id: 'sure', header: 'How sure', cell: sureText, minWidth: 7 },
    { id: 'found', header: 'In the documents', cell: foundText, minWidth: 9 },
    { id: 'state', header: 'State', cell: (row) => <StateLabel state={row.state} />, minWidth: 8 },
    {
      id: 'notes',
      header: 'Notes',
      cell: (row) =>
        row.reason ? (
          <StatusLabel tone="warn">Changed since</StatusLabel>
        ) : row.same_name ? (
          'Two meanings'
        ) : (
          ''
        ),
      minWidth: 9,
    },
  ];
  const nothing = overview.counts.length === 0;
  const shown = state === 'all' ? 'entries' : `“${STATES[state].label}” entries`;
  return (
    <Card
      title="Entries"
      actions={
        <Button icon="add" onClick={() => setAdding(true)}>
          Add a term
        </Button>
      }
    >
      <p>The entries that the app is least sure of come first. Open one to read its passages.</p>
      <Toolbar label="Filters">
        <SelectField<State | 'all'>
          label="State"
          value={state}
          onChange={setState}
          options={[
            ...(['draft', 'confirmed', 'rejected'] as const).map((value) => ({
              value,
              label: `${STATES[value].label} (${formatNumber(countIn(overview, value))})`,
            })),
            { value: 'all', label: 'All states' },
          ]}
        />
        <SelectField<Kind | 'all'>
          label="Kind"
          value={kind}
          onChange={setKind}
          options={[
            { value: 'all', label: 'All kinds' },
            { value: 'term', label: 'Terms' },
            { value: 'synonym', label: 'Other names' },
            { value: 'link', label: 'Links' },
          ]}
        />
        <SelectField<Which>
          label="Show"
          value={which}
          onChange={setWhich}
          options={[
            { value: 'all', label: 'Everything' },
            { value: 'found', label: 'Found in the documents' },
            { value: 'not_found', label: 'Not found in the documents' },
            { value: 'changed', label: 'Changed since' },
          ]}
        />
        <TextField label="Search the entries" value={typed} onChange={setTyped} />
        {state !== 'confirmed' && !nothing && (
          <Button onClick={() => setAll(true)}>Confirm all of these</Button>
        )}
      </Toolbar>
      {problem && <ErrorState problem={problem} compact />}
      <DataTable
        label="Entries of the map"
        columns={columns}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={(row) => setOpen({ id: row.id, title: entryText(row) })}
        selected={selected}
        onSelectedChange={setSelected}
        selectionActions={
          <>
            <Button
              size="small"
              variant="primary"
              busy={busy === 'confirmed'}
              onClick={() => void decideSome('confirmed')}
            >
              Confirm
            </Button>
            <Button
              size="small"
              busy={busy === 'rejected'}
              onClick={() => void decideSome('rejected')}
            >
              Reject
            </Button>
          </>
        }
        whenEmpty={
          <EmptyState title={nothing ? 'There are no entries yet' : 'No entry matches'}>
            {nothing && 'Draft the map, import a file, or add a term.'}
          </EmptyState>
        }
      />
      <ConfirmDialog
        open={all}
        title="Confirm all of these?"
        confirmLabel="Confirm all"
        onClose={() => setAll(false)}
        onConfirm={async () => {
          await run(
            'all',
            () =>
              unwrap(
                engine.POST('/api/v1/curation/map/decisions/all', {
                  body: { project_id: projectId, filter, state: 'confirmed' },
                }),
              ),
            (it) => told(it, 'confirmed'),
          );
          setAll(false);
        }}
      >
        <p>
          {`This confirms all ${shown} that the filters show now, also those further down the list. `}
          Do this only for a list that somebody has checked before, such as the glossary of your
          company. You can take each entry back.
        </p>
      </ConfirmDialog>
      <SidePanel
        open={open !== null}
        title={open?.title ?? ''}
        size="large"
        onClose={() => setOpen(null)}
      >
        {open && (
          <OneEntry
            key={open.id}
            id={open.id}
            projectId={projectId}
            onChanged={changed}
            onOpen={(entry) => setOpen(entry && { id: entry.id, title: entryText(entry) })}
          />
        )}
      </SidePanel>
      <AddTerm
        open={adding}
        projectId={projectId}
        onClose={() => setAdding(false)}
        onAdded={() => {
          setAdding(false);
          changed();
        }}
      />
    </Card>
  );
}

function told({ changed, in_loop }: Decided, state: State): string {
  const words = { confirmed: 'confirmed', rejected: 'rejected', draft: 'open again' }[state];
  const done = `${plural(changed, 'entry is', 'entries are')} ${words}.`;
  return in_loop === 0
    ? done
    : `${done} ${plural(in_loop, 'link goes', 'links go')} round in a circle and must be solved first.`;
}
