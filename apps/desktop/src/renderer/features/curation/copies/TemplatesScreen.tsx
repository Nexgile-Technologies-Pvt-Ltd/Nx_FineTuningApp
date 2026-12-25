import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  CheckboxField,
  EmptyState,
  Form,
  Load,
  Notice,
  PageHeader,
  plural,
  TextAreaField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import type { ScreenProps } from '../../../app/feature';
import { NoProject, pathTo, projectOf, Trail } from '../project';

type Part = Schemas['TemplatePart'];

/** Text of forms and letters that many documents share, and that says nothing about copies. */
export function TemplatesScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const [saved, setSaved] = useState(0);
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/curation/duplicates/template-parts', {
          params: { query: { project_id: projectId ?? '' } },
          signal,
        }),
      ),
    [projectId],
  );
  if (!projectId) return <NoProject />;
  return (
    <div className="nx-stack">
      <PageHeader title="Template parts" trail={<Trail projectId={projectId} />}>
        Forms share most of their text, so they look like duplicates. Leave the shared parts out of
        the comparison. They stay in the documents.
      </PageHeader>
      <Load state={state} loadingLabel="Loading the template parts">
        {(parts) => (
          <Parts
            key={saved}
            projectId={projectId}
            parts={parts}
            saved={saved > 0}
            onSaved={() => {
              setSaved((now) => now + 1);
              if (state.status === 'ready') state.reload();
            }}
          />
        )}
      </Load>
    </div>
  );
}

function Parts(props: { projectId: string; parts: Part[]; saved: boolean; onSaved: () => void }) {
  const { projectId, parts, saved, onSaved } = props;
  const form = useForm({
    initial: { ignored: parts.filter((row) => row.ignored).map((row) => row.id), text: '' },
    onSubmit: async ({ ignored, text }) => {
      await unwrap(
        engine.PUT('/api/v1/curation/duplicates/template-parts', {
          body: { project_id: projectId, ignored_ids: ignored, add_text: text },
        }),
      );
      onSaved();
    },
  });
  const { ignored } = form.values;
  return (
    <Card title="Paragraphs in many documents">
      {saved && (
        <Notice
          tone="good"
          title="Saved. Look for duplicates again to use it."
          action={<Link to={pathTo('?tab=duplicates', projectId)}>Go to the duplicates</Link>}
        />
      )}
      <Form form={form} submitLabel="Save">
        {parts.length === 0 ? (
          <EmptyState title="No shared paragraphs were found">
            Look for duplicates first. Paragraphs that stand in five or more documents appear here.
          </EmptyState>
        ) : (
          <ul className="cur-plain">
            {parts.map((row) => (
              <li key={row.id}>
                <CheckboxField
                  label={row.text}
                  hint={
                    row.documents > 0
                      ? `In ${plural(row.documents, 'document', 'documents')}`
                      : 'Added by hand'
                  }
                  checked={ignored.includes(row.id)}
                  onChange={(on) =>
                    form.set(
                      'ignored',
                      on ? [...ignored, row.id] : ignored.filter((id) => id !== row.id),
                    )
                  }
                />
              </li>
            ))}
          </ul>
        )}
        <TextAreaField
          label="More text to leave out"
          hint="One paragraph in each line, exactly as it stands in the documents. Large and small letters do not matter."
          optional
          value={form.values.text}
          onChange={(text) => form.set('text', text)}
        />
      </Form>
    </Card>
  );
}
