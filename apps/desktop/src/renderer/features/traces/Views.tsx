import {
  announce,
  Button,
  Dialog,
  ErrorState,
  Form,
  IconButton,
  NumberField,
  parseNumber,
  type Problem,
  TextField,
  toProblem,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { inWords, isEmpty } from './filter';
import { deleteView, type Filter, loadViews, saveView, type View } from './requests';

interface Props {
  projectId: string;
  filter: Filter;
  onOpen: (filter: Filter) => void;
  canChange: boolean;
  names: Parameters<typeof inWords>[1];
}

/** The filters that somebody saved in this project, for everybody in it. */
export function Views({ projectId, filter, onOpen, canChange, names }: Props) {
  const [open, setOpen] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const views = useRequest((signal) => loadViews(projectId, signal), [projectId]);
  const known: readonly View[] = views.status === 'ready' ? views.data : [];
  const canSave = canChange && !isEmpty(filter);

  async function remove(view: View) {
    setProblem(null);
    try {
      await deleteView(view.id);
      announce(`The view “${view.name}” was deleted.`);
    } catch (error) {
      setProblem(toProblem(error));
    }
    views.reload();
  }

  return (
    <>
      <Button onClick={() => setOpen(true)}>
        {known.length > 0 ? `Saved views (${known.length})` : 'Saved views'}
      </Button>
      <Dialog open={open} title="Saved views" onClose={() => setOpen(false)}>
        <div className="nx-stack">
          {views.status === 'error' && (
            <ErrorState problem={views.problem} onRetry={views.reload} compact />
          )}
          {problem && <ErrorState problem={problem} compact />}
          {views.status === 'ready' && known.length === 0 && (
            <p>
              No view is saved yet. A view keeps the filters under a name, for everybody in this
              project.
            </p>
          )}
          {known.length > 0 && (
            <ul className="traces-views" aria-label="Saved views">
              {known.map((view) => (
                <li key={view.id}>
                  <div>
                    <strong dir="auto">{view.name}</strong>
                    <p className="nx-hint">
                      {view.last_days
                        ? `${inWords({ ...view.filter, since: null }, names)}, last ${view.last_days} days`
                        : inWords(view.filter, names)}
                    </p>
                  </div>
                  <div className="traces-buttons">
                    <Button
                      size="small"
                      aria-label={`Open the view ${view.name}`}
                      onClick={() => {
                        onOpen(view.filter);
                        setOpen(false);
                      }}
                    >
                      Open
                    </Button>
                    {canChange && (
                      <IconButton
                        icon="trash"
                        label={`Delete the view ${view.name}`}
                        onClick={() => void remove(view)}
                      />
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
          {canSave && (
            <SaveForm
              key={known.length}
              projectId={projectId}
              filter={filter}
              words={inWords(filter, names)}
              onDone={views.reload}
            />
          )}
          {canChange && !canSave && (
            <p className="nx-hint">To save a view, set the filters first.</p>
          )}
        </div>
      </Dialog>
    </>
  );
}

function SaveForm(props: { projectId: string; filter: Filter; words: string; onDone: () => void }) {
  const { projectId, filter, words, onDone } = props;
  const form = useForm({
    initial: { name: '', last_days: '' },
    validate: ({ name, last_days }) => {
      const days = last_days ? parseNumber(last_days) : 1;
      return {
        name: name.trim() ? null : 'Enter a name.',
        last_days:
          days !== null && Number.isInteger(days) && days >= 1 && days <= 3650
            ? null
            : 'Enter a whole number from 1 to 3,650.',
      };
    },
    onSubmit: async ({ name, last_days }) => {
      await saveView({
        project_id: projectId,
        name: name.trim(),
        filter,
        last_days: last_days ? parseNumber(last_days) : null,
      });
      announce(`The view “${name.trim()}” was saved.`);
      onDone();
    },
  });
  return (
    <section className="nx-stack">
      <h3>Save the current filters</h3>
      <p className="nx-hint">{words}</p>
      <Form form={form} submitLabel="Save the view">
        <TextField label="Name" maxLength={100} {...form.field('name')} />
        <NumberField
          label="Only the last"
          unit="days"
          optional
          hint="Counted from the day on which somebody opens the view."
          {...form.field('last_days')}
        />
      </Form>
    </section>
  );
}
