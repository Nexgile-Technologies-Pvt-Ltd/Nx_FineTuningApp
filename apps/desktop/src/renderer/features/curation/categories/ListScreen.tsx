import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  type Column,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  FileDrop,
  Form,
  formatNumber,
  Load,
  MenuButton,
  Notice,
  NumberField,
  PageHeader,
  parseNumber,
  plural,
  type Problem,
  SelectField,
  TextAreaField,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useCallback, useState } from 'react';
import { engine } from '../../../app/engine';
import type { ScreenProps } from '../../../app/feature';
import { NoProject, projectOf, Trail } from '../project';
import { RunNotice } from '../RunNotice';
import { useRun } from '../requests';
import { type Category, loadOverview, options, type Overview } from './words';

type NewCategory = Schemas['CategoryInput'];
type Suggestions = Schemas['CategorySuggestions'];
type Model = Schemas['ClassificationModel'];

export function ListScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const state = useRequest(
    async (signal) => {
      const query = {
        params: { query: { project_id: projectId ?? '' } },
        signal,
      };
      const [overview, suggestions, models] = await Promise.all([
        loadOverview(projectId ?? '', signal),
        unwrap(engine.GET('/api/v1/curation/categories/suggestions', query)),
        unwrap(engine.GET('/api/v1/curation/classification/models', query)),
      ]);
      return { overview, suggestions, models };
    },
    [projectId],
  );
  if (!projectId) return <NoProject />;
  const reload = state.status === 'ready' ? state.reload : () => undefined;
  return (
    <div className="nx-stack">
      <PageHeader title="Categories and rules" trail={<Trail projectId={projectId} />}>
        The categories of your documents, and who may decide: you, a folder rule, or a model on this
        computer. You always come first.
      </PageHeader>
      <Load state={state} loadingLabel="Loading the categories">
        {({ overview, suggestions, models }) => (
          <>
            <List overview={overview} reload={reload} />
            <Add projectId={projectId} reload={reload} />
            <Suggested
              projectId={projectId}
              overview={overview}
              suggestions={suggestions}
              reload={reload}
            />
            <FolderRules
              key={overview.folder_rules.map((rule) => rule.folder + rule.category_id).join('|')}
              projectId={projectId}
              overview={overview}
              reload={reload}
            />
            <ModelChoice
              key={`${overview.settings.model_id}-${overview.settings.limit}`}
              projectId={projectId}
              overview={overview}
              models={models}
              reload={reload}
            />
          </>
        )}
      </Load>
    </div>
  );
}

// ---- The list -------------------------------------------------------------------------

type Change = { what: 'edit' | 'merge' | 'split' | 'remove'; row: Category };

function List({ overview, reload }: { overview: Overview; reload: () => void }) {
  const { categories } = overview;
  const [change, setChange] = useState<Change | null>(null);
  const close = () => setChange(null);
  const done = () => {
    setChange(null);
    reload();
  };
  const columns: Array<Column<Category>> = [
    { id: 'name', header: 'Category', cell: (row) => row.name, minWidth: 10 },
    {
      id: 'description',
      header: 'What belongs here',
      cell: (row) => row.description || 'not described',
      minWidth: 14,
      grow: 3,
    },
    {
      id: 'documents',
      header: 'Documents',
      cell: (row) => formatNumber(row.documents),
      align: 'end',
    },
    {
      id: 'actions',
      header: 'Change',
      cell: (row) => (
        <MenuButton
          label={`Change ${row.name}`}
          size="small"
          items={[
            {
              label: 'Rename or describe',
              onSelect: () => setChange({ what: 'edit', row }),
            },
            {
              label: 'Merge into another',
              onSelect: () => setChange({ what: 'merge', row }),
              blockedReason: categories.length < 2 ? 'There is no other category.' : null,
            },
            {
              label: 'Split',
              onSelect: () => setChange({ what: 'split', row }),
            },
            {
              label: 'Remove',
              icon: 'trash',
              onSelect: () => setChange({ what: 'remove', row }),
            },
          ]}
        />
      ),
      minWidth: 12,
    },
  ];
  return (
    <Card title="Categories">
      <DataTable
        label="Categories"
        columns={columns}
        rows={categories}
        rowId={(row) => row.id}
        layout="fit"
        whenEmpty={
          <EmptyState title="There are no categories yet">
            Add them below, one by one or as a list.
          </EmptyState>
        }
      />
      <Dialog
        open={change?.what === 'edit'}
        title={`Change “${change?.row.name}”`}
        onClose={close}
        size="small"
      >
        {change && (
          <CategoryForm
            first={change.row}
            submitLabel="Save"
            onCancel={close}
            onSubmit={async (value) => {
              await unwrap(
                engine.PATCH('/api/v1/curation/categories/{category_id}', {
                  params: { path: { category_id: change.row.id } },
                  body: value,
                }),
              );
              done();
            }}
          />
        )}
      </Dialog>
      <Dialog
        open={change?.what === 'merge'}
        title={`Merge “${change?.row.name}” into another category`}
        onClose={close}
        size="small"
      >
        {change && (
          <Merge row={change.row} categories={categories} onCancel={close} onDone={done} />
        )}
      </Dialog>
      <Dialog
        open={change?.what === 'split'}
        title={`Split “${change?.row.name}”`}
        onClose={close}
        size="small"
      >
        {change && <Split row={change.row} onCancel={close} onDone={done} />}
      </Dialog>
      <ConfirmDialog
        open={change?.what === 'remove'}
        title={`Remove “${change?.row.name}”?`}
        confirmLabel="Remove the category"
        danger
        onClose={close}
        onConfirm={async () => {
          if (!change) return;
          await unwrap(
            engine.DELETE('/api/v1/curation/categories/{category_id}', {
              params: { path: { category_id: change.row.id } },
            }),
          );
          reload();
        }}
      >
        <p>{waitingAgain(change?.row.documents ?? 0)}</p>
      </ConfirmDialog>
    </Card>
  );
}

