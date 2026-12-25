// @vitest-environment node
import path from 'node:path';

import { expect, it, vi } from 'vitest';

vi.mock('electron', () => ({ app: {} }));

import { autostartEntry, autostartFile } from './login';

it('uses the folder that the desktop looks in', () => {
  expect(autostartFile({}, '/home/ada')).toBe(
    path.join('/home/ada', '.config', 'autostart', 'nx-finetuningapp.desktop'),
  );
  expect(autostartFile({ XDG_CONFIG_HOME: '/cfg' }, '/home/ada')).toBe(
    path.join('/cfg', 'autostart', 'nx-finetuningapp.desktop'),
  );
});

it('starts a program whose path has spaces and signs', () => {
  expect(autostartEntry('/opt/Nx FineTuningApp/nx')).toContain(
    'Exec="/opt/Nx FineTuningApp/nx" --background\n',
  );
  expect(autostartEntry('/a$b/100%/"c"')).toContain(
    'Exec="/a\\\\$b/100%%/\\\\"c\\\\"" --background',
  );
});
