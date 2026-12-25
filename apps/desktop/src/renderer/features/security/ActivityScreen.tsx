/** The activity log: search it, check it, and take it along as a file (ADM-4). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Notice,
  type Problem,
  SearchField,
  SelectField,
  SidePanel,
  StatusLabel,
  Toolbar,
  toProblem,
  useCursorRows,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { useRights } from './rights';
import { SecurityFrame } from './SecurityFrame';
import { actionWords, CATEGORIES, type Category, detailWords, type Entry, RESULTS } from './words';

const columns: Array<Column<Entry>> = [
  {
    id: 'number',
    header: 'No.',
    cell: (row) => formatNumber(row.number),
    align: 'end',
    minWidth: 4,
    grow: 0,
  },
  { id: 'at', header: 'Time', cell: (row) => formatDateTime(row.at), minWidth: 11 },
  { id: 'actor', header: 'Who', cell: (row) => row.actor },
  { id: 'action', header: 'What', cell: (row) => actionWords(row.action), minWidth: 12, grow: 2 },
  { id: 'object', header: 'Object', cell: (row) => detailWords(row.object_type) },
  { id: 'category', header: 'Kind', cell: (row) => CATEGORIES[row.category], minWidth: 10 },
  {
    id: 'result',
    header: 'Result',
    cell: (row) => (
      <StatusLabel tone={RESULTS[row.result].tone}>{RESULTS[row.result].words}</StatusLabel>
    ),
    minWidth: 7,
  },
];

type Check = Schemas['ActivityLogCheck'];

export function ActivityScreen() {
  const [text, setText] = useState('');
  const [category, setCategory] = useState<Category | 'all'>('all');
  const [open, setOpen] = useState<Entry | null>(null);
  const [busy, setBusy] = useState<'check' | 'csv' | 'jsonl' | null>(null);
  const [check, setCheck] = useState<Check | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);

  const can = useRights();

  const filter = {
    ...(text.trim() && { text: text.trim() }),
    ...(category !== 'all' && { category: [category] }),
  };
  const rows = useCursorRows<Entry>(
    async ({ cursor, limit, signal }) => {
      const query = { ...filter, limit, ...(cursor && { cursor }) };
      const page = await unwrap(
        engine.GET('/api/v1/security/activity', { params: { query }, signal }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [text, category],
  );

  async function run(what: 'check' | 'csv' | 'jsonl') {
    setBusy(what);
    setProblem(null);
    try {
      if (what === 'check') {
        const found = await unwrap(engine.GET('/api/v1/security/activity/check'));
        setCheck(found);
        announce(found.intact ? 'The log is intact.' : 'The log was changed.');
      } else {
        const content = await unwrap(
          engine.GET('/api/v1/security/activity/export', {
            params: { query: { ...filter, format: what } },
            parseAs: 'text',
          }),
        );
        // Reading an answer as text drops the mark that tells a spreadsheet it is UTF-8.
        const mark = what === 'csv' ? '\ufeff' : '';
        save(`activity-log.${what}`, mark + String(content).replace(/^\ufeff/, ''));
        rows.reload();
      }
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(null);
    }
  }

  const filtered = Object.keys(filter).length > 0;
  return (
    <SecurityFrame
      active="/security"
      can={can}
      actions={
        <>
          {can('look', null) && (
            <Button icon="check" busy={busy === 'check'} onClick={() => run('check')}>
              Check the log
            </Button>
          )}
          <Button icon="download" busy={busy === 'csv'} onClick={() => run('csv')}>
            Export for a spreadsheet
          </Button>
          <Button icon="download" busy={busy === 'jsonl'} onClick={() => run('jsonl')}>
            Export as proof
          </Button>
        </>
      }
    >
      {problem && <ErrorState problem={problem} />}
      {check && <CheckResult check={check} />}
      <Toolbar label="Filters">
        <SearchField
          label="Search the log"
          placeholder="Search the log"
          value={text}
          onChange={setText}
        />
        <SelectField<Category | 'all'>
          label="Kind"
          value={category}
          onChange={setCategory}
          options={[
            { value: 'all', label: 'All kinds' },
            ...(Object.keys(CATEGORIES) as Category[]).map((value) => ({
              value,
              label: CATEGORIES[value],
            })),
          ]}
        />
      </Toolbar>
      <DataTable
        label="Activity log"
        columns={columns}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={setOpen}
        whenEmpty={
          filtered ? (
            <EmptyState
              title="No entry matches"
              action={
                <Button
                  onClick={() => {
                    setText('');
                    setCategory('all');
                  }}
                >
                  Clear the filters
                </Button>
              }
            />
          ) : (
            <EmptyState title="Nothing has happened yet">
              Each change in this workspace leaves an entry here: jobs, tests, approvals,
              deployments and changed rules.
            </EmptyState>
          )
        }
      />
      <SidePanel open={open !== null} title="Entry" onClose={() => setOpen(null)} size="small">
        {open && <EntryDetails entry={open} />}
      </SidePanel>
    </SecurityFrame>
  );
}

function CheckResult({ check }: { check: Check }) {
  const end = check.last_entry && (
    <p>
      Last entry: number {formatNumber(check.last_entry.number)}, digest{' '}
      <code>{check.last_entry.digest}</code>
    </p>
  );
  if (check.intact) {
    return (
      <Notice tone="good" title={`All ${formatNumber(check.checked)} entries are intact.`}>
        <p>
          Nobody changed, removed or moved a single entry. This does not show that somebody replaced
          the whole log: the owner of this computer could do that. Keep an export in another place,
          and compare the number and the digest of the last entry.
        </p>
        {end}
      </Notice>
    );
  }
  return (
    <Notice
      tone="bad"
      title={`The log was changed outside the app, at entry ${formatNumber(check.first_damaged)}.`}
    >
      <p>
        {check.reason} The entries before it are intact. Compare them with an earlier export or a
        backup to see what is different.
      </p>
      {end}
    </Notice>
  );
}

function EntryDetails({ entry }: { entry: Entry }) {
  const details = Object.entries(entry.details).map(([key, value]) => ({
    label: detailWords(key),
    value: value === null ? 'no data' : String(value),
  }));
  return (
    <div className="nx-stack">
      <StatusLabel tone={RESULTS[entry.result].tone}>{RESULTS[entry.result].words}</StatusLabel>
      <KeyValueList
        items={[
          { label: 'What', value: actionWords(entry.action) },
          { label: 'Who', value: entry.actor },
          { label: 'Time', value: formatDateTime(entry.at, { seconds: true }) },
          { label: 'Kind', value: CATEGORIES[entry.category] },
          { label: 'Object', value: `${detailWords(entry.object_type)} ${entry.object_id}` },
          ...details,
          { label: 'Name of the action', value: entry.action },
          { label: 'Number', value: formatNumber(entry.number) },
          { label: 'Digest', value: <code>{entry.digest}</code> },
        ]}
      />
    </div>
  );
}

function save(name: string, text: string): void {
  const address = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = address;
  link.download = name;
  link.click();
  URL.revokeObjectURL(address);
}
