/**
 * Says something to people who use a screen reader, without moving the focus.
 * Everything outside an open dialog is hidden from them, so the message goes
 * into the topmost dialog when there is one.
 */
export function announce(message: string, urgency: 'polite' | 'assertive' = 'polite'): void {
  const dialogs = document.querySelectorAll('dialog[open]');
  const host = dialogs[dialogs.length - 1] ?? document.body;
  const selector = `:scope > [data-nx-announce="${urgency}"]`;
  let region = host.querySelector<HTMLElement>(selector);
  if (!region) {
    region = document.createElement('div');
    region.className = 'nx-sr';
    region.dataset['nxAnnounce'] = urgency;
    region.setAttribute('aria-live', urgency);
    region.setAttribute('role', urgency === 'assertive' ? 'alert' : 'status');
    host.append(region);
  }
  // The same text twice in a row would not be read again.
  region.textContent = region.textContent === message ? `${message}\u00a0` : message;
}
