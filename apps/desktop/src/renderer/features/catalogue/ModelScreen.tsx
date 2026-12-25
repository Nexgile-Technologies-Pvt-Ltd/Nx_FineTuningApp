/** One model: its facts with their sources, and what the licence gate says (CAT-1, CAT-4, CAT-5). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ConfirmDialog,
  DataTable,
  Dialog,
  formatBytes,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  PlaceLabel,
  Refusal,
  StatusLabel,
  TextField,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { ApprovalForm } from './ApprovalForm';
import { FilesCard } from './FilesCard';
import {
  type Approval,
  type Condition,
  countryName,
  type Decision,
  formatDay,
  formatParameters,
  formatTokens,
  KINDS,
  type Licence,
  LicenceLabel,
  type ModelDetails,
  NotLegalAdvice,
  PURPOSES,
  RULES,
  RunsHereLabel,
  Source,
  USES,
} from './words';

export function ModelScreen({ params, query }: ScreenProps) {
  const id = params['id'] ?? '';
  const place = {
    ...(query.get('project') ? { project_id: query.get('project') ?? '' } : {}),
    ...(query.get('line') ? { line_id: query.get('line') ?? '' } : {}),
  };
  const model = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/catalogue/models/{model_id}', {
          signal,
          params: { path: { model_id: id }, query: place },
        }),
      ),
    [id, query.toString()],
  );
  return (
    <Load state={model} loadingLabel="Loading the model">
      {(details) => (
        <Details model={details} place={place} reload={'reload' in model ? model.reload : noop} />
      )}
    </Load>
  );
}

function noop() {}

export interface Place {
  project_id?: string;
  line_id?: string;
}

function Details(props: { model: ModelDetails; place: Place; reload: () => void }) {
  const { model, place, reload } = props;
  const hasFiles = model.kind === 'open_weights' || model.kind === 'imported';
  return (
    <div className="nx-stack">
      <PageHeader title={model.name} trail={<Link to="/catalogue">Model catalogue</Link>}>
        {KINDS[model.kind]}. {USES[model.use]}.{' '}
        {model.kind === 'hosted' && <PlaceLabel local={false} />}
      </PageHeader>
      <GateCard model={model} place={place} reload={reload} />
      {hasFiles && <FilesCard model={model} />}
      <FactsCard model={model} />
      <LicenceCard model={model} />
      {model.approvals.length > 0 && <ApprovalsCard model={model} reload={reload} />}
    </div>
  );
}

function GateCard({
  model,
  place,
  reload,
}: {
  model: ModelDetails;
  place: Place;
  reload: () => void;
}) {
  const [attaching, setAttaching] = useState(false);
  const [confirming, setConfirming] = useState<Condition | null>(null);
  const canAttach = model.decisions.some(
    (it) => it.code === 'approval_needed' || it.code === 'approval_ended',
  );
  return (
    <Card
      title="What you may use it for"
      actions={
        canAttach && <Button onClick={() => setAttaching(true)}>Attach a legal approval</Button>
      }
    >
      <div className="nx-stack">
        {model.decisions.map((decision) => (
          <Answer
            key={decision.purpose}
            model={model}
            decision={decision}
            onConfirm={(condition) => setConfirming(condition)}
          />
        ))}
        <NotLegalAdvice />
      </div>
      <Dialog
        open={attaching}
        title={`Attach a legal approval for ${model.name}`}
        onClose={() => setAttaching(false)}
        size="large"
      >
        <ApprovalForm
          model={model}
          place={place}
          onCancel={() => setAttaching(false)}
          onSaved={() => {
            setAttaching(false);
            reload();
          }}
        />
      </Dialog>
      <ConfirmDialog
        open={confirming !== null}
        title="Is this condition of the licence met?"
        confirmLabel="Confirm the condition"
        onClose={() => setConfirming(null)}
        onConfirm={async () => {
          if (!confirming) return;
          await unwrap(
            engine.POST('/api/v1/catalogue/models/{model_id}/conditions/{condition_id}/confirm', {
              params: {
                path: { model_id: model.id, condition_id: confirming.id },
              },
            }),
          );
          reload();
        }}
      >
        <p>{confirming?.text}</p>
        {confirming && <Source url={confirming.source_url}>Read the licence</Source>}
        <p>
          The activity log notes that you confirmed it. A new version of the licence asks again.
        </p>
      </ConfirmDialog>
    </Card>
  );
}

function Answer(props: {
  model: ModelDetails;
  decision: Decision;
  onConfirm: (condition: Condition) => void;
}) {
  const { decision, onConfirm } = props;
  const purpose = PURPOSES[decision.purpose];
  const terms = decision.terms_url && (
    <Source url={decision.terms_url}>
      {decision.terms_name}, {decision.terms_version}, read on {formatDay(decision.terms_read_on)}
    </Source>
  );
  if (decision.allowed) {
    return (
      <section aria-label={purpose.title}>
        <h3>{purpose.title}</h3>
        <p className="nx-hint">{purpose.hint}</p>
        <StatusLabel tone="good">Allowed</StatusLabel>
        <p>
          {decision.reason} {terms}
        </p>
        {decision.warnings.map((text) => (
          <Notice key={text} tone="warn">
            {text}
          </Notice>
        ))}
      </section>
    );
  }
  const [condition] = decision.unconfirmed_conditions;
  return (
    <Refusal
      title={`${purpose.title}: not allowed`}
      rule={
        <>
          {RULES[decision.code]} {terms}
        </>
      }
      because={decision.reason}
      nextStep={decision.next_step}
      action={
        condition && (
          <Button onClick={() => onConfirm(condition)}>Confirm that the condition is met</Button>
        )
      }
    />
  );
}

interface FactView {
  value: ReactNode;
  fact: {
    source_url: string | null;
    read_on: string | null;
    note: string | null;
  };
}

function fact(source: FactView['fact'], value: ReactNode): ReactNode {
  return (
    <>
      {value}
      {source.source_url && (
        <span className="nx-hint">
          {' '}
          (<Source url={source.source_url}>source</Source>, read on {formatDay(source.read_on)})
        </span>
      )}
      {source.note && <div className="nx-hint">{source.note}</div>}
    </>
  );
}

function FactsCard({ model }: { model: ModelDetails }) {
  const mixture = model.active_parameters.value !== model.parameters.value;
  return (
    <Card title="Facts">
      <KeyValueList
        items={[
          {
            label: 'Runs on this computer',
            value: (
              <>
                <RunsHereLabel result={model.runs_here.result} />
                <div className="nx-hint">
                  {model.runs_here.reason}
                  {model.runs_here.needed_bytes !== null &&
                    ` To answer with 4-bit weights it needs about ${formatBytes(model.runs_here.needed_bytes)} of memory.`}
                </div>
              </>
            ),
          },
          {
            label: 'Parameters',
            value: fact(model.parameters, formatParameters(model.parameters.value)),
          },
          ...(mixture
            ? [
                {
                  label: 'Active for each token',
                  value: fact(
                    model.active_parameters,
                    formatParameters(model.active_parameters.value),
                  ),
                },
              ]
            : []),
          {
            label: 'Context length',
            value: fact(model.context_length, formatTokens(model.context_length.value)),
          },
          ...(model.max_output_tokens.value !== null
            ? [
                {
                  label: 'Longest answer',
                  value: fact(model.max_output_tokens, formatTokens(model.max_output_tokens.value)),
                },
              ]
            : []),
          {
            label: 'Download',
            value: fact(
              model.download_bytes,
              model.download_bytes.value === null
                ? 'unknown'
                : formatBytes(model.download_bytes.value),
            ),
          },
          {
            label: 'GPU need, in the publisher’s words',
            value: fact(model.gpu_need, model.gpu_need.value ?? 'unknown'),
          },
          {
            label: 'Publisher',
            value: fact(model.publisher, model.publisher.value ?? 'unknown'),
          },
          {
            label: 'Country of origin',
            value: fact(model.origin_country, countryName(model.origin_country.value)),
          },
          {
            label: 'Learned from a restricted model',
            value: fact(
              model.trained_on_restricted_output,
              { true: 'Yes', false: 'No', null: 'unknown' }[
                String(model.trained_on_restricted_output.value) as 'true' | 'false' | 'null'
              ],
            ),
          },
          ...(model.retires_on.value !== null || model.retires_on.note
            ? [
                {
                  label: 'Retires on',
                  value: fact(
                    model.retires_on,
                    model.retires_on.value ? formatDay(model.retires_on.value) : 'unknown',
                  ),
                },
              ]
            : []),
          ...(model.repository
            ? [
                {
                  label: 'Files checked',
                  value: (
                    <>
                      {model.repository} at commit <code>{model.revision}</code>
                    </>
                  ),
                },
              ]
            : []),
          ...(model.aliases.length > 0
            ? [{ label: 'Also known as', value: model.aliases.join(', ') }]
            : []),
        ]}
      />
    </Card>
  );
}

function LicenceText({ licence }: { licence: Licence | null }) {
  if (!licence) return <>unknown, so the model is refused</>;
  return (
    <>
      <LicenceLabel name={licence.name} kind={licence.licence_class} /> {licence.summary}{' '}
      <Source url={licence.url}>Read it</Source>
      <span className="nx-hint">
        {' '}
        (version: {licence.version}, read on {formatDay(licence.read_on)})
      </span>
    </>
  );
}

function LicenceCard({ model }: { model: ModelDetails }) {
  return (
    <Card title="Licences">
      <div className="nx-stack">
        {(model.terms.length > 1 || model.chain.length > 1) && (
          <p>Several licences apply. The strictest one decides.</p>
        )}
        {model.chain.map((step) => (
          <div key={step.model_id}>
            {model.chain.length > 1 && <h3>{step.model_name}</h3>}
            <p>
              {step.code_licence && 'Weights: '}
              <LicenceText licence={step.weights_licence} />
            </p>
            {step.code_licence && (
              <p>
                Code: <LicenceText licence={step.code_licence} />
              </p>
            )}
          </div>
        ))}
        {model.further_terms.map((licence) => (
          <p key={licence.name}>
            On another route: <LicenceText licence={licence} />
          </p>
        ))}
      </div>
    </Card>
  );
}

function scopeWords(approval: Approval): string {
  const names = {
    workspace: 'Whole workspace',
    business_unit: 'Business unit',
    project: 'Project',
    line: 'Model line',
  };
  return [names[approval.scope_kind], approval.scope_id].filter(Boolean).join(' ');
}

function approvalState(approval: Approval): ReactNode {
  const today = new Date().toISOString().slice(0, 10);
  if (approval.revoked_at) return <StatusLabel tone="bad">Ended by you</StatusLabel>;
  if (approval.ends_on < today) return <StatusLabel tone="bad">Ended</StatusLabel>;
  if (approval.starts_on > today) return <StatusLabel tone="quiet">Not started</StatusLabel>;
  return <StatusLabel tone="good">Counts now</StatusLabel>;
}

function ApprovalsCard({ model, reload }: { model: ModelDetails; reload: () => void }) {
  const [ending, setEnding] = useState<Approval | null>(null);
  const [reason, setReason] = useState('');
  return (
    <Card title="Legal approvals">
      <DataTable
        label="Legal approvals"
        layout="fit"
        rowId={(row) => row.id}
        rows={model.approvals}
        columns={[
          { id: 'state', header: 'State', cell: approvalState },
          { id: 'scope', header: 'Covers', cell: scopeWords, grow: 2 },
          { id: 'by', header: 'Approved by', cell: (row) => row.approved_by },
          {
            id: 'confirmed',
            header: 'Attached by',
            cell: (row) => row.confirmed_by,
          },
          {
            id: 'dates',
            header: 'From and until',
            cell: (row) => `${formatDay(row.starts_on)} to ${formatDay(row.ends_on)}`,
            grow: 2,
          },
          {
            id: 'document',
            header: 'Document',
            cell: (row) =>
              row.document_bytes === 0 ? `${row.document_name} (empty file)` : row.document_name,
            grow: 2,
          },
          {
            id: 'action',
            header: 'Action',
            cell: (row) =>
              row.revoked_at ? (
                (row.revoked_reason ?? '')
              ) : (
                <Button size="small" onClick={() => setEnding(row)}>
                  End now
                </Button>
              ),
          },
        ]}
      />
      <ConfirmDialog
        open={ending !== null}
        danger
        title="End this approval now?"
        confirmLabel="End the approval"
        onClose={() => {
          setEnding(null);
          setReason('');
        }}
        onConfirm={async () => {
          if (!ending) return;
          await unwrap(
            engine.POST('/api/v1/catalogue/approvals/{approval_id}/revoke', {
              params: { path: { approval_id: ending.id } },
              body: { reason },
            }),
          );
          reload();
        }}
      >
        <p>
          {model.name} is locked again at once, also for runs that are under way. The approval stays
          in this list.
        </p>
        <TextField label="Why does it end?" value={reason} onChange={setReason} maxLength={300} />
      </ConfirmDialog>
    </Card>
  );
}
