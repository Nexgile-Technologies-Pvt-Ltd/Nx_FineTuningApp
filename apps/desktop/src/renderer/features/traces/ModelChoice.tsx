import { ErrorState, Notice, Refusal, SelectField, useRequest } from '@nexgile/ui';
import { checkLicence, loadModels, type Purpose } from './answers';

/** One model of the catalogue for one purpose, with what the licence gate says about it. */
export function ModelChoice(props: {
  label: string;
  hint: string;
  purpose: Purpose;
  projectId: string;
  /** What it means to choose none. Left out when a model is needed. */
  none?: string;
  value: string;
  onChange: (modelId: string) => void;
  error?: string | null;
}) {
  const { label, hint, purpose, projectId, none, value, onChange, error } = props;
  const models = useRequest((signal) => loadModels(projectId, signal), [projectId]);
  const licence = useRequest(
    async (signal) => (value ? checkLicence(value, purpose, projectId, signal) : null),
    [value, purpose, projectId],
  );
  const answer = licence.status === 'ready' ? licence.data : null;
  return (
    <div className="nx-stack">
      <SelectField
        label={label}
        hint={hint}
        error={error ?? null}
        value={value}
        onChange={onChange}
        {...(none === undefined && {
          placeholder: models.status === 'loading' ? 'Loading models' : 'Choose a model',
        })}
        options={[
          ...(none === undefined ? [] : [{ value: '', label: none }]),
          ...(models.status === 'ready' ? models.data : []).map((it) => ({
            value: it.id,
            label: it.sample_data ? `${it.name} (sample data)` : it.name,
          })),
        ]}
      />
      {models.status === 'error' && (
        <ErrorState problem={models.problem} onRetry={models.reload} compact />
      )}
      {licence.status === 'error' && (
        <ErrorState problem={licence.problem} onRetry={licence.reload} compact />
      )}
      {answer?.allowed && (
        <Notice tone={answer.warnings.length > 0 ? 'warn' : 'info'} title={answer.reason}>
          {[...answer.warnings, answer.note].join(' ')}
        </Notice>
      )}
      {answer && !answer.allowed && (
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
      )}
    </div>
  );
}
