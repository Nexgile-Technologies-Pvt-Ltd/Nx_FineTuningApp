import { unwrap } from '@nexgile/api-client';
import {
  Form,
  type FormErrors,
  NumberField,
  parseNumber,
  TextAreaField,
  TextField,
  toProblem,
  useForm,
} from '@nexgile/ui';
import { engine } from '../../app/engine';
import type { Line, Project } from './words';

/** The engine has the same limit, and counts in the same way after it has tidied the name. */
const NAME_LENGTH = 200;

function nameProblem(name: string, words: string): string | null {
  if (!name.trim()) return words;
  const length = [...name.trim()].length;
  return length > NAME_LENGTH
    ? `Use at most ${NAME_LENGTH} characters. Now it has ${length}.`
    : null;
}

/** What the engine says about the name belongs to its field. */
async function saving<T>(answer: Promise<T>): Promise<T> {
  try {
    return await answer;
  } catch (error) {
    const problem = toProblem(error);
    if (!['projects.name_taken', 'projects.name_not_valid'].includes(problem.code)) throw error;
    throw { ...problem, errors: { name: `${problem.detail} ${problem.next_step}` } };
  }
}

interface ProjectValues {
  name: string;
  business_unit: string;
  owner_name: string;
  cost_centre: string;
  budget: string;
  currency: string;
  data_folder: string;
}

function checkProject(values: ProjectValues): FormErrors<ProjectValues> {
  const amount = values.budget.trim() ? parseNumber(values.budget) : 0;
  return {
    name: nameProblem(values.name, 'Enter a name.'),
    business_unit: nameProblem(values.business_unit, 'Enter the business unit.'),
    owner_name: nameProblem(values.owner_name, 'Enter the name of the owner.'),
    budget: amount !== null && amount >= 0 ? null : 'Enter an amount of 0 or more, or nothing.',
    currency:
      !values.budget.trim() || /^[A-Z]{3}$/.test(values.currency.trim())
        ? null
        : 'Use three capital letters, such as USD.',
  };
}

/** Creates a project, or changes the one that is given. */
export function ProjectForm(props: {
  project: Project | null;
  onSaved: (project: Project) => void;
  onCancel: () => void;
}) {
  const { project } = props;
  const form = useForm<ProjectValues>({
    initial: {
      name: project?.name ?? '',
      business_unit: project?.business_unit ?? '',
      owner_name: project?.owner_name ?? '',
      cost_centre: project?.cost_centre ?? '',
      budget: project?.budget ? String(Number(project.budget.amount_micros) / 1_000_000) : '',
      currency: project?.budget?.currency ?? 'USD',
      data_folder: project?.data_folder ?? '',
    },
    validate: checkProject,
    onSubmit: async (values) => {
      const amount = values.budget.trim() ? parseNumber(values.budget) : null;
      const body = {
        name: values.name,
        business_unit: values.business_unit,
        owner_name: values.owner_name,
        cost_centre: values.cost_centre.trim() || null,
        budget:
          amount === null
            ? null
            : {
                amount_micros: String(Math.round(amount * 1_000_000)),
                currency: values.currency.trim(),
              },
        data_folder: values.data_folder.trim() || null,
      };
      const saved = await saving(
        unwrap(
          project
            ? engine.PUT('/api/v1/projects/{project_id}', {
                params: { path: { project_id: project.id } },
                body,
              })
            : engine.POST('/api/v1/projects', { body }),
        ),
      );
      props.onSaved(saved);
    },
  });
  return (
    <Form
      form={form}
      submitLabel={project ? 'Save changes' : 'Create project'}
      onCancel={props.onCancel}
    >
      <TextField label="Name" autoComplete="off" {...form.field('name')} />
      <TextField label="Business unit" autoComplete="off" {...form.field('business_unit')} />
      <TextField
        label="Owner"
        hint="The person to ask about this project."
        autoComplete="off"
        {...form.field('owner_name')}
      />
      <TextField label="Cost centre" optional autoComplete="off" {...form.field('cost_centre')} />
      <div className="nx-row">
        <NumberField label="Budget" optional {...form.field('budget')} />
        <TextField label="Currency" maxLength={3} dir="ltr" {...form.field('currency')} />
      </div>
      <TextField
        label="Data folder"
        optional
        dir="ltr"
        hint="The full path of the folder that holds the documents of this project."
        autoComplete="off"
        {...form.field('data_folder')}
      />
    </Form>
  );
}

interface LineValues {
  name: string;
  task_description: string;
  owner_name: string;
}

/** Creates a model line, or changes the one that is given. */
export function LineForm(props: {
  projectId: string;
  line: Line | null;
  ownerName?: string;
  onSaved: (line: Line) => void;
  onCancel: () => void;
}) {
  const { line, projectId } = props;
  const form = useForm<LineValues>({
    initial: {
      name: line?.name ?? '',
      task_description: line?.task_description ?? '',
      owner_name: line?.owner_name ?? props.ownerName ?? '',
    },
    validate: (values) => ({
      name: nameProblem(values.name, 'Enter a name.'),
      task_description: values.task_description.trim() ? null : 'Say what the model should do.',
      owner_name: nameProblem(values.owner_name, 'Enter the name of the owner.'),
    }),
    onSubmit: async (body) => {
      const saved = await saving(
        unwrap(
          line
            ? engine.PUT('/api/v1/projects/lines/{line_id}', {
                params: { path: { line_id: line.id } },
                body,
              })
            : engine.POST('/api/v1/projects/{project_id}/lines', {
                params: { path: { project_id: projectId } },
                body,
              }),
        ),
      );
      props.onSaved(saved);
    },
  });
  return (
    <Form
      form={form}
      submitLabel={line ? 'Save changes' : 'Create model line'}
      onCancel={props.onCancel}
    >
      <TextField
        label="Name"
        hint="One task of your business, such as “Claims triage”."
        autoComplete="off"
        {...form.field('name')}
      />
      <TextAreaField
        label="Task"
        hint="What goes in, and what should come out."
        rows={4}
        maxLength={4000}
        {...form.field('task_description')}
      />
      <TextField label="Owner" autoComplete="off" {...form.field('owner_name')} />
    </Form>
  );
}
