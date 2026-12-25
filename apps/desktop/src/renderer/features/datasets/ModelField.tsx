/** Choose a model for one purpose, and see at once what the licence gate says about it. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { ErrorState, Notice, Refusal, SelectField, useRequest } from '@nexgile/ui';
import { engine } from '../../app/engine';

type Purpose = Schemas['CheckIn']['purpose'];

export interface ChosenModel {
  id: string;
  /** Null while the licence gate has not answered yet. */
  allowed: boolean | null;
}

export function ModelField(props: {
  label: string;
  hint: string;
  purpose: Purpose;
  projectId: string;
  lineId: string | null;
  /** What it means to go on without a model. Leave it out when a model is needed. */
  none?: string;
  value: ChosenModel | null;
  onChange: (model: ChosenModel | null) => void;
}) {
  const { purpose, projectId, lineId, value, onChange } = props;
  const models = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/catalogue/models', {
          params: { query: { project_id: projectId, use: ['chat'] } },
          signal,
        }),
      ),
    [projectId],
  );
  const id = value?.id;
  const decision = useRequest(
    async (signal) => {
      if (!id) return null;
      const answer = await unwrap(
        engine.POST('/api/v1/catalogue/check', {
          body: { model_id: id, purpose, project_id: projectId, line_id: lineId },
          signal,
        }),
      );
      // Not when another model was chosen in the meantime.
      if (!signal.aborted) onChange({ id, allowed: answer.allowed });
      return answer;
    },
    [id, purpose, projectId, lineId],
  );
  const answer = decision.status === 'ready' ? decision.data : null;

  return (
    <div className="nx-stack">
      <SelectField
        label={props.label}
        hint={props.hint}
        {...(props.none === undefined && {
          placeholder: models.status === 'loading' ? 'Loading models' : 'Choose a model',
        })}
        value={id ?? ''}
        onChange={(chosen) => onChange(chosen ? { id: chosen, allowed: null } : null)}
        options={[
          ...(props.none === undefined ? [] : [{ value: '', label: props.none }]),
          ...(models.status === 'ready' ? models.data.items : []).map((it) => ({
            value: it.id,
            label: it.sample_data ? `${it.name} (sample data)` : it.name,
          })),
        ]}
      />
      {models.status === 'error' && (
        <ErrorState problem={models.problem} onRetry={models.reload} compact />
      )}
      {decision.status === 'error' && (
        <ErrorState problem={decision.problem} onRetry={decision.reload} compact />
      )}
      {answer &&
        (answer.allowed ? (
          <Notice tone={answer.warnings.length > 0 ? 'warn' : 'info'} title={answer.reason}>
            {[
              ...answer.warnings,
              answer.approved_by && `Approved by ${answer.approved_by}.`,
              answer.note,
            ]
              .filter(Boolean)
              .join(' ')}
          </Notice>
        ) : (
          <Refusal
            title="This model is locked for this purpose"
            rule={
              answer.terms_name
                ? `${answer.terms_name}, version ${answer.terms_version ?? 'not known'}`
                : 'Terms are not known'
            }
            because={answer.reason}
            nextStep={answer.next_step}
          />
        ))}
    </div>
  );
}
