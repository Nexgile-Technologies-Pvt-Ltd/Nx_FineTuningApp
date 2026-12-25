/** Archive or delete a model line or a project, after the engine has said what that means. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { Button, ConfirmDialog, Dialog, formatNumber, Load, useRequest } from '@nexgile/ui';
import { engine } from '../../app/engine';

type Loss = Schemas['LossView'];
export type Removal = 'archive' | 'delete';

export interface RemoveDialogProps {
  kind: 'line' | 'project';
  id: string;
  name: string;
  removal: Removal;
  onDone: () => void;
  onClose: () => void;
}

const THING = { line: 'model line', project: 'project' } as const;

export function RemoveDialog(props: RemoveDialogProps) {
  const { kind, id, name, removal, onClose } = props;
  const thing = THING[kind];
  const loss = useRequest(
    (signal) => {
      const query = { action: removal };
      return unwrap(
        kind === 'line'
          ? engine.GET('/api/v1/projects/lines/{line_id}/loss', {
              params: { path: { line_id: id }, query },
              signal,
            })
          : engine.GET('/api/v1/projects/{project_id}/loss', {
              params: { path: { project_id: id }, query },
              signal,
            }),
      );
    },
    [kind, id, removal],
  );
  const verb = removal === 'archive' ? 'Archive' : 'Delete';

  if (loss.status !== 'ready' || loss.data.blockers.length > 0) {
    return (
      <Dialog
        open
        title={
          loss.status === 'ready'
            ? `“${name}” cannot be ${removal}d now`
            : `${verb} the ${thing} “${name}”?`
        }
        size="small"
        onClose={onClose}
        footer={<Button onClick={onClose}>Close</Button>}
      >
        <Load state={loss} loadingLabel="Looking at what belongs to it">
          {(data) => <Blockers loss={data} onAgain={() => 'reload' in loss && loss.reload()} />}
        </Load>
      </Dialog>
    );
  }

  return (
    <ConfirmDialog
      open
      title={`${verb} the ${thing} “${name}”?`}
      confirmLabel={`${verb} ${thing}`}
      danger={removal === 'delete'}
      {...(removal === 'delete' ? { typeToConfirm: name } : {})}
      onConfirm={async () => {
        await remove(props);
        props.onDone();
      }}
      onClose={onClose}
    >
      {removal === 'archive' ? (
        <p>
          {kind === 'line'
            ? 'It becomes read-only and leaves the list. Nothing is deleted, and you can restore it at any time.'
            : 'The project and all its model lines become read-only. Nothing is deleted, and you can restore it at any time.'}
        </p>
      ) : (
        <Losses loss={loss.data} thing={thing} />
      )}
    </ConfirmDialog>
  );
}

async function remove({ kind, id, name, removal }: RemoveDialogProps): Promise<void> {
  if (kind === 'line') {
    const path = { line_id: id };
    if (removal === 'archive') {
      await unwrap(engine.POST('/api/v1/projects/lines/{line_id}/archive', { params: { path } }));
    } else {
      const query = { confirm_name: name };
      await unwrap(engine.DELETE('/api/v1/projects/lines/{line_id}', { params: { path, query } }));
    }
    return;
  }
  const path = { project_id: id };
  if (removal === 'archive') {
    await unwrap(engine.POST('/api/v1/projects/{project_id}/archive', { params: { path } }));
  } else {
    const query = { confirm_name: name };
    await unwrap(engine.DELETE('/api/v1/projects/{project_id}', { params: { path, query } }));
  }
}

function Blockers(props: { loss: Loss; onAgain: () => void }) {
  return (
    <div className="nx-stack">
      <ul>
        {props.loss.blockers.map((blocker) => (
          <li key={`${blocker.job_id}${blocker.reason}`} dir="auto">
            {blocker.reason} {blocker.next_step}
          </li>
        ))}
      </ul>
      <div>
        <Button icon="refresh" onClick={props.onAgain}>
          Check again
        </Button>
      </div>
    </div>
  );
}

function Losses({ loss, thing }: { loss: Loss; thing: string }) {
  return (
    <div className="nx-stack">
      <p>This cannot be undone. Lost for good:</p>
      <ul>
        <li>the {thing} itself</li>
        {loss.deleted.map((one) => (
          <li key={one.kind}>
            {one.kind}: {formatNumber(one.count)}
          </li>
        ))}
      </ul>
      {loss.kept.length > 0 && (
        <>
          <p>These stay:</p>
          <ul>
            {loss.kept.map((one) => (
              <li key={`${one.kind}${one.kept_because}`} dir="auto">
                {one.kind}: {formatNumber(one.count)}. {one.kept_because}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
