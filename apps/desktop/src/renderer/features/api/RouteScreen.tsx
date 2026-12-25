/** One route: what to send, and what comes back. */
import { Card, DataTable, EmptyState, KeyValueList, Load, PageHeader } from '@nexgile/ui';
import { Link } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { useDescription } from './ReferenceScreen';
import {
  answerOf,
  contentOf,
  type Description,
  type Field,
  parametersOf,
  type Route,
  routesOf,
} from './reference';

export function RouteScreen({ params }: ScreenProps) {
  const description = useDescription();
  return (
    <Load state={description} loadingLabel="Reading the routes of the app">
      {(whole) => {
        const route = routesOf(whole).find((it) => it.id === params.route);
        return route ? (
          <Details route={route} description={whole} />
        ) : (
          <div className="nx-stack">
            <PageHeader
              title="Route"
              trail={<Link to="/api/reference">Reference of the API</Link>}
            />
            <EmptyState title="This version of the app has no such route">
              Go back to the reference and search for what you need.
            </EmptyState>
          </div>
        );
      }}
    </Load>
  );
}

function Details({ route, description }: { route: Route; description: Description }) {
  const parameters = parametersOf(route, description);
  const sent = contentOf(route.about.requestBody, description);
  const answer = answerOf(route);
  const back = contentOf(answer?.content, description);
  const entries = route.about['x-audit'] ?? [];
  return (
    <div className="nx-stack">
      <PageHeader
        title={route.does.replace(/\.$/, '')}
        trail={<Link to="/api/reference">Reference of the API</Link>}
      >
        <code>
          {route.method} {route.path}
        </code>
      </PageHeader>
      <Card>
        <div className="nx-stack">
          {route.rest.split(/\n{2,}/).map((text) => text && <p key={text}>{text}</p>)}
          <KeyValueList
            items={[
              { label: 'Part of the app', value: route.part },
              {
                label: 'In the activity log',
                value: entries.length > 0 ? <code>{entries.join(', ')}</code> : 'No entry',
              },
            ]}
          />
        </div>
      </Card>
      {parameters.length > 0 && (
        <Card title="In the address">
          <Fields label="In the address" fields={parameters} sent />
        </Card>
      )}
      {sent && <Data title="What you send" content={sent} sent />}
      {back ? (
        <Data title={`What comes back, with the status ${answer?.status}`} content={back} />
      ) : (
        <Card title={`What comes back, with the status ${answer?.status ?? '200'}`}>
          <p>Nothing.</p>
        </Card>
      )}
      <Card title="When it is refused">
        <p>
          Every error has a <code>code</code> for your script, and <code>detail</code> and{' '}
          <code>next_step</code> for a person.
        </p>
      </Card>
    </div>
  );
}

function Data(props: {
  title: string;
  content: NonNullable<ReturnType<typeof contentOf>>;
  sent?: boolean;
}) {
  const { type, format, shapes } = props.content;
  return (
    <Card title={props.title}>
      <div className="nx-stack">
        <p>
          {format === 'application/json' ? (
            <>
              JSON: <strong>{type}</strong>
            </>
          ) : (
            <>
              A file or a text of the type <code>{format}</code>
            </>
          )}
        </p>
        {shapes.map((shape) => (
          <section key={shape.name} aria-label={shape.name} className="nx-stack">
            <h3>{shape.name}</h3>
            {shape.about && <p>{shape.about}</p>}
            <Fields label={shape.name} fields={shape.fields} sent={props.sent} />
          </section>
        ))}
      </div>
    </Card>
  );
}

/** Only for what is `sent` it matters which fields may be missing. */
function Fields(props: { label: string; fields: Field[]; sent?: boolean | undefined }) {
  const { label, fields, sent } = props;
  return (
    <DataTable
      label={label}
      layout="fit"
      rows={fields}
      rowId={(field) => field.name}
      whenEmpty={<EmptyState title="No fields">There is nothing inside.</EmptyState>}
      columns={[
        { id: 'name', header: 'Name', cell: (field) => <code>{field.name}</code>, grow: 2 },
        { id: 'type', header: 'Type', cell: (field) => field.type, grow: 3 },
        ...(sent
          ? [
              {
                id: 'required',
                header: 'Needed',
                cell: (field: Field) => (field.required ? <strong>Yes</strong> : 'No'),
              },
            ]
          : []),
        { id: 'about', header: 'About it', cell: (field) => field.about, grow: 4 },
      ]}
    />
  );
}
