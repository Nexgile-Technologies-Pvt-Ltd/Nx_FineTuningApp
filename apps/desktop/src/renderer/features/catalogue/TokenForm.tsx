/** The token for Hugging Face or a private server. It goes to the secret store and never comes back. */
import { unwrap } from '@nexgile/api-client';
import { announce, CheckboxField, Dialog, Form, TextField, useForm } from '@nexgile/ui';
import { engine } from '../../app/engine';
import { type ModelAddress, Source } from './words';

export function TokenDialog(props: {
  address: ModelAddress;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { address, onClose, onSaved } = props;
  const isHub = !address.can_be_removed;
  const form = useForm({
    initial: { token: '', forget: false },
    validate: ({ token }) => ({
      token: token.trim() ? null : 'Paste the token.',
    }),
    onSubmit: async ({ token, forget }) => {
      await unwrap(
        engine.PUT('/api/v1/catalogue/addresses/{address_id}/token', {
          params: { path: { address_id: address.id } },
          body: { token: token.trim(), session_only: forget },
        }),
      );
      announce(`The token for ${address.name} was saved.`);
      onSaved();
    },
  });
  return (
    <Dialog open title={`Token for ${address.name}`} onClose={onClose}>
      {isHub ? (
        <p>
          Some publishers ask you to accept their terms first. Open the page of the model, sign in
          and accept them. Then create a token of the type “Read” under{' '}
          <Source url="https://huggingface.co/settings/tokens">your tokens</Source> and paste it
          here.
        </p>
      ) : (
        <p>Create a token at your server that may read models, and paste it here.</p>
      )}
      <Form form={form} submitLabel="Save token" onCancel={onClose}>
        <TextField
          label="Token"
          type="password"
          autoComplete="off"
          dir="ltr"
          hint="It is kept in the secret store of this computer. The app never shows it again."
          {...form.field('token')}
        />
        <CheckboxField label="Forget it when the app closes" {...form.check('forget')} />
      </Form>
    </Dialog>
  );
}
