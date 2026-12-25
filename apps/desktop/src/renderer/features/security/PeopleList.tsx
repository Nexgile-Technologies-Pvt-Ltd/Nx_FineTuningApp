/**
 * The login service sends its people and groups by itself (SCIM). An admin makes a token for it here, and
 * later lets the list decide who gets in.
 */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  CodeView,
  ConfirmDialog,
  ErrorState,
  formatDateTime,
  KeyValueList,
  Notice,
  type Problem,
  toProblem,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';

type Provider = Schemas['ProviderView'];
type Token = Schemas['PeopleListToken'];
type Asking = 'token' | 'decide' | 'let-go' | 'off';

const ASKS: Record<Asking, { title: string; confirm: string; text: string; danger?: boolean }> = {
  token: {
    title: 'Make a new token?',
    confirm: 'Make a new token',
    text: 'The token of today stops working now. Until you enter the new one at the login service, nobody whom you remove there is signed out here.',
  },
  decide: {
    title: 'Let the list decide who gets in?',
    confirm: 'Let the list decide',
    text: 'Only people from the list can sign in from now on, and their roles come from the groups in the list. Everybody else is signed out with their next click. The app refuses this if no admin would be left.',
  },
  'let-go': {
    title: 'Let each sign-in decide again?',
    confirm: 'Let each sign-in decide',
    text: 'The login service then says at each sign-in which groups somebody has. The list still shuts out whoever is switched off in it.',
  },
  off: {
    title: 'Turn the list off?',
    confirm: 'Turn the list off',
    text: 'The app forgets the list and its token. Somebody whom you remove at the login service can then go on until their session ends.',
    danger: true,
  },
};

export function PeopleList({ provider, onChanged }: { provider: Provider; onChanged: () => void }) {
  const [asking, setAsking] = useState<Asking | null>(null);
  const [token, setToken] = useState<Token | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  const list = provider.people_list;
  const params = { path: { provider_id: provider.id } };

  async function makeToken() {
    const made = await unwrap(
      engine.POST('/api/v1/security/identity/providers/{provider_id}/people-list/token', {
        params,
      }),
    );
    setToken(made);
    onChanged();
  }

  async function makeFirstToken() {
    setBusy(true);
    setProblem(null);
    try {
      await makeToken();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  async function confirm() {
    const path = '/api/v1/security/identity/providers/{provider_id}/people-list';
    if (asking === 'token') await makeToken();
    else if (asking === 'off') {
      await unwrap(engine.DELETE(path, { params }));
      setToken(null);
      onChanged();
    } else {
      await unwrap(engine.PUT(path, { params, body: { decides: asking === 'decide' } }));
      onChanged();
    }
    setAsking(null);
  }

  const shown = asking ? ASKS[asking] : null;
  return (
    <div className="nx-stack">
      <p>
        Many login services can send their people and groups by themselves, with SCIM 2.0. Then
        somebody whom you remove there is out here with their next click.
      </p>
      {token && (
        <>
          <Notice tone="warn" title="Copy the token now. It is not shown again." />
          <CodeView
            label="Enter these at your login service"
            text={`Address: ${token.address}\nToken: ${token.token}`}
          />
        </>
      )}
      {problem && <ErrorState problem={problem} compact />}
      {!list && (
        <div className="nx-row">
          <Button busy={busy} onClick={() => void makeFirstToken()}>
            Make a token
          </Button>
        </div>
      )}
      {list && (
        <>
          <KeyValueList
            items={[
              {
                label: 'Last message',
                value: list.heard_at ? formatDateTime(list.heard_at) : 'None yet',
              },
              { label: 'People in the list', value: list.people },
              { label: 'Groups in the list', value: list.groups },
              { label: 'Token made', value: formatDateTime(list.token_made_at) },
              {
                label: 'Who gets in',
                value: list.decides
                  ? 'Only people from the list, with the roles of its groups'
                  : 'Whoever the login service lets in, except those who are switched off in the list',
              },
            ]}
          />
          <div className="nx-row">
            <Button
              blockedReason={
                list.decides || list.people > 0
                  ? null
                  : 'The list is empty. Wait for the first message.'
              }
              onClick={() => setAsking(list.decides ? 'let-go' : 'decide')}
            >
              {list.decides ? 'Let each sign-in decide' : 'Let the list decide'}
            </Button>
            <Button onClick={() => setAsking('token')}>Make a new token</Button>
            <Button onClick={() => setAsking('off')}>Turn the list off</Button>
          </div>
        </>
      )}
      <ConfirmDialog
        open={shown !== null}
        title={shown?.title ?? ''}
        confirmLabel={shown?.confirm ?? ''}
        danger={shown?.danger ?? false}
        onClose={() => setAsking(null)}
        onConfirm={confirm}
      >
        {shown?.text}
      </ConfirmDialog>
    </div>
  );
}