function waitingAgain(documents: number): string {
  return documents === 0
    ? 'It holds no documents.'
    : `${plural(documents, 'document goes', 'documents go')} back to the list of those that wait, also when you had put them here yourself. Datasets that were made with them are marked as out of date.`;
}

function CategoryForm(props: {
  first?: Category;
  submitLabel: string;
  onCancel?: () => void;
  onSubmit: (value: NewCategory) => Promise<void>;
}) {
  const { first, submitLabel, onCancel, onSubmit } = props;
  const form = useForm<{ name: string; description: string }>({
    initial: { name: first?.name ?? '', description: first?.description ?? '' },
    validate: (values) => ({ name: values.name.trim() ? null : 'Enter a name.' }),
    onSubmit,
  });
  return (
    <Form form={form} submitLabel={submitLabel} {...(onCancel ? { onCancel } : {})}>
      <TextField label="Name" maxLength={80} {...form.field('name')} />
      <TextAreaField
        label="What belongs here"
        optional
        hint="One or two sentences. The model reads them."
        rows={3}
        maxLength={500}
        {...form.field('description')}
      />
    </Form>
  );
}

function Merge(props: {
  row: Category;
  categories: Category[];
  onCancel: () => void;
  onDone: () => void;
}) {
  const { row, categories, onCancel, onDone } = props;
  const others = categories.filter((other) => other.id !== row.id);
  const form = useForm<{ into: string }>({
    initial: { into: others[0]?.id ?? '' },
    onSubmit: async ({ into }) => {
      await unwrap(
        engine.POST('/api/v1/curation/categories/{category_id}/merge', {
          params: { path: { category_id: into } },
          body: { from_ids: [row.id] },
        }),
      );
      onDone();
    },
  });
  return (
    <Form form={form} submitLabel="Merge" onCancel={onCancel}>
      <SelectField label="Into" options={options(others)} {...form.field('into')} />
      <p>
        {`${plural(row.documents, 'document moves', 'documents move')} there, and so do folder rules. “${row.name}” ends. Datasets that were made with it are marked as out of date.`}
      </p>
    </Form>
  );
}

function Split(props: { row: Category; onCancel: () => void; onDone: () => void }) {
  const { row, onCancel, onDone } = props;
  const form = useForm<{ names: string }>({
    initial: { names: '' },
    validate: (values) => ({
      names: toList(values.names).length < 2 ? 'Enter at least two names.' : null,
    }),
    onSubmit: async ({ names }) => {
      await unwrap(
        engine.POST('/api/v1/curation/categories/{category_id}/split', {
          params: { path: { category_id: row.id } },
          body: { into: toList(names) },
        }),
      );
      onDone();
    },
  });
  return (
    <Form form={form} submitLabel="Split" onCancel={onCancel}>
      <TextAreaField
        label="New categories, one in each line"
        hint="A name, or a name, a colon and what belongs there."
        rows={4}
        {...form.field('names')}
      />
      <p>{waitingAgain(row.documents)}</p>
    </Form>
  );
}

/** `Name: what belongs here`, one in each line. */
export function toList(text: string): NewCategory[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => {
      const at = line.search(/:\s/);
      return at < 0
        ? { name: line, description: '' }
        : { name: line.slice(0, at).trim(), description: line.slice(at + 1).trim() };
    });
}

