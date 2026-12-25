import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  ErrorState,
  FileDrop,
  formatNumber,
  KeyValueList,
  LoadingState,
  Notice,
  plural,
  type Problem,
  SelectField,
  toProblem,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { engine } from '../../../app/engine';
import type { Run } from '../requests';

type Preview = Schemas['ConceptImportPreview'];
type Columns = Schemas['ConceptColumns'];
interface Chosen {
  name: string;
  data: string;
}

const ENDINGS = ['.csv', '.tsv', '.txt', '.ttl', '.rdf', '.owl', '.xml', '.nt', '.n3'];
const LARGEST = 20_000_000;
const COLUMNS: Array<{ key: keyof Columns; label: string }> = [
  { key: 'term', label: 'Term' },
  { key: 'id', label: 'Identifier' },
  { key: 'definition', label: 'Definition' },
  { key: 'synonyms', label: 'Other names' },
  { key: 'broader', label: 'Term above it' },
  { key: 'is_a', label: 'Is a kind of' },
  { key: 'part_of', label: 'Is a part of' },
  { key: 'related', label: 'Goes with' },
  { key: 'language', label: 'Language' },
  { key: 'translations', label: 'Name in other languages' },
  { key: 'hidden_names', label: 'Hidden names' },
];

/** Takes a glossary, a SKOS or an OWL file. Nothing is saved before the person has seen what is in it. */
export function ImportCard(props: {
  projectId: string;
  blockedReason: string | null;
  onImported: (run: Run) => void;
}) {
  const { projectId, blockedReason, onImported } = props;
  const [file, setFile] = useState<Chosen | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  async function open(chosen: File) {
    setDone(null);
    setProblem(null);
    try {
      setFile({ name: chosen.name, data: await asBase64(chosen) });
    } catch (error) {
      setProblem(toProblem(error));
    }
  }
  return (
    <Card title="Import a map or a glossary">
      {done && (
        <Notice tone="good" title={done}>
          Look through the entries in the list, and confirm what is right.
        </Notice>
      )}
      {problem && <ErrorState problem={problem} compact />}
      {file ? (
        <Shown
          projectId={projectId}
          file={file}
          blockedReason={blockedReason}
          onBack={() => setFile(null)}
          onImported={(run, words) => {
            setFile(null);
            setDone(words);
            announce(words);
            onImported(run);
          }}
        />
      ) : (
        <FileDrop
          label="A CSV table, SKOS or OWL"
          accept={ENDINGS}
          maxBytes={LARGEST}
          multiple={false}
          onFiles={([chosen]) => {
            if (chosen) void open(chosen);
          }}
        >
          The app reads only this file. It never opens other files or addresses that are named in
          it.
        </FileDrop>
      )}
    </Card>
  );
}

function Shown(props: {
  projectId: string;
  file: Chosen;
  blockedReason: string | null;
  onBack: () => void;
  onImported: (run: Run, words: string) => void;
}) {
  const { projectId, file, blockedReason, onBack, onImported } = props;
  const [columns, setColumns] = useState<Columns | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [saving, setSaving] = useState(false);
  const title = useRef<HTMLHeadingElement>(null);
  // The button that was pressed is gone, so the keyboard goes on here.
  useEffect(() => title.current?.focus(), []);
  useEffect(() => {
    const controller = new AbortController();
    unwrap(
      engine.POST('/api/v1/curation/map/imports/preview', {
        body: { project_id: projectId, ...file, columns },
        signal: controller.signal,
      }),
    ).then(
      (found) => {
        if (controller.signal.aborted) return;
        setPreview(found);
        setProblem(null);
      },
      (error: unknown) => {
        if (!controller.signal.aborted) setProblem(toProblem(error));
      },
    );
    return () => controller.abort();
  }, [projectId, file, columns]);
  async function save() {
    setSaving(true);
    setProblem(null);
    try {
      const taken = await unwrap(
        engine.POST('/api/v1/curation/map/imports', {
          body: { project_id: projectId, ...file, columns },
        }),
      );
      onImported(
        taken.run,
        `${plural(taken.new, 'new entry', 'new entries')}, ${formatNumber(taken.changed)} changed, ` +
          `${formatNumber(taken.as_before)} as before.`,
      );
    } catch (error) {
      setProblem(toProblem(error));
      setSaving(false);
    }
  }
  return (
    <section className="nx-stack" aria-label="What is in the file">
      <h3 ref={title} tabIndex={-1}>
        {file.name}
      </h3>
      {preview === null && problem === null && <LoadingState label="Reading the file" />}
      {preview?.table && (
        <ColumnChoice table={preview.table} onChange={(next) => setColumns(next)} />
      )}
      {preview && preview.terms > 0 && <InTheFile preview={preview} />}
      {preview?.table && preview.terms === 0 && (
        <Notice tone="warn" title="Which column has the terms?">
          Choose it above.
        </Notice>
      )}
      {problem && <ErrorState problem={problem} compact />}
      <div className="cur-put">
        <Button
          variant="primary"
          busy={saving}
          blockedReason={blockedReason ?? (preview?.terms ? null : 'No terms are found yet.')}
          onClick={() => void save()}
        >
          Import as drafts
        </Button>
        <Button onClick={onBack}>Choose another file</Button>
      </div>
    </section>
  );
}

