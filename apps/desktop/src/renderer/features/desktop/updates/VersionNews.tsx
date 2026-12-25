/** In the top bar: a link when a new version waits, and a window once after a change of the version. */
import { Button, Dialog, formatDateTime } from '@nexgile/ui';
import type { UpdateNews } from '../../../../preload/contract';
import { updates, useUpdates } from './updates';

export function VersionNews() {
  const state = useUpdates();
  if (!state) return null;
  const { found, news } = state;
  const waits = found !== null && found.held === null;
  return (
    <>
      {waits && <a href="#/settings">Version {found.version} is available</a>}
      {news && <News news={news} />}
    </>
  );
}

function News({ news }: { news: UpdateNews }) {
  const close = () => void updates()?.seen();
  return (
    <Dialog
      open
      title={title(news)}
      onClose={close}
      footer={
        <Button variant="primary" onClick={close}>
          Continue
        </Button>
      }
    >
      <div className="nx-stack">
        <Text news={news} />
      </div>
    </Dialog>
  );
}

function title(news: UpdateNews): string {
  switch (news.kind) {
    case 'updated':
      return `The app is now at version ${news.to}`;
    case 'not_installed':
      return `Version ${news.to} was not installed`;
    case 'went_back':
      return `The app is back at version ${news.to}`;
  }
}

function Text({ news }: { news: UpdateNews }) {
  if (news.kind === 'updated') {
    return (
      <p>
        It was at version {news.from} before. Your workspaces open as usual. If something does not
        work any more, you can go back in the settings under “Updates”.
      </p>
    );
  }
  if (news.kind === 'not_installed') {
    return (
      <p>
        Version {news.from} still runs, and nothing was changed. Security software often stops an
        installer that it does not know. You can try again in the settings under “Updates”.
      </p>
    );
  }
  return (
    <>
      <p>
        {news.asked
          ? `You left version ${news.from}.`
          : `Version ${news.from} did not work on this computer, so the app returned by itself.`}{' '}
        It does not install version {news.from} again by itself.
      </p>
      {news.restored.length > 0 && (
        <>
          <p>
            These workspaces are back at the copy from right before the update. What changed later
            is in the folder “damaged” of the workspace, for support:
          </p>
          <ul>
            {news.restored.map(({ name, copyFrom }) => (
              <li key={name + copyFrom}>
                <strong dir="auto">{name}</strong>: copy of {formatDateTime(copyFrom)}
              </li>
            ))}
          </ul>
        </>
      )}
      {news.failed.length > 0 && (
        <p>
          This version cannot open: <span dir="auto">{news.failed.join(', ')}</span>. Install
          version {news.from} again to use it. Its files were not changed.
        </p>
      )}
      {news.reason && (
        <p className="nx-hint">
          Code for support: <code>{news.reason}</code>
        </p>
      )}
    </>
  );
}
