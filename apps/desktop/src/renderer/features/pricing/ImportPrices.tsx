/** Import prices from a CSV file: choose the file, look at what would happen, then save. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  CheckboxField,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  FileDrop,
  formatNumber,
  Load,
  Notice,
  plural,
  type Problem,
  StatusLabel,
  TextField,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';

type Row = Schemas['ImportRowView'];

const MAX_BYTES = 5_000_000;
/** So many wrong lines are listed. A file with more has one mistake on every line. */
const SHOWN = 10;

const STATE = {
  new: <StatusLabel tone="good">New</StatusLabel>,
  already_there: <StatusLabel tone="quiet">Already there</StatusLabel>,
  needs_choice: <StatusLabel tone="warn">Your choice</StatusLabel>,
  refused: <StatusLabel tone="bad">Cannot be read</StatusLabel>,
} satisfies Record<Row['state'], React.ReactNode>;

export function ImportPrices(props: { onSaved: () => void; onCancel: () => void }) {
  const [file, setFile] = useState<{ name: string; text: string } | null>(null);
  const template = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/pricing/import-template', { signal })),
    [],
  );
  if (file) return <Preview file={file} onBack={() => setFile(null)} {...props} />;
  return (
    <div className="nx-stack">
      <FileDrop
        label="A CSV file with one price on each line"
        accept={['.csv']}
        maxBytes={MAX_BYTES}
        multiple={false}
        onFiles={([chosen]) => {
          if (chosen) void chosen.text().then((text) => setFile({ name: chosen.name, text }));
        }}
      />
      <Load state={template} loadingLabel="Loading the column names">
        {(data) => (
          <div className="nx-stack">
            <p>
              The first line has these column names. Leave a column empty when it does not apply.
            </p>
            <p>
              <code>{data.text.trim().replaceAll(',', ', ')}</code>
            </p>
            <a
              download={data.file_name}
              href={`data:text/csv;charset=utf-8,${encodeURIComponent(data.text)}`}
            >
              Save an empty file with these columns
            </a>
          </div>
        )}
      </Load>
    </div>
  );
}

function Preview(props: {
  file: { name: string; text: string };
  onBack: () => void;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const { text } = props.file;
  const [replace, setReplace] = useState<ReadonlySet<number>>(new Set());
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const preview = useRequest(
    (signal) =>
      unwrap(
        engine.POST('/api/v1/pricing/import-preview', {
          body: { text, replace_lines: [], reason: '' },
          signal,
        }),
      ),
    [text],
  );

  async function save() {
    setBusy(true);
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/pricing/imports', {
          body: { text, replace_lines: [...replace], reason: reason.trim() },
        }),
      );
      props.onSaved();
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(false);
    }
  }

  const columns: Array<Column<Row>> = [
    { id: 'lines', header: 'Line', cell: (row) => row.lines.join(', '), minWidth: 4, grow: 0 },
    { id: 'item', header: 'Model or GPU', cell: (row) => row.item || 'no data', minWidth: 10 },
    { id: 'state', header: 'What happens', cell: (row) => STATE[row.state], minWidth: 9 },
    { id: 'new', header: 'Price in the file', cell: (row) => row.summary, minWidth: 14, grow: 2 },
    {
      id: 'old',
      header: 'Price in the book',
      minWidth: 16,
      grow: 3,
      cell: (row) => {
        const [line] = row.lines;
        if (row.state !== 'needs_choice' || line === undefined) return row.existing?.summary ?? '';
        return (
          <CheckboxField
            label={`Replace ${row.existing?.summary}`}
            checked={replace.has(line)}
            onChange={(on) => {
              const next = new Set(replace);
              if (on) next.add(line);
              else next.delete(line);
              setReplace(next);
            }}
          />
        );
      },
    },
  ];

  return (
    <Load
      state={preview}
      loadingLabel="Reading the file"
      isEmpty={(data) => data.rows.length === 0}
      whenEmpty={<EmptyState title="This file has no prices" />}
    >
      {({ rows }) => {
        const refused = rows.filter((row) => row.state === 'refused');
        const saved = rows.filter((row) => row.state === 'new').length + replace.size;
        const blocked = refused.length
          ? `${plural(refused.length, 'price', 'prices')} cannot be read. Correct the file, then choose it again.`
          : saved === 0
            ? 'Nothing in this file is new.'
            : replace.size > 0 && !reason.trim()
              ? 'Write down why the old prices are replaced.'
              : null;
        return (
          <div className="nx-stack">
            <p>
              “{props.file.name}” has {plural(rows.length, 'price', 'prices')}. Nothing is saved
              yet.
            </p>
            {refused.length > 0 && (
              <Notice tone="bad" title="Correct these lines, then choose the file again.">
                <ul>
                  {refused.slice(0, SHOWN).map((row) => (
                    <li key={row.lines[0]}>
                      Line {row.lines.join(', ')}: {row.problem} {row.next_step}
                    </li>
                  ))}
                </ul>
                {refused.length > SHOWN && `And ${formatNumber(refused.length - SHOWN)} more.`}
              </Notice>
            )}
            <DataTable
              label="Prices in the file"
              columns={columns}
              rows={rows}
              rowId={(row) => String(row.lines[0])}
              maxHeight="20rem"
            />
            {replace.size > 0 && (
              <TextField
                label="Why are the old prices replaced?"
                value={reason}
                maxLength={1000}
                onChange={setReason}
              />
            )}
            {problem && <ErrorState problem={problem} compact />}
            <div className="nx-form-buttons">
              <Button onClick={props.onBack}>Choose another file</Button>
              <Button
                variant="primary"
                busy={busy}
                blockedReason={blocked}
                onClick={() => void save()}
              >
                {`Import ${plural(saved, 'price', 'prices')}`}
              </Button>
            </div>
          </div>
        );
      }}
    </Load>
  );
}
