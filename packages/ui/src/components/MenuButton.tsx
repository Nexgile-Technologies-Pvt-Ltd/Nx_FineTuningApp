import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';

import { Icon, type IconName } from './Icon';

export interface MenuItem {
  label: string;
  icon?: IconName;
  onSelect: () => void;
  /** Why it cannot be chosen now. The item stays in the menu and says so. */
  blockedReason?: string | null | undefined;
}

export interface MenuButtonProps {
  label: string;
  icon?: IconName;
  items: readonly MenuItem[];
  size?: 'medium' | 'small';
}

/** A button that opens a short list of actions. Arrow keys move, Escape closes. */
export function MenuButton({ label, icon, items, size = 'medium' }: MenuButtonProps) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);

  const entries = () => [
    ...(box.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []),
  ];

  useEffect(() => {
    if (!open) return undefined;
    entries()[0]?.focus();
    const outside = (event: PointerEvent) => {
      if (!box.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('pointerdown', outside);
    return () => document.removeEventListener('pointerdown', outside);
  }, [open]);

  function close() {
    setOpen(false);
    button.current?.focus();
  }

  function handleKeyDown(event: KeyboardEvent) {
    if (!open) {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        setOpen(true);
      }
      return;
    }
    const all = entries();
    const now = all.indexOf(document.activeElement as HTMLElement);
    const target = {
      ArrowDown: all[(now + 1) % all.length],
      ArrowUp: all[(now - 1 + all.length) % all.length],
      Home: all[0],
      End: all.at(-1),
    }[event.key];
    if (target) {
      event.preventDefault();
      target.focus();
    } else if (event.key === 'Escape') {
      // Only this menu, and not the dialog around it.
      event.preventDefault();
      event.stopPropagation();
      close();
    } else if (event.key === 'Tab') setOpen(false);
  }

  return (
    // The keys are for the button and the menu inside.
    <div className="nx-menu" ref={box} onKeyDown={handleKeyDown}>
      <button
        ref={button}
        type="button"
        className={`nx-button nx-button-secondary ${size === 'small' ? 'nx-button-s' : ''}`}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onClick={() => setOpen(!open)}
      >
        {icon && <Icon name={icon} />}
        <span>{label}</span>
        <Icon name="chevronDown" />
      </button>
      {open && (
        <div id={id} role="menu" aria-label={label} className="nx-menu-list">
          {items.map((item, index) => (
            <button
              key={item.label}
              type="button"
              role="menuitem"
              tabIndex={-1}
              aria-disabled={item.blockedReason ? true : undefined}
              aria-describedby={item.blockedReason ? `${id}-${index}` : undefined}
              onClick={() => {
                if (item.blockedReason) return;
                close();
                item.onSelect();
              }}
            >
              {item.icon && <Icon name={item.icon} />}
              <span>
                <span>{item.label}</span>
                {item.blockedReason && (
                  <span className="nx-hint" id={`${id}-${index}`}>
                    {item.blockedReason}
                  </span>
                )}
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
