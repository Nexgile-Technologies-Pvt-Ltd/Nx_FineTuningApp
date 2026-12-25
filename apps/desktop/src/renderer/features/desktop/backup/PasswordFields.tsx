/** The password of a new backup, typed twice, with what happens when it is lost. */
import { type FormState, Notice, TextField } from '@nexgile/ui';
import { MIN_BACKUP_PASSWORD } from '../../../../preload/contract';

export interface NewPassword {
  password: string;
  again: string;
}

export const checkPassword = ({ password, again }: NewPassword) => ({
  password:
    [...password].length >= MIN_BACKUP_PASSWORD
      ? null
      : `Enter at least ${MIN_BACKUP_PASSWORD} characters, for example a few words.`,
  again: again === password ? null : 'This is not the same password.',
});

type Field = ReturnType<FormState<NewPassword>['field']>;

export function PasswordFields(props: { password: Field; again: Field }) {
  return (
    <>
      <Notice tone="warn" title="Keep this password">
        Nothing else opens the backup. If the password is lost, nobody can open it any more, not
        even we, and nobody can set a new one. Write it down, and keep it apart from the backup.
      </Notice>
      <TextField
        label="Password for the backup"
        type="password"
        autoComplete="new-password"
        {...props.password}
      />
      <TextField
        label="The same password again"
        type="password"
        autoComplete="new-password"
        {...props.again}
      />
    </>
  );
}
