import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Form,
  formatDate,
  formatDateTime,
  Notice,
  plural,
  TextAreaField,
  TextField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import {
  type Decision,
  type Facts,
  factLines,
  type Family,
  reasonText,
  type Version,
  VersionStateLabel,
} from './words';

/** What a person is doing with one document. Only one form is open at a time. */
type Action = 'answer' | 'retire' | 'keep' | 'back';

/** Every version with its evidence, and what the owner can decide. */
export function FamilyDetails(props: { projectId: string; family: Family; onChanged: () => void }) {
  const { projectId, onChanged } = props;
  const [family, setFamily] = useState(props.family);
  const [doing, setDoing] = useState<{ id: string; action: Action } | null>(null);

  async function done(words: string) {
    announce(words);
    setDoing(null);
    onChanged();
    // The family stays open, also when it has left the filter of the list.
    const page = await unwrap(
      engine.GET('/api/v1/curation/versions/families/{document_id}', {
        params: { path: { document_id: family.id }, query: { project_id: projectId } },
      }),
    );
    setFamily(page);
  }

  return (
    <ul className="cur-plain" aria-label="Versions, the oldest first">
      {family.documents.map((row) => (
        <li key={row.document_id} className="cur-copy">
          <OneVersion
            row={row}
            action={doing?.id === row.document_id ? doing.action : null}
            projectId={projectId}
            onAction={(action) => setDoing(action && { id: row.document_id, action })}
            onDone={done}
          />
        </li>
      ))}
    </ul>
  );
}

interface OneProps {
  row: Version;
  projectId: string;
  onDone: (words: string) => Promise<void>;
}

function OneVersion(
  props: OneProps & { action: Action | null; onAction: (action: Action | null) => void },
) {
  const { row, projectId, action, onAction, onDone } = props;
  const form = { row, projectId, onDone, onCancel: () => onAction(null) };
  const replaced = row.state === 'replaced' || row.state === 'replaced_later';
  const out = row.state === 'retired' || row.state === 'retires_later';
  // The owner kept it, and what the app reads still says that another version replaces it.
  const again = row.state === 'kept' && row.successor_id !== null && row.replaced_from !== null;
  return (
    <>
      <div className="cur-copy-head">
        <strong>{row.name}</strong>
        <VersionStateLabel row={row} />
      </div>
      <p className="nx-hint">{[row.source_name, row.path].join(', ')}</p>
      <FactList facts={row.facts} />
      {row.questions.map((item) => (
        <Notice key={item.question} tone="warn" title={item.text} />
      ))}
      {reasonText(row) && <p>{reasonText(row)}</p>}
      {row.elsewhere.length > 0 && (
        <p>{`For other areas: ${row.elsewhere.join(', ')}. Both apply at the same time.`}</p>
      )}
      {row.partly_replaced_by.length > 0 && (
        <p>{`${row.partly_replaced_by.join(', ')} covers only a part of this area, so this one stays for the rest.`}</p>
      )}
      {row.successor_is_gone && (
        <Notice tone="warn" title="The version that took its place is not used any more.">
          Bring this one back, or add the newer version again.
        </Notice>
      )}
      {out && row.changed_since && (
        <Notice tone="warn" title="The file changed after it was retired.">
          Look at it. If it holds the new rules now, bring it back.
        </Notice>
      )}
      {row.datasets.length > 0 && (
        <p className="nx-hint">
          {`Used in ${row.datasets
            .map((set) => `${set.name} (${plural(set.chunks, 'passage', 'passages')})`)
            .join(', ')}.`}
        </p>
      )}
      {row.history.length > 0 && <History decisions={row.history} />}
      {action === null && (
        <div className="cur-put">
          {(replaced || again) && (
            <Button
              size="small"
              variant={replaced ? 'primary' : 'secondary'}
              aria-label={`Retire ${row.name}`}
              onClick={() => onAction('retire')}
            >
              Retire
            </Button>
          )}
          {(replaced || row.state === 'ask') && (
            <Button size="small" aria-label={`Keep ${row.name}`} onClick={() => onAction('keep')}>
              Keep
            </Button>
          )}
          {out && (
            <Button
              size="small"
              aria-label={`Bring back ${row.name}`}
              onClick={() => onAction('back')}
            >
              Bring back
            </Button>
          )}
          {!out && (
            <Button
              size="small"
              variant={row.state === 'ask' ? 'primary' : 'secondary'}
              aria-label={`Change date or area: ${row.name}`}
              onClick={() => onAction('answer')}
            >
              Change date or area
            </Button>
          )}
        </div>
      )}
      {action === 'answer' && <AnswerForm {...form} />}
      {action === 'retire' && <RetireForm {...form} />}
      {action === 'keep' && <KeepForm {...form} />}
      {action === 'back' && <BackForm {...form} />}
    </>
  );
}