// ---- Add ------------------------------------------------------------------------------

function Add({ projectId, reload }: { projectId: string; reload: () => void }) {
  const [round, setRound] = useState(0);
  const added = () => {
    setRound((now) => now + 1); // Empty fields for the next one.
    reload();
  };
  return (
    <Card title="Add categories">
      <div className="cur-two">
        <CategoryForm
          key={`one-${round}`}
          submitLabel="Add this category"
          onSubmit={async (value) => {
            await unwrap(
              engine.POST('/api/v1/curation/categories', {
                body: { project_id: projectId, categories: [value] },
              }),
            );
            added();
          }}
        />
        <AddList key={`list-${round}`} projectId={projectId} onAdded={added} />
      </div>
    </Card>
  );
}

function AddList({ projectId, onAdded }: { projectId: string; onAdded: () => void }) {
  const form = useForm<{ text: string }>({
    initial: { text: '' },
    validate: (values) => ({ text: values.text.trim() ? null : 'Enter at least one category.' }),
    onSubmit: async ({ text }) => {
      await unwrap(
        engine.POST('/api/v1/curation/categories/import', {
          body: { project_id: projectId, text },
        }),
      );
      onAdded();
    },
  });
  return (
    <Form form={form} submitLabel="Add the list">
      <TextAreaField
        label="A whole list, one category in each line"
        hint="“Name”, or “Name: what belongs here”. Two columns from a spreadsheet work too. Names that are there already stay as they are."
        rows={6}
        {...form.field('text')}
      />
      <FileDrop
        label="Or a text file with the list"
        accept={['.txt', '.csv', '.tsv', '.md']}
        maxBytes={200_000}
        multiple={false}
        onFiles={(files) => {
          void files[0]?.text().then((text) => form.set('text', text));
        }}
      />
    </Form>
  );
}

function Suggested(props: {
  projectId: string;
  overview: Overview;
  suggestions: Suggestions;
  reload: () => void;
}) {
  const { projectId, overview, suggestions, reload } = props;
  const refresh = useCallback(() => reload(), [reload]);
  const { run, problem, start, stop } = useRun(overview.suggestion_run, refresh);
  const known = new Set(overview.categories.map((row) => row.name.toLowerCase()));
  const open = (rows: NewCategory[]) => rows.filter((row) => !known.has(row.name.toLowerCase()));
  const folders = open(suggestions.from_folders);
  const model = open(suggestions.from_model);
  return (
    <Card
      title="Suggested categories"
      actions={
        <Button
          icon="search"
          busy={run?.state === 'running'}
          blockedReason={overview.settings.model_id ? null : 'Choose a model below first.'}
          onClick={() =>
            void start(() =>
              unwrap(
                engine.POST('/api/v1/curation/categories/suggestions', {
                  body: { project_id: projectId },
                }),
              ),
            )
          }
        >
          Ask the model
        </Button>
      }
    >
      <RunNotice
        run={run}
        problem={problem}
        label="Reading a sample of the documents"
        onStop={() => void stop()}
      />
      {folders.length + model.length === 0 && (
        <EmptyState title="There is no suggestion">
          The app suggests the top folders of your documents. A model can read a sample and suggest
          more.
        </EmptyState>
      )}
      {model.length > 0 && (
        <Pick title="From the model" rows={model} projectId={projectId} onAdded={reload} />
      )}
      {folders.length > 0 && (
        <Pick title="From your folders" rows={folders} projectId={projectId} onAdded={reload} />
      )}
    </Card>
  );
}

function Pick(props: {
  title: string;
  rows: NewCategory[];
  projectId: string;
  onAdded: () => void;
}) {
  const { title, rows, projectId, onAdded } = props;
  const [left, setLeft] = useState<ReadonlySet<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const chosen = rows.filter((row) => !left.has(row.name));

  async function add() {
    setBusy(true);
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/curation/categories', {
          body: { project_id: projectId, categories: chosen },
        }),
      );
      onAdded();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <fieldset className="cur-pick">
      <legend>{title}</legend>
      {rows.map((row) => (
        <CheckboxField
          key={row.name}
          label={row.name}
          {...(row.description ? { hint: row.description } : {})}
          checked={!left.has(row.name)}
          onChange={(on) => {
            const next = new Set(left);
            if (on) next.delete(row.name);
            else next.add(row.name);
            setLeft(next);
          }}
        />
      ))}
      <div>
        <Button
          icon="add"
          busy={busy}
          blockedReason={chosen.length === 0 ? 'Choose at least one.' : null}
          onClick={() => void add()}
        >
          {`Add ${plural(chosen.length, 'category', 'categories')}`}
        </Button>
      </div>
      {problem && <ErrorState problem={problem} compact />}
    </fieldset>
  );
}

