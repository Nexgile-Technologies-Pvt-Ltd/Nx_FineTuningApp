import { type Schemas, unwrap } from '@nexgile/api-client';
import { Button, Dialog, Form, Load, SelectField, useForm, useRequest } from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { documentsWords } from './GroupDecisions';
import { comparisonAddress, loadReaders, type ReaderKind, type Readers } from './readers';

type Document = Schemas['Document'];

/** As many as a person can look at, and as the engine takes. */
const MOST = 10;

/** For documents that somebody marked in a list: read them with two readers. */
export function CompareReaders(props: { projectId: string; documents: readonly Document[] }) {
  const { projectId, documents } = props;
  const [isOpen, setOpen] = useState(false);
  const navigate = useNavigate();
  if (documents.length > MOST) return <span>Up to {MOST} documents can be compared at once.</span>;
  return (
    <>
      <Button size="small" onClick={() => setOpen(true)}>
        Compare readers
      </Button>
      <Dialog
        open={isOpen}
        title={`Read ${documentsWords(documents.length)} with two readers`}
        onClose={() => setOpen(false)}
      >
        <ChooseTwo
          projectId={projectId}
          documents={documents}
          onStarted={(id) => void navigate(comparisonAddress(projectId, id))}
          onCancel={() => setOpen(false)}
        />
      </Dialog>
    </>
  );
}

interface Choice {
  projectId: string;
  documents: readonly Document[];
  onStarted: (comparisonId: string) => void;
  onCancel: () => void;
}

function ChooseTwo(props: Choice) {
  const state = useRequest(loadReaders, []);
  return (
    <Load state={state} loadingLabel="Loading the readers">
      {(known) => <TwoReaders {...props} known={known} />}
    </Load>
  );
}

function TwoReaders(props: Choice & { known: Readers }) {
  const { projectId, documents, known, onStarted, onCancel } = props;
  // The two that work without a server, so that nothing is sent unless somebody chooses it.
  const [first, second] = known.readers.filter(({ works_offline }) => works_offline);
  const form = useForm<{ first: ReaderKind; second: ReaderKind }>({
    initial: { first: first?.kind ?? 'documents', second: second?.kind ?? 'built_in' },
    validate: (values) => ({
      second: values.first === values.second ? 'Choose two different readers.' : null,
    }),
    onSubmit: async (values) => {
      const { id } = await unwrap(
        engine.POST('/api/v1/sources/comparisons', {
          body: {
            project_id: projectId,
            document_ids: documents.map((document) => document.id),
            readers: [values.first, values.second],
          },
        }),
      );
      onStarted(id);
    },
  });
  const options = known.readers.map((reader) => ({
    value: reader.kind,
    label: reader.is_ready ? reader.label : `${reader.label} (not ready)`,
  }));
  const sends = known.readers.some(
    ({ kind, works_offline }) =>
      !works_offline && [form.values.first, form.values.second].includes(kind),
  );
  return (
    <Form form={form} submitLabel="Compare" onCancel={onCancel}>
      <p>The documents do not change. You see both texts side by side.</p>
      <SelectField<ReaderKind> label="First reader" {...form.field('first')} options={options} />
      <SelectField<ReaderKind> label="Second reader" {...form.field('second')} options={options} />
      {sends && known.server && (
        <p>
          These documents are sent to <strong dir="ltr">{known.server.address}</strong>.
        </p>
      )}
    </Form>
  );
}
