import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Dialog,
  ErrorState,
  Load,
  type Problem,
  RadioField,
  SearchField,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';

const SHOWN = 8;

interface Chosen {
  id: string;
  name: string;
}

/** For documents whose names do not say that they belong together. */
export function ConnectDialog(props: {
  open: boolean;
  projectId: string;
  onClose: () => void;
  onDone: () => void;
}) {
  return (
    <Dialog open={props.open} title="Connect two documents" onClose={props.onClose} size="medium">
      <Choose projectId={props.projectId} onDone={props.onDone} />
    </Dialog>
  );
}

function Choose({ projectId, onDone }: { projectId: string; onDone: () => void }) {
  const [one, setOne] = useState<Chosen | null>(null);
  const [two, setTwo] = useState<Chosen | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function connect() {
    if (!one || !two) return;
    setBusy(true);
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/curation/versions/links', {
          body: { project_id: projectId, one_id: one.id, two_id: two.id },
        }),
      );
      announce('The two documents are connected.');
      onDone();
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(false);
    }
  }

  return (
    <div className="nx-stack">
      <p>
        Choose two versions of one document. The app then compares their dates and areas. This
        retires nothing.
      </p>
      <Pick label="One version" projectId={projectId} value={one} onChange={setOne} />
      <Pick label="Another version" projectId={projectId} value={two} onChange={setTwo} />
      {problem && <ErrorState problem={problem} compact />}
      <div>
        <Button
          variant="primary"
          busy={busy}
          blockedReason={one && two ? null : 'Choose two documents first.'}
          onClick={() => void connect()}
        >
          Connect
        </Button>
      </div>
    </div>
  );
}

function Pick(props: {
  label: string;
  projectId: string;
  value: Chosen | null;
  onChange: (chosen: Chosen) => void;
}) {
  const { label, projectId, value, onChange } = props;
  const [text, setText] = useState('');
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/documents', {
          params: {
            query: {
              project_id: projectId,
              state: ['ready'],
              limit: SHOWN,
              ...(text ? { name_contains: text } : {}),
            },
          },
          signal,
        }),
      ),
    [projectId, text],
  );
  return (
    <section className="nx-stack">
      <SearchField
        label={`${label}: part of the name`}
        hideLabel={false}
        value={text}
        onChange={setText}
      />
      <Load state={state} loadingLabel="Looking for documents">
        {({ items }) =>
          items.length === 0 ? (
            <p>No document has this name.</p>
          ) : (
            <RadioField
              label={label}
              value={value?.id ?? ''}
              onChange={(id) => {
                const row = items.find((item) => item.id === id);
                if (row) onChange({ id, name: row.name });
              }}
              options={items.map((row) => ({
                value: row.id,
                label: row.name,
                hint: row.path,
              }))}
            />
          )
        }
      </Load>
      {value && <p className="nx-hint">{`Chosen: ${value.name}`}</p>}
    </section>
  );
}