function FactList({ facts }: { facts: Facts }) {
  return (
    <dl className="cur-explain">
      {factLines(facts).map((row) => (
        <div key={row.label}>
          <dt>{row.label}</dt>
          <dd>{row.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function decided(row: Decision): string {
  const by = row.entered_by === row.owner_name ? '' : `, entered by ${row.entered_by}`;
  const who = `${row.owner_name}, ${formatDateTime(row.decided_at)}${by}`;
  switch (row.kind) {
    case 'retired':
      return `Retired from ${formatDate(row.retired_from)} because of “${row.successor_name ?? ''}”. Confirmed by ${who}.`;
    case 'kept':
      return `Kept by ${who}.`;
    case 'brought_back':
      return `Brought back by ${who}.`;
  }
}

/** Who decided what, with the evidence of that moment. It does not change later. */
function History({ decisions }: { decisions: Decision[] }) {
  return (
    <details>
      <summary>{`Decisions (${decisions.length})`}</summary>
      <ul className="cur-plain">
        {decisions.map((row) => (
          <li key={row.id}>
            <p>{decided(row)}</p>
            {row.reason && <p>{`Reason: ${row.reason}`}</p>}
            <p className="nx-hint">Known about this document at that moment:</p>
            <FactList facts={row.document_facts} />
            {row.successor_facts && (
              <>
                <p className="nx-hint">{`Known about “${row.successor_name ?? ''}”:`}</p>
                <FactList facts={row.successor_facts} />
              </>
            )}
          </li>
        ))}
      </ul>
    </details>
  );
}

// ---- Forms --------------------------------------------------------------------------------

type FormProps = OneProps & { onCancel: () => void };

const OWNER = {
  label: 'Owner of the document',
  hint: 'Who is responsible for this document and confirms it?',
} as const;
const noOwner = (name: string) => (name.trim() ? null : 'Enter the name of the owner.');

function AnswerForm({ row, projectId, onDone, onCancel }: FormProps) {
  const { facts } = row;
  const byPerson = (by: string | null) => by === 'person';
  const start = {
    day: byPerson(facts.date_said_by) ? (facts.effective_from ?? '') : '',
    areas: byPerson(facts.areas_said_by) ? facts.areas.join(', ') : '',
    version: byPerson(facts.version_said_by) ? (facts.version ?? '') : '',
  };
  const form = useForm({
    initial: start,
    onSubmit: async ({ day, areas, version }) => {
      const typed = areas.split(/[,;\n]/).filter((area) => area.trim());
      await unwrap(
        engine.PUT('/api/v1/curation/versions/documents/{document_id}/facts', {
          params: { path: { document_id: row.document_id } },
          body: {
            project_id: projectId,
            effective_from: day || null,
            version: version.trim() || null,
            areas: typed.length > 0 ? typed : null,
          },
        }),
      );
      await onDone('Saved. The versions were compared again.');
    },
  });
  return (
    <Form form={form} submitLabel="Save" onCancel={onCancel}>
      <p>
        Your answer counts before the text of the document. Leave a field empty to use the text.
      </p>
      <TextField label="Applies from" type="date" optional {...form.field('day')} />
      <TextField
        label="Area"
        optional
        hint="Countries or places with a comma between them, such as “Germany, Austria”, or “Everywhere”."
        {...form.field('areas')}
      />
      <TextField
        label="Version"
        optional
        hint="A number such as 2 or 2.1."
        {...form.field('version')}
      />
    </Form>
  );
}

function RetireForm({ row, projectId, onDone, onCancel }: FormProps) {
  const form = useForm({
    initial: { owner: '' },
    validate: ({ owner }) => ({ owner: noOwner(owner) }),
    onSubmit: async ({ owner }) => {
      await unwrap(
        engine.POST('/api/v1/curation/versions/documents/{document_id}/retire', {
          params: { path: { document_id: row.document_id } },
          body: {
            project_id: projectId,
            successor_id: row.successor_id ?? '',
            retired_from: row.replaced_from ?? '',
            owner_name: owner,
          },
        }),
      );
      await onDone(`${row.name} is retired from ${formatDate(row.replaced_from)}.`);
    },
  });
  return (
    <Form form={form} submitLabel="Retire" onCancel={onCancel}>
      <p>
        {`From ${formatDate(row.replaced_from)} it gives no passages for training. The file stays, and you can bring it back.`}
      </p>
      <TextField {...OWNER} {...form.field('owner')} />
    </Form>
  );
}

function KeepForm({ row, projectId, onDone, onCancel }: FormProps) {
  const form = useForm({
    initial: { owner: '', reason: '' },
    validate: ({ owner }) => ({ owner: noOwner(owner) }),
    onSubmit: async ({ owner, reason }) => {
      await unwrap(
        engine.POST('/api/v1/curation/versions/keep', {
          body: {
            project_id: projectId,
            document_ids: [row.document_id],
            owner_name: owner,
            reason,
          },
        }),
      );
      await onDone(`${row.name} stays in use.`);
    },
  });
  return (
    <Form form={form} submitLabel="Keep" onCancel={onCancel}>
      <p>It stays in use next to the other versions. The app does not ask again.</p>
      <TextField {...OWNER} {...form.field('owner')} />
      <TextAreaField label="Reason" optional rows={2} {...form.field('reason')} />
    </Form>
  );
}

function BackForm({ row, projectId, onDone, onCancel }: FormProps) {
  const form = useForm({
    initial: { owner: '', reason: '' },
    validate: ({ owner, reason }) => ({
      owner: noOwner(owner),
      reason: reason.trim() ? null : 'Write why this old version is needed.',
    }),
    onSubmit: async ({ owner, reason }) => {
      await unwrap(
        engine.POST('/api/v1/curation/versions/documents/{document_id}/bring-back', {
          params: { path: { document_id: row.document_id } },
          body: { project_id: projectId, owner_name: owner, reason },
        }),
      );
      await onDone(`${row.name} is in use again.`);
    },
  });
  return (
    <Form form={form} submitLabel="Bring back" onCancel={onCancel}>
      <TextField {...OWNER} {...form.field('owner')} />
      <TextAreaField
        label="Reason"
        rows={2}
        hint="For example: cases from 2024 are still open."
        {...form.field('reason')}
      />
    </Form>
  );
}
