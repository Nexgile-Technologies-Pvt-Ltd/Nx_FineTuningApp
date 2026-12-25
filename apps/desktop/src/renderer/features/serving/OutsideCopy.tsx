/** Everything that is written down about one copy at another place (SRV-9). */
import {
  Button,
  Card,
  DataTable,
  formatBytes,
  formatDateTime,
  KeyValueList,
  Notice,
  SidePanel,
  StatusLabel,
} from '@nexgile/ui';
import { copyState, type OutsideCopy, PLACES } from './words';

export function CopyDetails({ copy, onClose }: { copy: OutsideCopy; onClose: () => void }) {
  const { tone, word } = copyState(copy);
  return (
    <SidePanel
      open
      size="large"
      title={`${copy.version_name} at “${copy.place_name}”`}
      onClose={onClose}
      footer={<Button onClick={onClose}>Close</Button>}
    >
      <div className="nx-stack">
        {copy.differences.length > 0 && (
          <Notice tone="bad" title="It is not what the app has sent.">
            <List of={copy.differences} /> It does not answer any more. Find out who has changed it,
            then remove the copy and send the version again.
          </Notice>
        )}
        {copy.left.length > 0 && (
          <Notice tone="warn" title="The app could not remove everything there.">
            <List of={copy.left} />
          </Notice>
        )}
        <KeyValueList
          items={[
            { label: 'State', value: <StatusLabel tone={tone}>{word}</StatusLabel> },
            {
              label: 'Place',
              value: `${PLACES[copy.place_kind]}, ${copy.region}`,
            },
            { label: 'Its name there', value: <code>{copy.name}</code> },
            {
              label: 'Digest',
              value: copy.digest ? (
                <code className="sv-text">{copy.digest}</code>
              ) : (
                'Its files have not all arrived there.'
              ),
            },
            { label: 'Sent', value: formatDateTime(copy.sent_at) },
            {
              label: 'Answers since',
              value: copy.ready_at ? formatDateTime(copy.ready_at) : 'It never answered',
            },
            {
              label: 'Last check',
              value: copy.checked_at ? formatDateTime(copy.checked_at) : 'Never',
            },
            ...(copy.removed_at
              ? [{ label: 'Removed', value: formatDateTime(copy.removed_at) }]
              : []),
            {
              label: 'Cost',
              value: copy.cost_is_known
                ? 'In the cost ledger of the project'
                : 'Nobody knew the price. A person has confirmed that.',
            },
          ]}
        />
        {copy.things.length > 0 && (
          <Card title="What the app has made there">
            <List of={copy.things} />
          </Card>
        )}
        {copy.files.length > 0 && (
          <Card title="Files">
            <DataTable
              label="Files"
              layout="fit"
              rows={copy.files}
              rowId={(it) => it.name}
              columns={[
                {
                  id: 'name',
                  header: 'File',
                  cell: (it) => <span className="sv-text">{it.name}</span>,
                },
                { id: 'size', header: 'Size', cell: (it) => formatBytes(it.size) },
                {
                  id: 'digest',
                  header: 'SHA-256',
                  grow: 2,
                  cell: (it) => <code className="sv-text">{it.sha256}</code>,
                },
              ]}
            />
          </Card>
        )}
      </div>
    </SidePanel>
  );
}

function List({ of: items }: { of: string[] }) {
  return (
    <ul className="sv-text">
      {items.map((it) => (
        <li key={it}>{it}</li>
      ))}
    </ul>
  );
}
