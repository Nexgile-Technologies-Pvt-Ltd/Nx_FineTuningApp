import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  ErrorState,
  Load,
  Notice,
  PageHeader,
  plural,
  type Problem,
  SelectField,
  TextField,
  toProblem,
  useRequest,
  useUnsavedChanges,
} from '@nexgile/ui';
import { useRef, useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../../app/engine';
import type { ScreenProps } from '../../../app/feature';
import { NoProject, pathTo, projectOf, Trail } from '../project';
import { type Mark, markFrom, marksOfValue, pieces, markedText, withMark } from './marks';

type SampleText = Schemas['PrivacySampleText'];
type Comparison = Schemas['PrivacySampleComparison'];

/** A person marks every value in one text, without seeing what the rules found. */
export function MarkScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const sampleId = props.params['id'] ?? '';
  const state = useRequest(
    async (signal) => {
      const query = { project_id: projectId ?? '' };
      const [sample, rules, measured] = await Promise.all([
        unwrap(
          engine.GET('/api/v1/curation/privacy/samples/{sample_id}', {
            params: { path: { sample_id: sampleId } },
            signal,
          }),
        ),
        unwrap(engine.GET('/api/v1/curation/privacy/rules', { params: { query }, signal })),
        unwrap(
          engine.GET('/api/v1/curation/privacy/measurements/latest', { params: { query }, signal }),
        ),
      ]);
      const finished = sample.sample.finished_at;
      // Only for a finished sample: before that it would lead the eye.
      const compared =
        finished && measured && measured.created_at >= finished
          ? (measured.comparisons.find((row) => row.sample_id === sampleId) ?? {
              sample_id: sampleId,
              missed: [],
              false_hits: [],
            })
          : null;
      return { sample, types: rules.types, compared };
    },
    [sampleId, projectId],
  );
  if (!projectId) return <NoProject />;
  return (
    <Load state={state} loadingLabel="Loading the text">
      {({ sample, types, compared }) => (
        <Marking projectId={projectId} sample={sample} types={types} compared={compared} />
      )}
    </Load>
  );
}

