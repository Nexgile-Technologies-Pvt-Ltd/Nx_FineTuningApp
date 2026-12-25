/** Which documents, or which person, has to go. The search that follows changes nothing (MON-9). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  CheckboxField,
  Dialog,
  Form,
  type FormState,
  Load,
  plural,
  SearchField,
  TextAreaField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';

interface Props {
  projectId: string;
  onClose: () => void;
  onStarted: (id: string) => void;
}

const SHOWN = 20;
const NO_NAME = 'It stays in the report and in alerts, so do not write the name of the person.';

export function RemoveDocumentsDialog({ projectId, onClose, onStarted }: Props) {
  const [chosen, setChosen] = useState<ReadonlyMap<string, string>>(new Map());
  const form = useForm({
    initial: { title: '', request: '', with_copies: true },
    validate: (values) => ({ title: values.title.trim() ? null : 'Write a title.' }),
    onSubmit: async (values) => {
      const started = await unwrap(
        engine.POST('/api/v1/monitoring/removals/documents', {
          body: {
            project_id: projectId,
            document_ids: [...chosen.keys()],
            title: values.title.trim(),
            request: values.request.trim(),
            with_copies: values.with_copies,
          },
        }),
      );
      onStarted(started.about.id);
    },
  });
  return (
    <Dialog open title="Remove documents" onClose={onClose}>
      <Form
        form={form}
        submitLabel="Search what they touched"
        onCancel={onClose}
        blockedReason={chosen.size > 0 ? null : 'Choose at least one document.'}
      >
        <ChooseDocuments projectId={projectId} chosen={chosen} onChange={setChosen} />
        <CheckboxField
          label="Exact copies go too"
          hint="Documents of this project with the same content at another place."
          {...form.check('with_copies')}
        />
        <TextField
          label="Title"
          hint="Such as the number of the request. It stays in the report."
          maxLength={200}
          {...form.field('title')}
        />
        <Request {...form.field('request')} />
      </Form>
    </Dialog>
  );
}

function Request(props: ReturnType<FormState<{ request: string }>['field']>) {
  return (
    <TextAreaField
      label="The request"
      hint="Who asked for it, and when. It stays in the report."
      optional
      rows={2}
      maxLength={2000}
      {...props}
    />
  );
}

function ChooseDocuments(props: {
  projectId: string;
  chosen: ReadonlyMap<string, string>;
  onChange: (chosen: ReadonlyMap<string, string>) => void;
}) {
  const { projectId, chosen, onChange } = props;
  const [text, setText] = useState('');
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/documents', {
          params: {
            query: {
              project_id: projectId,
              limit: SHOWN,
              ...(text.trim() ? { name_contains: text.trim() } : {}),
            },
          },
          signal,
        }),
      ),
    [projectId, text],
  );
  const set = (id: string, name: string, isChosen: boolean) => {
    const next = new Map(chosen);
    if (isChosen) next.set(id, name);
    else next.delete(id);
    onChange(next);
  };
  return (
    <fieldset className="nx-field nx-fieldset monitoring-documents">
      <legend className="nx-label">Documents</legend>
      <SearchField label="Part of the name" hideLabel={false} value={text} onChange={setText} />
      <Load state={state} loadingLabel="Looking for documents">
        {({ items, next_cursor: more }) => (
          <div className="monitoring-choices">
            {items.length === 0 && <p>No document of this project has this in its name.</p>}
            {items.map((it) => (
              <CheckboxField
                key={it.id}
                label={it.name}
                hint={it.path}
                checked={chosen.has(it.id)}
                onChange={(isChosen) => set(it.id, it.name, isChosen)}
              />
            ))}
            {more && <p className="monitoring-quiet">There are more. Write more of the name.</p>}
          </div>
        )}
      </Load>
      {chosen.size > 0 && (
        <div className="monitoring-alert-actions">
          <span>
            {plural(chosen.size, 'document', 'documents')} chosen: {[...chosen.values()].join(', ')}
          </span>
          <Button variant="quiet" onClick={() => onChange(new Map())}>
            Choose none
          </Button>
        </div>
      )}
    </fieldset>
  );
}

const MOST_NAMES = 20;
const namesIn = (text: string) =>
  text
    .split('\n')
    .map((it) => it.trim())
    .filter(Boolean);

export function RemovePersonDialog({ projectId, onClose, onStarted }: Props) {
  const form = useForm({
    initial: { names: '', title: '', request: '' },
    validate: (values) => {
      const names = namesIn(values.names);
      let wrong: string | null = null;
      if (names.length === 0) wrong = 'Write the first name and the family name.';
      else if (names.length > MOST_NAMES) wrong = `Write at most ${MOST_NAMES} lines.`;
      else if (names.some((it) => it.length < 3)) wrong = 'Each line needs at least 3 letters.';
      return { names: wrong, title: values.title.trim() ? null : 'Write a title.' };
    },
    onSubmit: async (values) => {
      const started = await unwrap(
        engine.POST('/api/v1/monitoring/removals/person', {
          body: {
            project_id: projectId,
            names: namesIn(values.names),
            title: values.title.trim(),
            request: values.request.trim(),
          },
        }),
      );
      onStarted(started.about.id);
    },
  });
  return (
    <Dialog open title="Remove a person" onClose={onClose}>
      <Form form={form} submitLabel="Search for the name" onCancel={onClose}>
        <p>
          The app looks for every way in which the documents, datasets and test cases of this
          project write the name. You then confirm which ones are this person. When the removal has
          ended, the app forgets the name.
        </p>
        <TextAreaField
          label="Names of one person"
          hint="One in each line, such as “Anna Example”. An earlier name, an e-mail address or a customer number helps too."
          rows={3}
          maxLength={4000}
          {...form.field('names')}
        />
        <TextField label="Title" hint={NO_NAME} maxLength={200} {...form.field('title')} />
        <TextAreaField
          label="The request"
          hint={`When and how it came. ${NO_NAME}`}
          optional
          rows={2}
          maxLength={2000}
          {...form.field('request')}
        />
      </Form>
    </Dialog>
  );
}
