import type { Schemas } from '@nexgile/api-client';
import { Button, TextAreaField } from '@nexgile/ui';
import { useState } from 'react';
import {
  type AddedText,
  type Draft,
  type Passage,
  withAdded,
  withCell,
  withRemoved,
  withText,
} from './review';
import { passageWords } from './words';

const FIRST_ROWS = 30;

type Change = (change: (draft: Draft) => Draft) => void;

/** The text of a page with a box for each passage, so that a person can correct it. */
export function EditPassages(props: {
  page: Schemas['DocumentPage'];
  draft: Draft;
  change: Change;
  /** Null when the file has no places to show. */
  onChoose: ((passage: Passage) => void) | null;
}) {
  const { page, draft, change, onChoose } = props;
  const added = (after: string | null) =>
    draft.added.filter((one) => one.page === page.number && one.after === after);
  return (
    <div className="nx-stack">
      <AddText label="Add text at the top of the page" page={page.number} change={change} />
      <Added texts={added(null)} change={change} />
      <ol className="sources-passages">
        {page.passages.map((passage) => {
          const isRemoved = draft.removed.includes(passage.id);
          const number = passage.index + 1;
          return (
            <li key={passage.id} className="sources-passage" data-kind={passage.kind}>
              {onChoose ? (
                <Button
                  size="small"
                  variant="quiet"
                  aria-label={`Show passage ${number} on the page`}
                  onClick={() => onChoose(passage)}
                >
                  {number}
                </Button>
              ) : (
                <span className="sources-passage-note">{number}</span>
              )}
              <div className="nx-stack">
                {isRemoved ? (
                  <p>
                    This passage is taken out: <s dir="auto">{passage.text}</s>
                  </p>
                ) : (
                  <Box passage={passage} draft={draft} change={change} onChoose={onChoose} />
                )}
                <div className="nx-row">
                  <Button
                    size="small"
                    variant="quiet"
                    aria-label={isRemoved ? `Keep passage ${number}` : `Take passage ${number} out`}
                    onClick={() => change((old) => withRemoved(old, passage, !isRemoved))}
                  >
                    {isRemoved ? 'Keep it' : 'Take out'}
                  </Button>
                  <AddText
                    label="Add text below"
                    spoken={`Add text below passage ${number}`}
                    page={page.number}
                    after={passage.id}
                    change={change}
                  />
                </div>
                <Added texts={added(passage.id)} change={change} />
              </div>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

function Box(props: {
  passage: Passage;
  draft: Draft;
  change: Change;
  onChoose: ((passage: Passage) => void) | null;
}) {
  const { passage, draft, change, onChoose } = props;
  if (passage.table) return <Cells passage={passage} draft={draft} change={change} />;
  const text = draft.texts[passage.id] ?? passage.text;
  const name = passage.form_field?.name;
  return (
    <TextAreaField
      label={`Passage ${passage.index + 1}, ${passageWords(passage)}`}
      {...(name ? { hint: `Leave “${name}:” at the start, so that it stays a field.` } : {})}
      rows={Math.min(12, Math.max(1, Math.ceil(text.length / 60), text.split('\n').length))}
      value={text}
      onChange={(value) => change((old) => withText(old, passage, value))}
      onFocus={() => onChoose?.(passage)}
    />
  );
}

function Cells({ passage, draft, change }: { passage: Passage; draft: Draft; change: Change }) {
  const [all, setAll] = useState(false);
  const { table } = passage;
  if (!table) return null;
  const shown = all ? table.rows : Math.min(table.rows, FIRST_ROWS);
  const rows: (typeof table.cells)[] = Array.from({ length: shown }, () => []);
  for (const cell of table.cells) rows[cell.row]?.push(cell);
  const changed = draft.cells[passage.id] ?? {};
  return (
    <div className="nx-stack">
      <div className="sources-table">
        <table aria-label={`Passage ${passage.index + 1}, table`}>
          <tbody>
            {rows.map((cells, row) => (
              <tr key={row}>
                {cells.map((cell) => {
                  const place = `${cell.row}-${cell.column}`;
                  return (
                    <td
                      key={cell.column}
                      colSpan={cell.column_span}
                      rowSpan={Math.min(cell.row_span, shown - row)}
                    >
                      <input
                        className="nx-input"
                        dir="auto"
                        aria-label={`Row ${cell.row + 1}, column ${cell.column + 1}`}
                        value={changed[place] ?? cell.text}
                        onChange={({ target }) =>
                          change((old) => withCell(old, passage, place, target.value))
                        }
                      />
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {shown < table.rows && (
        <div>
          <Button size="small" onClick={() => setAll(true)}>
            {`Show all ${table.rows} rows`}
          </Button>
        </div>
      )}
    </div>
  );
}

function AddText(props: {
  label: string;
  /** What a screen reader says, when the label alone does not say where. */
  spoken?: string;
  page: number;
  after?: string;
  change: Change;
}) {
  const { label, spoken, page, after = null, change } = props;
  return (
    <div>
      <Button
        size="small"
        variant="quiet"
        icon="add"
        {...(spoken ? { 'aria-label': spoken } : {})}
        onClick={() => change((old) => withAdded(old, page, after))}
      >
        {label}
      </Button>
    </div>
  );
}

function Added({ texts, change }: { texts: readonly AddedText[]; change: Change }) {
  return texts.map(({ key, text }) => (
    <div key={key} className="nx-stack">
      <TextAreaField
        label="Added text"
        rows={2}
        value={text}
        onChange={(value) =>
          change((old) => ({
            ...old,
            added: old.added.map((one) => (one.key === key ? { ...one, text: value } : one)),
          }))
        }
      />
      <div>
        <Button
          size="small"
          variant="quiet"
          onClick={() =>
            change((old) => ({ ...old, added: old.added.filter((one) => one.key !== key) }))
          }
        >
          Do not add it
        </Button>
      </div>
    </div>
  ));
}
