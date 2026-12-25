import { Notification } from 'electron';

import type { NotificationRequest } from '../preload/contract';

/** Kept until it is closed. Without a reference, the click never arrives. */
const shown = new Set<Notification>();

/** Shows a notification and resolves to false when the computer cannot show it. */
export function showNotification(
  request: NotificationRequest,
  onClick: () => void,
): Promise<boolean> {
  return new Promise((resolve) => {
    const notification = new Notification({
      title: request.title,
      body: request.body,
      silent: false,
    });
    shown.add(notification);
    const done = (result: boolean): void => {
      clearTimeout(timer);
      resolve(result);
    };
    // Some desktops never confirm. By then it has either appeared or it never will.
    const timer = setTimeout(() => done(true), 2000);
    notification.on('show', () => done(true));
    notification.on('failed', () => {
      shown.delete(notification);
      done(false);
    });
    notification.on('close', () => shown.delete(notification));
    notification.on('click', () => {
      shown.delete(notification);
      onClick();
    });
    notification.show();
  });
}