function ColumnChoice(props: {
  table: NonNullable<Preview['table']>;
  onChange: (columns: Columns) => void;
}) {
  const { headers, rows, columns } = props.table;
  const options = [
    { value: 'none', label: 'Not in this file' },
    ...headers.map((name, place) => ({
      value: String(place),
      label: `${name || `Column ${formatNumber(place + 1)}`}${example(rows, place)}`,
    })),
  ];
  const chosen = (key: keyof Columns) => columns[key] ?? null;
  const field = ({ key, label }: (typeof COLUMNS)[number]) => (
    <SelectField
      key={key}
      label={label}
      value={chosen(key) === null ? 'none' : String(chosen(key))}
      onChange={(value) =>
        props.onChange({ ...columns, [key]: value === 'none' ? null : Number(value) })
      }
      options={options}
    />
  );
  return (
    <fieldset className="cur-pick">
      <legend>Which column has what</legend>
      <div className="cur-two">{COLUMNS.slice(0, 4).map(field)}</div>
      <details>
        <summary>Links and languages</summary>
        <div className="cur-two">{COLUMNS.slice(4).map(field)}</div>
      </details>
    </fieldset>
  );
}

function example(rows: string[][], place: number): string {
  const text = rows.map((row) => row[place] ?? '').find((cell) => cell.trim());
  if (!text) return '';
  return `, such as “${text.length > 30 ? `${text.slice(0, 30)}…` : text}”`;
}

function InTheFile({ preview }: { preview: Preview }) {
  return (
    <>
      <KeyValueList
        items={[
          { label: 'Terms', value: formatNumber(preview.terms) },
          { label: 'Other names', value: formatNumber(preview.names) },
          { label: 'Links', value: formatNumber(preview.links) },
          { label: 'Already in the map', value: formatNumber(preview.already_there) },
        ]}
      />
      <details>
        <summary>The first terms</summary>
        <ul>
          {preview.examples.map((term) => (
            <li key={`${term.identifier} ${term.text}`}>
              <strong>{term.text}</strong>
              {term.identifier && `, ${term.identifier}`}
              {term.definition && `: ${term.definition}`}
            </li>
          ))}
        </ul>
      </details>
      {preview.left_out.length > 0 && (
        <Notice tone="info" title="The app does not use everything in this file.">
          {`${preview.left_out.map((it) => `${it.what}: ${formatNumber(it.count)}`).join('. ')}.`}
        </Notice>
      )}
      {preview.refers_to.length > 0 && (
        <Notice tone="warn" title="The file names other files, and the app does not open them.">
          <p>To use them too, import each one yourself:</p>
          <ul>
            {preview.refers_to.map((address) => (
              <li key={address} className="cur-address">
                {address}
              </li>
            ))}
          </ul>
        </Notice>
      )}
    </>
  );
}

function asBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(reader.error ?? new Error('The file cannot be read.'));
    reader.onload = () => {
      const address = String(reader.result);
      resolve(address.slice(address.indexOf(',') + 1));
    };
    reader.readAsDataURL(file);
  });
}
