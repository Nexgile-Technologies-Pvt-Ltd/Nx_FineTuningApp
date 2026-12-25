/** Choose the tool that gets copies of the runs of a project. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  CheckboxField,
  ConfirmDialog,
  Form,
  type FormErrors,
  RadioField,
  TextField,
  toProblem,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import { hostOf, PARTS, type Parts, type Target, TOOLS, type Tool, type Wanted } from './copies';

const NOT_ALLOWED = 'api.address_not_allowed';
const OUTSIDE = 'api.outside_not_confirmed';
const NO_STORE = 'security.secret_store_unavailable';
const SERVICE = 'https://api.wandb.ai';

interface Values extends Parts {
  tool: Tool;
  address: string;
  place: string;
  user_name: string;
  key: string;
  earlier_runs: boolean;
  session_only: boolean;
}

/** What the app asks before it sends something to a new address. */
type Question = { about: 'address' | 'outside'; values: Values };

export function TargetForm(props: {
  projectId: string;
  target: Target | null;
  onSaved: (target: Target) => void;
  onCancel: () => void;
}) {
  const { projectId, target, onSaved, onCancel } = props;
  const [question, setQuestion] = useState<Question | null>(null);
  const form = useForm<Values>({
    initial: {
      tool: target?.tool ?? 'mlflow',
      address: target?.address ?? '',
      place: target?.place ?? '',
      user_name: target?.user_name ?? '',
      key: '',
      settings: target?.sends.settings ?? true,
      metrics: target?.sends.metrics ?? true,
      results: target?.sends.results ?? true,
      links: target?.sends.links ?? true,
      earlier_runs: target?.earlier_runs ?? false,
      session_only: false,
    },
    validate: (values) => check(values, target),
    onSubmit: (values) => save(values, null),
  });
  const { tool, user_name } = form.values;
  const name = TOOLS[tool].name;

  async function save(values: Values, yes: Question | null) {
    const body: Wanted = {
      tool: values.tool,
      address: values.address,
      place: values.place,
      user_name: values.tool === 'mlflow' ? values.user_name || null : null,
      key: values.key || null,
      session_only: values.session_only,
      sends: {
        settings: values.settings,
        metrics: values.metrics,
        results: values.results,
        links: values.links,
      },
      earlier_runs: values.earlier_runs,
      allow_address: yes !== null,
      outside_confirmed: yes?.about === 'outside',
    };
    try {
      const params = { path: { project_id: projectId } };
      onSaved(
        await unwrap(engine.PUT('/api/v1/api/projects/{project_id}/run-target', { params, body })),
      );
    } catch (error) {
      const { code } = toProblem(error);
      const about = code === OUTSIDE ? 'outside' : code === NOT_ALLOWED ? 'address' : null;
      if (about && about !== yes?.about) {
        setQuestion({ about, values });
        // The second question takes the place of the first one, and the form keeps what was typed.
        if (yes) return;
      }
      throw error;
    }
  }

  return (
    <>
      <Form form={form} submitLabel="Save" onCancel={onCancel}>
        <RadioField<Tool>
          label="Tool"
          inline
          options={[
            { value: 'mlflow', label: TOOLS.mlflow.name },
            { value: 'wandb', label: TOOLS.wandb.name },
          ]}
          {...form.field('tool')}
          onChange={(value) => {
            if (value === 'wandb' && !form.values.address) form.set('address', SERVICE);
            if (value === 'mlflow' && form.values.address === SERVICE) form.set('address', '');
            form.set('tool', value);
          }}
        />
        <TextField
          label="Address"
          hint={
            tool === 'mlflow'
              ? 'Of your MLflow server, for example http://localhost:5000.'
              : `${SERVICE} for the service, or the address of your own server.`
          }
          spellCheck={false}
          autoComplete="off"
          maxLength={300}
          {...form.field('address')}
        />
        <TextField
          label={TOOLS[tool].place}
          hint={
            tool === 'mlflow'
              ? 'The name of the experiment. The app makes it when it is not there.'
              : 'As team/project, or only the project for your own account.'
          }
          maxLength={300}
          {...form.field('place')}
        />
        {tool === 'mlflow' && (
          <TextField
            label="User name"
            hint="Only when your server asks for a name and a password."
            autoComplete="off"
            optional
            maxLength={300}
            {...form.field('user_name')}
          />
        )}
        <TextField
          label={tool === 'mlflow' && user_name ? 'Password' : 'Key'}
          hint={
            target?.has_key
              ? 'Leave it empty to keep the one that the app has.'
              : tool === 'mlflow'
                ? 'Leave it empty if your server asks for none. The app keeps it in the secret store of this computer.'
                : 'From the settings of your account there. The app keeps it in the secret store of this computer.'
          }
          type="password"
          autoComplete="new-password"
          optional={tool === 'mlflow' || Boolean(target?.has_key)}
          maxLength={5000}
          {...form.field('key')}
        />
        {(form.problem?.code === NO_STORE || form.values.session_only) && (
          <CheckboxField
            label="Keep the key only until the app closes"
            hint="This computer has no safe place for it. After the next start you enter it again."
            {...form.check('session_only')}
          />
        )}
        <fieldset className="nx-field nx-fieldset">
          <legend className="nx-label">What is in a copy</legend>
          <p className="nx-hint">
            The name of the run and its state always are. Texts of documents, prompts and answers
            never are.
          </p>
          {PARTS.map((part) => (
            <CheckboxField
              key={part.id}
              label={part.label}
              hint={part.hint}
              {...form.check(part.id)}
            />
          ))}
        </fieldset>
        <CheckboxField
          label="Also send the runs that have already ended"
          hint="Without this, only runs that end from now on get a copy."
          {...form.check('earlier_runs')}
        />
      </Form>
      {question && (
        <ConfirmDialog
          key={question.about}
          open
          title={
            question.about === 'address'
              ? `Let the app connect to ${hostOf(question.values.address)}?`
              : `Do the runs of this project leave your company?`
          }
          confirmLabel={question.about === 'address' ? 'Allow the address' : 'Yes, they may leave'}
          onConfirm={() => save(question.values, question)}
          onClose={() => setQuestion((now) => (now === question ? null : now))}
        >
          {question.about === 'address' ? (
            <p>
              The app connects only to addresses that somebody has allowed. It sends copies of runs
              to {name} there, and nothing else. Check that the address is right.
            </p>
          ) : (
            <p>
              {hostOf(question.values.address)} is outside your network. Whoever runs it can see
              what you chose, with the names of runs, model lines, test sets and categories as you
              wrote them. No text of a document, a prompt or an answer is sent. The app asks this
              once.
            </p>
          )}
        </ConfirmDialog>
      )}
    </>
  );
}

function check(values: Values, target: Schemas['RunTarget'] | null): FormErrors<Values> {
  const errors: FormErrors<Values> = {};
  if (!values.address.trim()) errors.address = 'Enter the address of the server.';
  if (!values.place.trim()) {
    errors.place = `Enter the name of the ${TOOLS[values.tool].place.toLowerCase()}.`;
  }
  if (values.tool === 'wandb' && !values.key && !target?.has_key) {
    errors.key = 'Weights & Biases needs a key.';
  }
  return errors;
}
