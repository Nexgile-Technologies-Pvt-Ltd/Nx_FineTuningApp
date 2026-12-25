/** "About": the licence of every part from outside that is in the app (NFR-10). */
import type { Schemas } from '@nexgile/api-client';
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CodeView,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  formatNumber,
  KeyValueList,
  Load,
  SearchField,
  Toolbar,
  useRequest,
} from '@nexgile/ui';
import { useMemo, useState } from 'react';
import { engine } from '../../app/engine';

type Part = Schemas['LicencePart'];

const columns: ReadonlyArray<Column<Part>> = [
  { id: 'name', header: 'Part', cell: (row) => row.name, minWidth: 14, grow: 3 },
  { id: 'version', header: 'Version', cell: (row) => row.version || '–', minWidth: 7 },
  {
    id: 'licence',
    header: 'Licence',
    cell: (row) => row.licence || (row.has_text ? 'See its text' : 'Not named'),
    minWidth: 9,
    grow: 2,
  },
  { id: 'found_in', header: 'Found in', cell: (row) => row.found_in, minWidth: 10, grow: 1 },
];

export function LicencesCard() {
  const [shown, setShown] = useState(false);
  return (
    <Card title="Licences of other makers">
      <p>
        This app contains software of other makers. Each part has its own licence. The workspace is
        encrypted with SQLCipher, copyright © 2008–2024 ZETETIC LLC. All rights reserved.
      </p>
      {shown ? <Licences /> : <Button onClick={() => setShown(true)}>Show all licences</Button>}
    </Card>
  );
}

function Licences() {
  const list = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/licences', { signal })),
    [],
  );
  return (
    <Load state={list} loadingLabel="Collecting the licences">
      {(parts) => <PartsTable parts={parts} />}
    </Load>
  );
}

function PartsTable({ parts }: { parts: readonly Part[] }) {
  const [search, setSearch] = useState('');
  const [open, setOpen] = useState<Part | null>(null);
  const found = useMemo(() => {
    const words = search.toLowerCase().split(/\s+/).filter(Boolean);
    return parts.filter((part) => {
      const text = `${part.name} ${part.licence} ${part.found_in}`.toLowerCase();
      return words.every((word) => text.includes(word));
    });
  }, [parts, search]);
  return (
    <>
      <Toolbar label="Find a part">
        <SearchField
          label="Search in parts and licences"
          placeholder="Search in parts and licences"
          value={search}
          onChange={setSearch}
        />
        <span role="status">
          {formatNumber(found.length)} of {formatNumber(parts.length)} parts
        </span>
      </Toolbar>
      <DataTable
        label="Parts of other makers"
        columns={columns}
        rows={found}
        rowId={(row) => String(row.number)}
        onOpenRow={setOpen}
        maxHeight="24rem"
        whenEmpty={<EmptyState title="No part fits">Try fewer words.</EmptyState>}
      />
      {open && <PartDialog part={open} onClose={() => setOpen(null)} />}
    </>
  );
}

function PartDialog({ part, onClose }: { part: Part; onClose: () => void }) {
  return (
    <Dialog open title={part.name} size="large" onClose={onClose}>
      <KeyValueList
        items={[
          { label: 'Version', value: part.version || 'Not listed' },
          { label: 'Licence', value: part.licence || 'Not named' },
          { label: 'Found in', value: part.found_in },
          ...(part.url
            ? [
                {
                  label: 'Page',
                  value: (
                    <a href={part.url} target="_blank" rel="noreferrer">
                      {part.url}
                    </a>
                  ),
                },
              ]
            : []),
        ]}
      />
      {part.has_text ? <PartText part={part} /> : <NoText part={part} />}
    </Dialog>
  );
}

function NoText({ part }: { part: Part }) {
  return part.found_in.startsWith('The app') ? (
    <p>Its maker sends no licence text with it.</p>
  ) : (
    <p>This part is not in the app. Its licence text comes with the add-on pack.</p>
  );
}

function PartText({ part }: { part: Part }) {
  const text = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/security/licences/{number}', {
          params: { path: { number: part.number } },
          signal,
        }),
      ),
    [part.number],
  );
  return (
    <Load state={text} loadingLabel="Opening the text">
      {(data) => <CodeView label="Licence text" text={data.text} />}
    </Load>
  );
}
