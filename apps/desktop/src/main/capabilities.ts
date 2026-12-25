/** What this desktop can show besides the window. */
import { Notification } from 'electron';

import type { AppInfo } from '../preload/contract';
import { busSocket, findServices, NOTIFICATION_SERVICE, TRAY_SERVICE } from './linux-bus';

export type Capabilities = AppInfo['capabilities'];

export async function detectCapabilities(): Promise<Capabilities> {
  if (process.platform !== 'linux')
    return { notifications: Notification.isSupported(), tray: true };
  const uid = process.getuid?.() ?? 0;
  const services = await findServices(
    [NOTIFICATION_SERVICE, TRAY_SERVICE],
    busSocket(process.env, uid),
    uid,
  );
  return {
    notifications: Notification.isSupported() && services.has(NOTIFICATION_SERVICE),
    tray: services.has(TRAY_SERVICE),
  };
}
