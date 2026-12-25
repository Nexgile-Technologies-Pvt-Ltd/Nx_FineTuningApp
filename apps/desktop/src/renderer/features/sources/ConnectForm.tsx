import type { Schemas } from '@nexgile/api-client';
import { RadioField } from '@nexgile/ui';
import { useState } from 'react';
import { closedAddresses } from './AllowAddresses';
import { RemoteForm } from './RemoteForm';
import { placeOf, REMOTE_KINDS, remoteKind } from './remote';
import { FolderForm } from './SourceForm';

const FOLDER = 'local_folder';

/** The place is named already, and nobody has to allow anything or sign in. */
const isReady = (source: Schemas['SourceInfo']) =>
  placeOf(source) !== null &&
  closedAddresses(source).length === 0 &&
  source.settings['sign_in'] !== 'user';

/** First the kind of source, then what this kind has to know. */
export function ConnectForm(props: {
  projectId: string;
  /** `next` is the screen that comes after this one. */
  onSaved: (sourceId: string, next: 'scope' | 'place') => void;
  onCancel: () => void;
}) {
  const { projectId, onSaved, onCancel } = props;
  const [chosen, setChosen] = useState(FOLDER);
  const kind = remoteKind(chosen);
  return (
    <div className="nx-stack">
      <RadioField
        label="Where are the documents?"
        value={chosen}
        onChange={setChosen}
        options={[
          { value: FOLDER, label: 'In a folder on this computer or on a connected drive' },
          ...REMOTE_KINDS.map((known) => ({ value: known.kind, label: `In ${known.label}` })),
        ]}
      />
      {kind ? (
        <RemoteForm
          key={kind.kind}
          kind={kind}
          projectId={projectId}
          onSaved={(saved) => onSaved(saved.id, isReady(saved) ? 'scope' : 'place')}
          onCancel={onCancel}
        />
      ) : (
        <FolderForm
          projectId={projectId}
          onSaved={(id) => onSaved(id, 'scope')}
          onCancel={onCancel}
        />
      )}
    </div>
  );
}
