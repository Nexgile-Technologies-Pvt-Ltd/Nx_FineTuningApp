import { RadioField } from '@nexgile/ui';
import { useState } from 'react';
import { RemoteForm } from './RemoteForm';
import { REMOTE_KINDS, remoteKind } from './remote';
import { FolderForm } from './SourceForm';

const FOLDER = 'local_folder';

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
          onSaved={(id) => onSaved(id, 'place')}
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
