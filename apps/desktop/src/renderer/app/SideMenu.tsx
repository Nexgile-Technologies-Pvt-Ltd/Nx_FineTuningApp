/** The menu follows the modules that are switched on. */
import { cx, Icon } from '@nexgile/ui';
import type { KeyboardEvent, Ref } from 'react';
import { Link } from 'react-router';
import { type Feature, MENU_GROUPS, type MenuEntry } from './feature';

/** All entries, in the order of the groups. */
export function menuEntries(features: readonly Feature[]): MenuEntry[] {
  const place = new Map<string, number>(MENU_GROUPS.map((group, index) => [group.id, index]));
  return [...features.flatMap((feature) => feature.menu ?? []), SETTINGS].sort(
    (a, b) =>
      (place.get(a.group) ?? 0) - (place.get(b.group) ?? 0) ||
      (a.order ?? 50) - (b.order ?? 50) ||
      a.label.localeCompare(b.label),
  );
}

const SETTINGS: MenuEntry = {
  label: 'Settings',
  icon: 'settings',
  path: '/settings',
  group: 'system',
  order: 100,
};

/** The entry that the open screen belongs to: the longest path that it starts with. */
export function openEntry(entries: readonly MenuEntry[], pathname: string): MenuEntry | null {
  let best: MenuEntry | null = null;
  for (const entry of entries) {
    const inside = pathname === entry.path || pathname.startsWith(`${entry.path}/`);
    if (inside && entry.path.length > (best?.path.length ?? -1)) best = entry;
  }
  return best;
}

export function SideMenu(props: {
  id: string;
  entries: readonly MenuEntry[];
  current: MenuEntry | null;
  /** Only matters in a narrow window, where the menu lies above the screen. */
  open: boolean;
  onClose: () => void;
  onEscape: () => void;
  ref: Ref<HTMLElement>;
}) {
  const { entries, current } = props;
  function handleKeyDown(event: KeyboardEvent) {
    if (props.open && event.key === 'Escape') props.onEscape();
  }
  return (
    <nav
      ref={props.ref}
      id={props.id}
      aria-label="Main"
      className={cx('app-side', props.open && 'app-side-open')}
      onKeyDown={handleKeyDown}
    >
      {MENU_GROUPS.map((group) => {
        const inGroup = entries.filter((entry) => entry.group === group.id);
        if (inGroup.length === 0) return null;
        return (
          <div key={group.id} className="app-side-group">
            <h2 id={`${props.id}-${group.id}`}>{group.label}</h2>
            <ul aria-labelledby={`${props.id}-${group.id}`}>
              {inGroup.map((entry) => (
                <li key={entry.path}>
                  <Link
                    to={entry.path}
                    aria-current={entry === current ? 'page' : undefined}
                    onClick={props.onClose}
                  >
                    <Icon name={entry.icon} />
                    <span>{entry.label}</span>
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        );
      })}
    </nav>
  );
}