// ---- Folder rules ----------------------------------------------------------------------

function FolderRules(props: { projectId: string; overview: Overview; reload: () => void }) {
  const { projectId, overview, reload } = props;
  const { categories } = overview;
  const [saved, setSaved] = useState(false);
  const form = useForm<{ rules: Schemas['FolderRuleModel'][] }>({
    initial: { rules: overview.folder_rules },
    onSubmit: async ({ rules }) => {
      await unwrap(
        engine.PUT('/api/v1/curation/categories/folder-rules', {
          body: { project_id: projectId, rules },
        }),
      );
      setSaved(true);
      reload();
    },
  });
  const { rules } = form.values;
  const set = (next: Schemas['FolderRuleModel'][]) => form.set('rules', next);
  const first = categories[0];
  if (!first) return null;
  return (
    <Card
      title="Folder rules"
      actions={
        <Button icon="add" onClick={() => set([...rules, { folder: '', category_id: first.id }])}>
          Add a rule
        </Button>
      }
    >
      <p className="nx-hint">
        Every document in a folder, and in the folders below it, gets the category. The deepest
        folder that fits decides. This needs no model.
      </p>
      {rules.length === 0 && !form.dirty ? (
        <EmptyState title="There are no folder rules" />
      ) : (
        <Form form={form} submitLabel="Save the folder rules">
          {rules.map((rule, index) => (
            <div key={index} className="cur-rule cur-rule-line">
              <TextField
                label="Folder"
                hint="Empty means every document."
                value={rule.folder}
                spellCheck={false}
                onChange={(folder) =>
                  set(rules.map((r, i) => (i === index ? { ...r, folder } : r)))
                }
              />
              <SelectField
                label="Category"
                value={rule.category_id}
                options={options(categories)}
                onChange={(category_id) =>
                  set(rules.map((r, i) => (i === index ? { ...r, category_id } : r)))
                }
              />
              <div>
                <Button
                  size="small"
                  variant="quiet"
                  icon="trash"
                  aria-label={`Remove the rule for ${rule.folder || 'every document'}`}
                  onClick={() => set(rules.filter((_, i) => i !== index))}
                >
                  Remove
                </Button>
              </div>
            </div>
          ))}
        </Form>
      )}
      {saved && !form.dirty && <SortAgain />}
    </Card>
  );
}

function SortAgain(): ReactNode {
  return (
    <Notice tone="good" title="Saved.">
      Sort all documents again to apply it.
    </Notice>
  );
}

// ---- The model ---------------------------------------------------------------------------

function ModelChoice(props: {
  projectId: string;
  overview: Overview;
  models: Model[];
  reload: () => void;
}) {
  const { projectId, overview, models, reload } = props;
  const form = useForm<{ model: string; limit: string }>({
    initial: {
      model: overview.settings.model_id ?? 'none',
      limit: String(Math.round(overview.settings.limit * 100)),
    },
    validate: ({ limit }) => {
      const share = parseNumber(limit);
      return { limit: share === null || share < 0 || share > 100 ? 'Enter 0 to 100.' : null };
    },
    onSubmit: async ({ model, limit }) => {
      await unwrap(
        engine.PUT('/api/v1/curation/classification/settings', {
          body: {
            project_id: projectId,
            settings: {
              model_id: model === 'none' ? null : model,
              limit: (parseNumber(limit) ?? 70) / 100,
            },
          },
        }),
      );
      reload();
    },
  });
  const refused = models.filter((model) => !model.allowed);
  return (
    <Card title="The model that sorts">
      <Form form={form} submitLabel="Save the model and the limit">
        <SelectField
          label="Model"
          hint="Hosted models are left out, because your documents would leave this computer."
          options={[
            { value: 'none', label: 'No model: only you and the folder rules' },
            ...models
              .filter((model) => model.allowed)
              .map((model) => ({ value: model.id, label: model.name })),
          ]}
          {...form.field('model')}
        />
        <NumberField
          label="Limit for low confidence"
          unit="%"
          hint="Documents below it wait for a person. A new limit applies at once to answers that are there."
          {...form.field('limit')}
        />
      </Form>
      {refused.length > 0 && (
        <details>
          <summary>
            {`${plural(refused.length, 'model is', 'models are')} not allowed for this`}
          </summary>
          <ul>
            {refused.map((model) => (
              <li key={model.id}>
                <strong>{model.name}.</strong> {model.reason} {model.next_step}
              </li>
            ))}
          </ul>
        </details>
      )}
    </Card>
  );
}