function Marking(props: {
  projectId: string;
  sample: SampleText;
  types: Schemas['PrivacyTypeInfo'][];
  compared: Comparison | null;
}) {
  const { projectId, sample, types, compared } = props;
  const { text } = sample;
  const navigate = useNavigate();
  const box = useRef<HTMLDivElement>(null);
  const [marks, setMarks] = useState<Mark[]>(sample.marks);
  const [type, setType] = useState(types[0]?.type ?? '');
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState<'save' | 'finish' | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [hint, setHint] = useState<string | null>(null);
  const [saved, setSaved] = useState(sample.marks);
  useUnsavedChanges(marks !== saved);
  const titles = new Map(types.map((row) => [row.type, row.title]));

  function add(found: readonly Mark[], none: string) {
    setHint(found.length === 0 ? none : null);
    if (found.length === 0) return;
    setMarks((now) => found.reduce<Mark[]>((all, mark) => withMark(all, mark), now));
    announce(`${plural(found.length, 'value', 'values')} marked.`);
  }

  function markSelection() {
    const selection = window.getSelection();
    const range = selection && selection.rangeCount > 0 ? selection.getRangeAt(0) : null;
    const node = box.current;
    if (!range || !node?.contains(range.commonAncestorContainer)) {
      add([], 'Select a value in the text first.');
      return;
    }
    const before = document.createRange();
    before.selectNodeContents(node);
    before.setEnd(range.startContainer, range.startOffset);
    const start = before.toString().length;
    const mark = markFrom(text, start, start + range.toString().length, type);
    add(mark ? [mark] : [], 'Select a value in the text first.');
    selection?.removeAllRanges();
  }

  async function save(finished: boolean) {
    setBusy(finished ? 'finish' : 'save');
    setProblem(null);
    try {
      await unwrap(
        engine.PUT('/api/v1/curation/privacy/samples/{sample_id}/marks', {
          params: { path: { sample_id: sample.sample.id } },
          body: { marks, finished },
        }),
      );
      setSaved(marks);
      if (finished) navigate(pathTo('/privacy/sample', projectId));
      else announce('Your marks are saved.');
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="nx-stack">
      <PageHeader title={sample.sample.document_name} trail={<Trail projectId={projectId} />}>
        Mark every name, address, number and secret in this text. One that you leave out counts as a
        false hit when the rules find it.
      </PageHeader>
      {compared && <Compared text={text} compared={compared} titles={titles} />}
      <Card title="Text">
        <div className="cur-mark-tools">
          <SelectField
            label="Type"
            value={type}
            onChange={setType}
            options={types.map((row) => ({ value: row.type, label: row.title }))}
          />
          <Button
            icon="edit"
            // Keep the selection in the text when the pointer goes down on the button.
            onMouseDown={(event) => event.preventDefault()}
            onClick={markSelection}
          >
            Mark the selected text
          </Button>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              const found = marksOfValue(text, value, type);
              add(found, `“${value.trim()}” does not stand in the text like this.`);
              if (found.length > 0) setValue('');
            }}
          >
            <TextField
              label="Or type a value, to mark it everywhere"
              value={value}
              onChange={setValue}
              autoComplete="off"
              error={hint}
            />
            <Button type="submit">Mark this value</Button>
          </form>
        </div>
        <div ref={box} className="cur-text" dir="auto">
          {pieces(text, marks).map((part, index) =>
            part.mark ? (
              <mark key={index} data-type={titles.get(part.mark.type)}>
                {part.text}
              </mark>
            ) : (
              <span key={index}>{part.text}</span>
            ),
          )}
        </div>
      </Card>
      <Card title={`Marks (${marks.length})`}>
        {marks.length === 0 ? (
          <p>Nothing is marked yet. A text without personal data is a good sample too.</p>
        ) : (
          <ul className="cur-plain">
            {marks.map((mark) => (
              <li key={mark.start}>
                <bdi>{markedText(text, mark)}</bdi>{' '}
                <span className="nx-hint">{titles.get(mark.type)}</span>{' '}
                <Button
                  size="small"
                  variant="quiet"
                  icon="trash"
                  aria-label={`Remove the mark on ${markedText(text, mark)}`}
                  onClick={() => setMarks((now) => now.filter((it) => it !== mark))}
                >
                  Remove
                </Button>
              </li>
            ))}
          </ul>
        )}
        {problem && <ErrorState problem={problem} compact />}
        <div className="nx-form-buttons">
          <Button busy={busy === 'save'} onClick={() => void save(false)}>
            Save and go on later
          </Button>
          <Button variant="primary" busy={busy === 'finish'} onClick={() => void save(true)}>
            Every value is marked
          </Button>
        </div>
      </Card>
    </div>
  );
}

function Compared(props: {
  text: string;
  compared: Comparison;
  titles: ReadonlyMap<string, string>;
}) {
  const { text, compared, titles } = props;
  const list = (rows: readonly Mark[]) => (
    <ul>
      {rows.map((row, index) => (
        <li key={index}>
          <bdi>{markedText(text, row)}</bdi> ({titles.get(row.type) ?? row.type})
        </li>
      ))}
    </ul>
  );
  if (compared.missed.length === 0 && compared.false_hits.length === 0) {
    return <Notice tone="good" title="The rules found exactly what you marked." />;
  }
  return (
    <Notice tone="warn" title="The rules and your marks differ.">
      {compared.missed.length > 0 && (
        <>
          <p>The rules missed these. A word list or a pattern of your own can find them:</p>
          {list(compared.missed)}
        </>
      )}
      {compared.false_hits.length > 0 && (
        <>
          <p>The rules found these, and you did not mark them. Add the mark, or an exception:</p>
          {list(compared.false_hits)}
        </>
      )}
    </Notice>
  );
}
