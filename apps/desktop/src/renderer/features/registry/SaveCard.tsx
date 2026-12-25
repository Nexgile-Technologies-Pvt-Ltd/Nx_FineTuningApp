/** Saves a card or the list of all models: in a format of the app, or in a template of the
 * customer (REG-10). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Dialog,
  EmptyState,
  ErrorState,
  FileDrop,
  Form,
  formatDateTime,
  type Loadable,
  Load,
  MenuButton,
  type Problem,
  plural,
  SelectField,
  StatusLabel,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useState } from 'react';
import { engine } from '../../app/engine';
import { base64, saveFile } from './save';

type Kind = Schemas['CardKind'];
type Template = Schemas['CardTemplateView'];
type Templates = Schemas['CardTemplates'];

const MAX_TEMPLATE = 5 * 1024 * 1024;
const WAIT = 'Wait until the last step is finished.';
const FORMATS = {
  html: 'Web page (HTML)',
  md: 'Text (Markdown)',
  csv: 'Table (CSV)',
  json: 'Data (JSON)',
} as const;

const useTemplates = (kind: Kind) =>
  useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/registry/card-templates', { params: { query: { kind } }, signal }),
      ),
    [kind],
  );

export function SaveCard(props: {
  kind: Kind;
  /** The address of the file, and what it needs to know besides the format. */
  path: string;
  query?: Record<string, string>;
  /** The name of the file without its ending. */
  stem: string;
  formats: readonly (keyof typeof FORMATS)[];
}) {
  const { kind, path, query = {}, stem, formats } = props;
  const templates = useTemplates(kind);
  const [open, setOpen] = useState(false);
  const [saved, setSaved] = useState('');
  const [problem, setProblem] = useState<Problem>();

  async function save(what: Record<string, string>, ending: string) {
    const name = `${stem}.${ending}`;
    setSaved('');
    setProblem(undefined);
    try {
      if (await saveFile(path, { ...query, ...what }, name)) setSaved(`Saved ${name}.`);
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  const own = templates.status === 'ready' ? templates.data.templates : [];
  return (
    <div className="nx-stack">
      <div className="registry-directions">
        <MenuButton
          label="Save as"
          items={[
            ...formats.map((format) => ({
              label: FORMATS[format],
              onSelect: () => void save({ format }, format),
            })),
            ...own.map((it) => ({
              label: `Your template “${it.name}”`,
              onSelect: () => void save({ template_id: it.id }, it.format),
            })),
          ]}
        />
        <Button onClick={() => setOpen(true)}>Your own templates</Button>
      </div>
      <p role="status">{saved}</p>
      {problem && <ErrorState problem={problem} compact />}
      {open && <TemplatesDialog kind={kind} templates={templates} onClose={() => setOpen(false)} />}
    </div>
  );
}

const EXPLAIN: Record<Kind, { accept: readonly string[]; label: string; text: ReactNode }> = {
  model: {
    accept: ['.docx', '.md', '.html', '.txt'],
    label: 'Word, HTML, Markdown or text file',
    text: <Places example="Purpose" />,
  },
  dataset: {
    accept: ['.docx', '.md', '.html', '.txt'],
    label: 'Word, HTML, Markdown or text file',
    text: <Places example="Number of rows" />,
  },
  inventory: {
    accept: ['.csv'],
    label: 'CSV file with your column names',
    text: (
      <p>
        Add the list that you use today as a CSV file. The app reads its first line and fills the
        columns that you match. It ignores the other lines.
      </p>
    ),
  },
};

function Places({ example }: { example: string }) {
  return (
    <p>
      Write a name in double brackets where a value belongs, for example{' '}
      <code>{`{{ ${example} }}`}</code>. The app fills the places that you match, and leaves the
      rest of your document as it is.
    </p>
  );
}

function TemplatesDialog(props: {
  kind: Kind;
  templates: Loadable<Templates>;
  onClose: () => void;
}) {
  const { kind, templates, onClose } = props;
  const [matching, setMatching] = useState<Template>();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem>();
  const { accept, label, text } = EXPLAIN[kind];

  async function act(step: () => Promise<unknown>) {
    setBusy(true);
    setProblem(undefined);
    try {
      await step();
      templates.reload();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  const add = (file: File) =>
    act(async () => {
      const body = { kind, name: '', file_name: file.name, content_base64: await base64(file) };
      setMatching(await unwrap(engine.POST('/api/v1/registry/card-templates', { body })));
    });

  const remove = (template: Template) =>
    act(() =>
      unwrap(
        engine.DELETE('/api/v1/registry/card-templates/{template_id}', {
          params: { path: { template_id: template.id } },
        }),
      ),
    );

  return (
    <Dialog
      open
      size="large"
      title={matching ? `Match “${matching.name}”` : 'Your own templates'}
      onClose={onClose}
    >
      <Load state={templates} loadingLabel="Loading your templates">
        {(loaded) =>
          matching ? (
            <Match
              key={matching.id}
              template={matching}
              fields={loaded.fields}
              onDone={() => {
                setMatching(undefined);
                templates.reload();
              }}
              onCancel={() => setMatching(undefined)}
            />
          ) : (
            <div className="nx-stack">
              {text}
              {problem && <ErrorState problem={problem} compact />}
              <FileDrop
                label={label}
                accept={accept}
                maxBytes={MAX_TEMPLATE}
                multiple={false}
                blockedReason={busy ? WAIT : null}
                onFiles={([file]) => {
                  if (file) void add(file);
                }}
              />
              {loaded.templates.length === 0 && <EmptyState title="No template yet" />}
              {loaded.templates.length > 0 && (
                <ul className="registry-templates" aria-label="Your templates">
                  {loaded.templates.map((it) => (
                    <li key={it.id}>
                      <div>
                        <strong dir="auto">{it.name}</strong> <Matched template={it} />
                        <p>
                          {it.file_name}, changed {formatDateTime(it.changed_at)} by {it.changed_by}
                        </p>
                      </div>
                      <div className="registry-directions">
                        <Button aria-label={`Match “${it.name}”`} onClick={() => setMatching(it)}>
                          Match
                        </Button>
                        <Button
                          aria-label={`Remove “${it.name}”`}
                          blockedReason={busy ? WAIT : null}
                          onClick={() => void remove(it)}
                        >
                          Remove
                        </Button>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )
        }
      </Load>
    </Dialog>
  );
}

function Matched({ template }: { template: Template }) {
  const open = template.places.filter((it) => !it.field).length;
  if (open === 0) return <StatusLabel tone="good">Every place is matched</StatusLabel>;
  return (
    <StatusLabel tone="warn">
      {plural(open, 'place is not matched', 'places are not matched')}
    </StatusLabel>
  );
}

const NOTHING = 'nothing';

function Match(props: {
  template: Template;
  fields: Templates['fields'];
  onDone: () => void;
  onCancel: () => void;
}) {
  const { template, fields } = props;
  const form = useForm<Record<string, string>>({
    initial: Object.fromEntries(template.places.map((it) => [it.place, it.field ?? NOTHING])),
    onSubmit: async (values) => {
      const places = template.places.map(({ place }) => {
        const field = values[place];
        return { place, field: !field || field === NOTHING ? null : field };
      });
      await unwrap(
        engine.PUT('/api/v1/registry/card-templates/{template_id}', {
          params: { path: { template_id: template.id } },
          body: { places },
        }),
      );
      props.onDone();
    },
  });
  const inventory = template.kind === 'inventory';
  const options = [
    { value: NOTHING, label: inventory ? 'Leave this column empty' : 'Leave it as it is' },
    ...fields.map((it) => ({ value: it.key, label: it.label })),
  ];
  return (
    <Form form={form} submitLabel="Save the match" onCancel={props.onCancel} cancelLabel="Back">
      <p>
        {inventory
          ? 'Choose what goes into each column of your file.'
          : 'Choose what goes into each place of your document.'}
      </p>
      <div className="registry-places">
        {template.places.map(({ place }) => (
          <SelectField key={place} label={place} options={options} {...form.field(place)} />
        ))}
      </div>
    </Form>
  );
}
