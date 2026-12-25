/** Choose a model for one purpose, and see at once what the licence gate says about it. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { ErrorState, Notice, Refusal, SelectField, StatusLabel, useRequest } from '@nexgile/ui';
import { engine } from '../../app/engine';

type Purpose = Schemas['CheckIn']['purpose'];
type Place = Schemas['DatasetModelPlace'];

export interface ChosenModel {
  id: string;
  /** Null while the licence gate has not answered yet. */
  allowed: boolean | null;
}

/** What the user needs to know before a run starts: does it work without a connection? (DSK-4) */
const NEEDS: Record<Place['needs'], { tone: 'good' | 'info' | 'warn'; title: string }> = {
  nothing: { tone: 'good', title: 'Works without a connection' },
  connection: { tone: 'info', title: 'Needs a connection' },
  files: { tone: 'warn', title: 'Its files have to be loaded first, and that needs a connection' },
  pack: {
    tone: 'warn',
    title:
      'The model server has to be installed first. That needs a connection, or the pack as a file',
  },
  set_up: { tone: 'warn', title: 'Nothing can run this model yet' },
};

function Where({ place }: { place: Place }) {
  const { tone, title } = NEEDS[place.needs];
  if (tone === 'good') return <StatusLabel tone={tone}>{`${title}. ${place.detail}`}</StatusLabel>;
  return (
    <Notice tone={tone} title={title}>
      {`${place.detail} ${place.next_step}`.trim()}
    </Notice>
  );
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
  const place = useRequest(
    async (signal) =>
      id
        ? unwrap(
            engine.GET('/api/v1/datasets/model-place', {
              params: { query: { model_id: id } },
              signal,
            }),
          )
        : null,
    [id],
  );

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
      {place.status === 'error' && (
        <ErrorState problem={place.problem} onRetry={place.reload} compact />
      )}
      {answer?.allowed && place.status === 'ready' && place.data && <Where place={place.data} />}
    </div>
  );
}
