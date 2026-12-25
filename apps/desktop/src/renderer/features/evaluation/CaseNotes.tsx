/** Notes about a case: a remark, a wrong test case, or an idea for a new training example. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  Dialog,
  ErrorState,
  Form,
  formatDateTime,
  type Problem,
  Refusal,
  StatusLabel,
  TextAreaField,
  type Tone,
  toProblem,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';

export type CaseNote = Schemas['CaseNote'];
type Kind = Schemas['NoteKind'];

export const NOTE_WORDS: Record<Kind, { words: string; tone: Tone }> = {
  note: { words: 'Note', tone: 'quiet' },
  wrong_case: { words: 'The test case is wrong', tone: 'warn' },
  training_idea: { words: 'Idea for a new example', tone: 'info' },
};

const DIALOGS: Record<Kind, { title: string; label: string; hint: string; submit: string }> = {
  note: {
    title: 'Write a note',
    label: 'Note',
    hint: 'Everybody who opens this case sees it.',
    submit: 'Save the note',
  },
  wrong_case: {
    title: 'This test case is wrong',
    label: 'What is wrong with it?',
    hint: 'The result of this run stays as it is. Correct the case in the test set afterwards: that makes a new version, and marks the results that the mistake touched.',
    submit: 'Save',
  },
  training_idea: {
    title: 'Add to training',
    label: 'Your idea for a new, different example',
    hint: 'Keep the kind of question, and change the names, the numbers and the document.',
    submit: 'Keep the idea',
  },
};

export interface CaseNotesProps {
  runId: string;
  caseId: string;
  testSetId: string;
  notes: readonly CaseNote[];
  onChanged: () => void;
}

export function CaseNotes({ runId, caseId, testSetId, notes, onChanged }: CaseNotesProps) {
  const [adding, setAdding] = useState<Kind | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function remove(id: string) {
    setProblem(null);
    try {
      await unwrap(
        engine.DELETE('/api/v1/evaluation/notes/{note_id}', { params: { path: { note_id: id } } }),
      );
    } catch (error) {
      setProblem(toProblem(error));
    }
    onChanged();
  }

  return (
    <Card
      title="Notes"
      actions={
        <>
          <Button size="small" onClick={() => setAdding('note')}>
            Write a note
          </Button>
          <Button size="small" onClick={() => setAdding('wrong_case')}>
            The test case is wrong
          </Button>
          <Button size="small" onClick={() => setAdding('training_idea')}>
            Add to training
          </Button>
        </>
      }
    >
      {problem && <ErrorState problem={problem} compact />}
      {notes.length === 0 ? (
        <p className="nx-hint">Nobody has written anything about this case yet.</p>
      ) : (
        <ul className="ev-notes">
          {notes.map((note) => (
            <li key={note.id}>
              <StatusLabel tone={NOTE_WORDS[note.kind].tone}>
                {NOTE_WORDS[note.kind].words}
              </StatusLabel>
              <p className="ev-text" dir="auto">
                {note.text}
              </p>
              <p className="nx-hint">
                {formatDateTime(note.created_at)}
                {note.kind === 'wrong_case' && (
                  <>
                    .{' '}
                    <Link to={`/evaluation/test-sets/${testSetId}`}>
                      Correct it in the test set
                    </Link>
                  </>
                )}
              </p>
              <Button size="small" onClick={() => void remove(note.id)}>
                Remove
              </Button>
            </li>
          ))}
        </ul>
      )}
      <Dialog
        open={adding !== null}
        title={adding ? DIALOGS[adding].title : ''}
        onClose={() => setAdding(null)}
      >
        {adding && (
          <NoteForm
            kind={adding}
            runId={runId}
            caseId={caseId}
            onCancel={() => setAdding(null)}
            onSaved={() => {
              setAdding(null);
              onChanged();
            }}
          />
        )}
      </Dialog>
    </Card>
  );
}

function NoteForm(props: {
  kind: Kind;
  runId: string;
  caseId: string;
  onCancel: () => void;
  onSaved: () => void;
}) {
  const { kind, runId, caseId } = props;
  const words = DIALOGS[kind];
  const form = useForm({
    initial: { text: '' },
    validate: ({ text }) => ({ text: text.trim() ? null : 'Write something first.' }),
    onSubmit: async ({ text }) => {
      await unwrap(
        engine.POST('/api/v1/evaluation/runs/{run_id}/cases/{case_id}/notes', {
          params: { path: { run_id: runId, case_id: caseId } },
          body: { kind, text },
        }),
      );
      props.onSaved();
    },
  });
  return (
    <div className="nx-stack">
      {kind === 'training_idea' && (
        <Refusal
          title="This case stays out of the training data"
          rule="A test case is never used for training."
          because="A model that has seen it knows the answer by heart. The test would then pass and say nothing."
          nextStep="Write down an idea for a new, different example. It is kept with the test set."
        />
      )}
      <Form form={form} submitLabel={words.submit} onCancel={props.onCancel}>
        <TextAreaField
          label={words.label}
          hint={words.hint}
          rows={5}
          maxLength={4_000}
          {...form.field('text')}
        />
      </Form>
    </div>
  );
}
