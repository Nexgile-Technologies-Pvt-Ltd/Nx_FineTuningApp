/** What stays on the screen while the user moves between screens. */
import {
  Button,
  ConfirmDialog,
  cx,
  IconButton,
  SampleDataNotice,
  UnsavedProvider,
  useUnsavedRegistry,
} from '@nexgile/ui';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Outlet,
  ScrollRestoration,
  useBlocker,
  useLocation,
  useMatches,
  useNavigate,
} from 'react-router';
import type { EngineState } from '../../preload/contract';
import { EngineBanner } from './engine-state';
import type { Feature } from './feature';
import { type JobSource, JobTray } from './JobTray';
import { ProjectSwitcher } from './ProjectSwitcher';
import { SearchBox } from './SearchBox';
import { menuEntries, openEntry, SideMenu } from './SideMenu';

export interface LayoutProps {
  features: readonly Feature[];
  sampleDataFrom: readonly string[];
  jobs: JobSource | null;
  engineState: EngineState;
}

const MENU_ID = 'app-menu';

export function Layout({ features, sampleDataFrom, jobs, engineState }: LayoutProps) {
  const entries = useMemo(() => menuEntries(features), [features]);
  const { pathname } = useLocation();
  const current = openEntry(entries, pathname);
  const main = useRef<HTMLElement>(null);
  const side = useRef<HTMLElement>(null);
  const menuButton = useRef<HTMLButtonElement>(null);
  const [menuOpen, setMenuOpen] = useState(false);

  useScreenChange(main);
  useMenuCommands();

  useEffect(() => {
    if (menuOpen) side.current?.querySelector('a')?.focus();
  }, [menuOpen]);
  const closeMenu = useCallback(() => setMenuOpen(false), []);

  return (
    <div className="app">
      <Button className="app-skip" onClick={() => main.current?.focus()}>
        Skip to the content
      </Button>
      <header className="app-top">
        <IconButton
          ref={menuButton}
          icon="menu"
          label="Menu"
          className="app-menu-button"
          aria-expanded={menuOpen}
          aria-controls={MENU_ID}
          onClick={() => setMenuOpen(!menuOpen)}
        />
        <ProjectSwitcher goTo={current?.path ?? '/'} />
        <SearchBox features={features} entries={entries} />
        {jobs && <JobTray source={jobs} />}
        {features.map(({ module, topBar: Part }) => Part && <Part key={module} />)}
      </header>
      <SideMenu
        ref={side}
        id={MENU_ID}
        entries={entries}
        current={current}
        open={menuOpen}
        onClose={closeMenu}
        onEscape={() => {
          closeMenu();
          menuButton.current?.focus();
        }}
      />
      <main ref={main} tabIndex={-1} className={cx('app-main', menuOpen && 'app-main-behind')}>
        <EngineBanner state={engineState} />
        {sampleDataFrom.length > 0 && (
          <SampleDataNotice>
            These parts are not built yet and give made-up data: {sampleDataFrom.join(', ')}.
          </SampleDataNotice>
        )}
        <Guarded />
      </main>
      <ScrollRestoration />
    </div>
  );
}

/** The open screen. Leaving it with unsaved changes asks first. */
function Guarded() {
  const { registry, hasUnsaved } = useUnsavedRegistry();
  const blocker = useBlocker(({ currentLocation: now, nextLocation: next }) => {
    const project = (search: string) => new URLSearchParams(search).get('project');
    const leaves = now.pathname !== next.pathname || project(now.search) !== project(next.search);
    return leaves && hasUnsaved();
  });
  const leaving = useRef(false);
  return (
    <UnsavedProvider registry={registry}>
      <Outlet />
      <ConfirmDialog
        open={blocker.state === 'blocked'}
        title="Discard your changes?"
        confirmLabel="Discard changes"
        cancelLabel="Keep editing"
        danger
        onConfirm={() => {
          leaving.current = true;
          blocker.proceed?.();
        }}
        onClose={() => {
          if (!leaving.current) blocker.reset?.();
          leaving.current = false;
        }}
      >
        <p>What you typed on this screen is not saved yet.</p>
      </ConfirmDialog>
    </UnsavedProvider>
  );
}

/** Tells everyone that another screen is open: the window title, and the focus for the keyboard. */
function useScreenChange(main: React.RefObject<HTMLElement | null>): void {
  const { pathname } = useLocation();
  const matches = useMatches();
  const title = (matches.at(-1)?.handle as { title?: string } | undefined)?.title;
  const before = useRef(pathname);
  useEffect(() => {
    document.title = title ? `${title} - Nx FineTuningApp` : 'Nx FineTuningApp';
  }, [title]);
  useEffect(() => {
    // The first screen leaves the focus where the browser puts it.
    if (before.current === pathname) return undefined;
    before.current = pathname;
    const giveFocus = () => {
      const heading = main.current?.querySelector('h1');
      heading?.focus({ preventScroll: true });
      if (!heading || document.activeElement !== heading) {
        main.current?.focus({ preventScroll: true });
      }
      return document.activeElement;
    };
    let given = giveFocus();
    // Many screens put another heading in place of the first one when their data has come. The focus
    // would go with the old one, and the next Tab would start at the top of the window again.
    const watcher = new MutationObserver(() => {
      const now = document.activeElement;
      const lost = now === document.body && !given?.isConnected;
      const stillWaiting = now === main.current && main.current?.querySelector('h1');
      if (lost || stillWaiting) given = giveFocus();
      else if (now !== given) watcher.disconnect(); // The user has gone on.
    });
    if (main.current) watcher.observe(main.current, { childList: true, subtree: true });
    return () => watcher.disconnect();
  }, [pathname, main]);
}

/** "Settings" in the menu of the window, a click on a notification, and so on. */
function useMenuCommands(): void {
  const navigate = useNavigate();
  useEffect(() => window.nx?.app?.onCommand(({ route }) => void navigate(route)), [navigate]);
}
