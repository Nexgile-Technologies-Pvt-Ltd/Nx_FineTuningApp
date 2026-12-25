/** Attaches a legal approval. The app keeps the document and says that it cannot judge it. */
import { unwrap } from '@nexgile/api-client';
import {
  CheckboxField,
  FileDrop,
  Form,
  formatBytes,
  Notice,
  SelectField,
  TextField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';
import type { Place } from './ModelScreen';
import {
  formatDay,
  type ModelDetails,
  type NewApproval,
  NotLegalAdvice,
  type ScopeKind,
} from './words';

const MAX_BYTES = 20_000_000;

function today(): string {
  return new Date().toISOString().slice(0, 10);
}

async function toBase64(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let text = '';
  for (let at = 0; at < bytes.length; at += 0x8000) {
    text += String.fromCharCode(...bytes.subarray(at, at + 0x8000));
  }
  return btoa(text);
}

export function ApprovalForm(props: {
  model: ModelDetails;
  place: Place;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const { model, place, onSaved, onCancel } = props;
  const [file, setFile] = useState<File | null>(null);
  const [statement, setStatement] = useState<{ text: string; for: string } | null>(null);
  const form = useForm({
    initial: {
      scope: (place.line_id ? 'line' : place.project_id ? 'project' : 'workspace') as ScopeKind,
      unit: '',
      approved_by: '',
      confirmed_by: '',
      starts_on: today(),
      ends_on: '',
      confirmed: false,
    },
    validate: (values) => ({
      unit: values.scope === 'business_unit' && !values.unit.trim() ? 'Enter its name.' : null,
      approved_by: values.approved_by.trim()
        ? null
        : 'Enter the name of the person who approved it.',
      confirmed_by: values.confirmed_by.trim() ? null : 'Enter your name.',
      starts_on: values.starts_on ? null : 'Enter the first day.',
      ends_on: !values.ends_on
        ? 'Enter the last day on which it counts.'
        : values.ends_on < values.starts_on
          ? 'Enter a day after the first day.'
          : null,
      confirmed: statement && !values.confirmed ? 'Read the sentence, then tick this box.' : null,
    }),
    onSubmit: async (values) => {
      if (!file) {
        throw {
          code: 'catalogue.no_document',
          detail: 'No document is attached.',
          next_step: 'Add the document that holds the approval.',
        };
      }
      const scopeId = {
        workspace: null,
        business_unit: values.unit.trim(),
        project: place.project_id ?? null,
        line: place.line_id ?? null,
      }[values.scope];
      const body: NewApproval = {
        model_id: model.id,
        scope: { kind: values.scope, id: scopeId },
        document_name: file.name,
        document_base64: await toBase64(file),
        approved_by: values.approved_by,
        confirmed_by: values.confirmed_by,
        starts_on: values.starts_on,
        ends_on: values.ends_on,
        confirmed_statement: statement?.text ?? '',
      };
      const wanted = await unwrap(engine.POST('/api/v1/catalogue/approvals/statement', { body }));
      if (!values.confirmed || statement?.text !== wanted.text) {
        // First the sentence, then the tick, then the button again.
        setStatement({ text: wanted.text, for: file.name });
        form.set('confirmed', false);
        throw {
          code: 'catalogue.approval_confirmation_needed',
          detail: 'The app cannot judge the document, so you have to confirm what it says.',
          next_step: 'Read the sentence above, tick the box and press the button again.',
        };
      }
      await unwrap(engine.POST('/api/v1/catalogue/approvals', { body }));
      onSaved();
    },
  });
  const [terms] = model.terms;

  return (
    <Form
      form={form}
      submitLabel={statement ? 'Attach the approval' : 'Check the approval'}
      onCancel={onCancel}
    >
      {terms && (
        <Notice tone="info" title={`${terms.name}, ${terms.version}`}>
          {terms.summary}{' '}
          <a href={terms.url} target="_blank" rel="noreferrer">
            Read the terms
          </a>
        </Notice>
      )}
      <FileDrop
        label="Document that holds the approval"
        multiple={false}
        maxBytes={MAX_BYTES}
        onFiles={([added]) => {
          setFile(added ?? null);
          setStatement(null);
        }}
      >
        {file && (
          <p>
            Added: {file.name}, {formatBytes(file.size)}
            {file.size === 0 && '. This file is empty.'}
          </p>
        )}
      </FileDrop>
      <SelectField<ScopeKind>
        label="What it covers"
        {...form.field('scope')}
        options={[
          { value: 'workspace', label: 'The whole workspace' },
          { value: 'business_unit', label: 'One business unit' },
          ...(place.project_id ? [{ value: 'project' as const, label: 'This project only' }] : []),
          ...(place.line_id ? [{ value: 'line' as const, label: 'This model line only' }] : []),
        ]}
      />
      {form.values.scope === 'business_unit' && (
        <TextField label="Business unit" {...form.field('unit')} maxLength={200} />
      )}
      <TextField
        label="Approved by"
        hint="The person who gave the approval, for example your counsel."
        maxLength={200}
        {...form.field('approved_by')}
      />
      <TextField
        label="Your name"
        hint="The activity log keeps who confirmed the document."
        maxLength={200}
        {...form.field('confirmed_by')}
      />
      <TextField type="date" label="Counts from" {...form.field('starts_on')} />
      <TextField
        type="date"
        label="Counts until"
        hint="On the day after, the model is locked again."
        {...form.field('ends_on')}
      />
      {statement && (
        <Notice tone="warn" title="The app cannot judge the content of a document">
          <CheckboxField label={statement.text} {...form.check('confirmed')} />
        </Notice>
      )}
      {form.values.ends_on && (
        <p className="nx-hint">The last day is {formatDay(form.values.ends_on)}, in UTC.</p>
      )}
      <NotLegalAdvice />
    </Form>
  );
}
