import { useId, type ComponentProps, type MouseEvent, type ReactNode } from 'react';

import { cx } from '../lib/cx';
import { Icon, type IconName } from './Icon';

export interface ButtonProps extends Omit<ComponentProps<'button'>, 'type' | 'disabled'> {
  children: ReactNode;
  /** One primary button on a screen, for the most likely next step. */
  variant?: 'primary' | 'secondary' | 'quiet' | 'danger';
  size?: 'medium' | 'small';
  icon?: IconName;
  type?: 'button' | 'submit';
  /** The action is under way. The button keeps its place and cannot be pressed again. */
  busy?: boolean;
  /**
   * Why the button cannot be used now, in one sentence with the next step. The
   * button stays reachable with the keyboard and shows the reason beside it.
   * There is no plain `disabled`, because it never says why.
   */
  blockedReason?: string | null | undefined;
  /** In a dialog: this button gets the focus when the dialog opens. */
  'data-autofocus'?: boolean | undefined;
}

export function Button({
  children,
  variant = 'secondary',
  size = 'medium',
  icon,
  type = 'button',
  busy = false,
  blockedReason,
  className,
  onClick,
  ...rest
}: ButtonProps) {
  const reasonId = useId();
  const blocked = Boolean(blockedReason);
  const inactive = busy || blocked;

  function handleClick(event: MouseEvent<HTMLButtonElement>) {
    if (inactive) {
      event.preventDefault();
      return;
    }
    onClick?.(event);
  }

  const button = (
    <button
      {...rest}
      type={type}
      className={cx(
        'nx-button',
        `nx-button-${variant}`,
        size === 'small' && 'nx-button-s',
        className,
      )}
      aria-disabled={inactive || undefined}
      aria-busy={busy || undefined}
      aria-describedby={cx(rest['aria-describedby'], blocked && reasonId) || undefined}
      onClick={handleClick}
    >
      {busy ? <span className="nx-spinner" aria-hidden="true" /> : icon && <Icon name={icon} />}
      <span>{children}</span>
    </button>
  );
  // With null the frame stays, so that the button keeps the focus when the reason goes away.
  if (blockedReason === undefined) return button;
  return (
    <span className="nx-blocked">
      {button}
      {blocked && (
        <span id={reasonId} className="nx-blocked-why">
          {blockedReason}
        </span>
      )}
    </span>
  );
}

export interface IconButtonProps extends Omit<ComponentProps<'button'>, 'type' | 'children'> {
  icon: IconName;
  /** Read aloud, and shown when the pointer rests on the button. */
  label: string;
}

/** Only for well-known actions, such as close. Prefer a button with words. */
export function IconButton({ icon, label, className, ...rest }: IconButtonProps) {
  return (
    <button
      title={label}
      {...rest}
      type="button"
      className={cx('nx-icon-button', className)}
      aria-label={label}
    >
      <Icon name={icon} />
    </button>
  );
}
