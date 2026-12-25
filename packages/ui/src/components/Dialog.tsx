import {
  useCallback,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type MouseEvent,
  type ReactNode,
} from 'react';
import { flushSync } from 'react-dom';

import { cx } from '../lib/cx';
import { toProblem, type Problem } from '../lib/problem';
import { UnsavedProvider, useUnsavedRegistry } from '../lib/unsaved';
import { Button, IconButton } from './Button';
import { TextField } from './fields';
import { ErrorState } from './states';

export interface DialogProps {
  open: boolean;
  title: string;
  /** Called when the dialog may really close. Unsaved changes were asked about before. */
  onClose: () => void;
  children: ReactNode;
  /** Buttons at the bottom. A `Form` brings its own. */
  footer?: ReactNode;
  size?: 'small' | 'medium' | 'large';
}

function Modal(
  props: Omit<DialogProps, 'open'> & { placement: 'center' | 'side'; role?: 'alertdialog' },
) {
  const { title, onClose, children, footer, size = 'medium', placement, role } = props;
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const { registry, hasUnsaved } = useUnsavedRegistry();
  const [asking, setAsking] = useState(false);

  useLayoutEffect(() => {
    const dialog = ref.current;
    if (dialog && !dialog.open) {
      dialog.showModal();
      // The browser would choose the close button, because it comes first.
      const target =
        dialog.querySelector<HTMLElement>('[data-autofocus]') ??
        dialog.querySelector<HTMLElement>(
          '.nx-dialog-body :is(input, select, textarea):not([type="checkbox"], [hidden])',
        );
      target?.focus();
    }
    // Closing before React removes it gives the focus back to where it was.
    return () => dialog?.close();
  }, []);

  const requestClose = useCallback(() => {
    if (hasUnsaved()) setAsking(true);
    else onClose();
  }, [hasUnsaved, onClose]);

  function handleKeyDown(event: KeyboardEvent<HTMLDialogElement>) {
    if (event.key !== 'Escape' || event.defaultPrevented) return;
    // The browser closes a dialog on the second Escape without asking anyone,
    // so Escape is handled here and never by the browser.
    event.preventDefault();
    event.stopPropagation();
    requestClose();
  }

  function handleMouseDown(event: MouseEvent<HTMLDialogElement>) {
    if (event.target === ref.current) requestClose();
  }

  return (
    <dialog
      ref={ref}
      role={role}
      className={cx('nx-dialog', `nx-dialog-${placement}`, `nx-dialog-${size}`)}
      aria-labelledby={titleId}
      onKeyDown={handleKeyDown}
      onMouseDown={handleMouseDown}
      onCancel={(event) => {
        // File inputs inside the dialog send a `cancel` event as well.
        if (event.target !== ref.current) return;
        event.preventDefault();
        requestClose();
      }}
    >
      <div className="nx-dialog-frame">
        <header className="nx-dialog-head">
          <h2 id={titleId}>{title}</h2>
          <IconButton icon="close" label="Close" onClick={requestClose} />
        </header>
        <div className="nx-dialog-body">
          <UnsavedProvider registry={registry}>{children}</UnsavedProvider>
        </div>
        {footer && <footer className="nx-dialog-foot">{footer}</footer>}
      </div>
      {asking && (
        <Modal
          role="alertdialog"
          placement="center"
          size="small"
          title="Discard your changes?"
          onClose={() => setAsking(false)}
          footer={
            <>
              <Button variant="primary" data-autofocus onClick={() => setAsking(false)}>
                Keep editing
              </Button>
              <Button
                variant="danger"
                onClick={() => {
                  // First this question, then the dialog, so that the focus goes back
                  // step by step to the button that opened it all.
                  flushSync(() => setAsking(false));
                  onClose();
                }}
              >
                Discard changes
              </Button>
            </>
          }
        >
          <p>What you typed here is not saved yet.</p>
        </Modal>
      )}
    </dialog>
  );
}

/** A task that has to be finished or left before the user goes on. */
export function Dialog({ open, ...rest }: DialogProps) {
  return open ? <Modal {...rest} placement="center" /> : null;
}

/** The details of one thing, beside the list it came from. */
export function SidePanel({ open, ...rest }: DialogProps) {
  return open ? <Modal {...rest} placement="side" /> : null;
}

export interface ConfirmDialogProps {
  open: boolean;
  /** The question, with the name of the thing: "Delete the model line “Claims triage”?" */
  title: string;
  /** What happens, and what is lost or kept. */
  children: ReactNode;
  /** The action in words, never "OK" or "Yes". */
  confirmLabel: string;
  /** "Cancel" when left out. Say more when that word could be misread: "Keep editing". */
  cancelLabel?: string;
  danger?: boolean;
  /** The user has to type this name first. Use it only when something is lost for good. */
  typeToConfirm?: string;
  onConfirm: () => void | Promise<void>;
  onClose: () => void;
}

function ConfirmBody(props: ConfirmDialogProps) {
  const { title, children, confirmLabel, cancelLabel = 'Cancel', danger } = props;
  const { typeToConfirm, onConfirm, onClose } = props;
  const [typed, setTyped] = useState('');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const matches = typeToConfirm === undefined || typed.trim() === typeToConfirm.trim();

  async function confirm() {
    setBusy(true);
    setProblem(null);
    try {
      await onConfirm();
      onClose();
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(false);
    }
  }

  return (
    <Modal
      role="alertdialog"
      placement="center"
      size="small"
      title={title}
      onClose={busy ? () => undefined : onClose}
      footer={
        <>
          <Button data-autofocus={typeToConfirm === undefined || undefined} onClick={onClose}>
            {cancelLabel}
          </Button>
          <Button
            variant={danger ? 'danger' : 'primary'}
            busy={busy}
            blockedReason={matches ? null : 'Type the name first.'}
            onClick={() => void confirm()}
          >
            {confirmLabel}
          </Button>
        </>
      }
    >
      <div className="nx-stack">
        {children}
        {typeToConfirm !== undefined && (
          <TextField
            label={`Type “${typeToConfirm}” to confirm`}
            value={typed}
            onChange={setTyped}
            autoComplete="off"
          />
        )}
        {problem && <ErrorState problem={problem} compact />}
      </div>
    </Modal>
  );
}

export function ConfirmDialog(props: ConfirmDialogProps) {
  return props.open ? <ConfirmBody {...props} /> : null;
}
