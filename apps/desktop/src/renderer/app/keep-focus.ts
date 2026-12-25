/**
 * Keeps the focus near its place when the element that has it goes away. A screen puts another
 * heading in place of the first one when its data has come, and a button makes room for a form. The
 * browser then forgets the focus, and a screen reader starts at the top of the window again.
 */

/** So long a screen has time to move the focus itself. */
const TIME_FOR_THE_SCREEN = 100;
/** Where the focus may go: to a part of the screen that a screen reader can name. */
const PARTS = 'section, form, fieldset, dialog, [role="tabpanel"], [role="region"], [role="group"]';

export function focusHeading(main: HTMLElement): void {
  const heading = main.querySelector('h1');
  heading?.focus({ preventScroll: true });
  if (!heading || document.activeElement !== heading) main.focus({ preventScroll: true });
}

/** Watches one part of the page until the returned function is called. */
export function keepFocus(main: HTMLElement): () => void {
  /** The element that had the focus last, and everything around it, from the inside out. */
  let path: HTMLElement[] = [];
  let timer: ReturnType<typeof setTimeout> | undefined;

  const remember = (event: FocusEvent) => {
    path = [];
    if (!(event.target instanceof HTMLElement) || !main.contains(event.target)) return;
    for (let at: HTMLElement | null = event.target; at && at !== main; at = at.parentElement) {
      path.push(at);
    }
  };
  /** Someone who clicks beside a field gives the focus up. Then it must not come back. */
  const forget = () =>
    queueMicrotask(() => {
      const given = document.activeElement === document.body && document.hasFocus();
      if (given && path[0]?.isConnected) path = [];
    });
  const look = () => {
    timer = undefined;
    const now = document.activeElement;
    // The heading came later than the screen.
    if (now === main && main.querySelector('h1')) focusHeading(main);
    if (now !== document.body || !path[0] || path[0].isConnected) return;
    const wasHeading = path[0].localName === 'h1';
    const part = !wasHeading && path.find((it) => it.isConnected && it.matches(PARTS));
    if (!part) {
      focusHeading(main);
      return;
    }
    if (!part.hasAttribute('tabindex')) part.tabIndex = -1;
    part.focus({ preventScroll: true });
  };
  const watcher = new MutationObserver(() => {
    const now = document.activeElement;
    const lost = now === document.body && path[0] && !path[0].isConnected;
    if (lost || now === main) timer ??= setTimeout(look, TIME_FOR_THE_SCREEN);
  });

  document.addEventListener('focusin', remember);
  document.addEventListener('focusout', forget);
  watcher.observe(main, { childList: true, subtree: true });
  return () => {
    clearTimeout(timer);
    document.removeEventListener('focusin', remember);
    document.removeEventListener('focusout', forget);
    watcher.disconnect();
  };
}
