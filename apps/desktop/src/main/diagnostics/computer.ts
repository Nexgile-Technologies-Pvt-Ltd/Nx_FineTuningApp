/** Facts about the system that need no engine. No name of a user, a computer or a folder. */
import { statfs } from 'node:fs/promises';
import os from 'node:os';

import { app, screen } from 'electron';

export async function computerFacts(dataFolder: string): Promise<object> {
  const processors = os.cpus();
  return {
    platform: process.platform,
    architecture: process.arch,
    system: os.version(),
    release: process.getSystemVersion(),
    desktop: process.platform === 'linux' ? (process.env['XDG_CURRENT_DESKTOP'] ?? null) : null,
    language: app.getLocale(),
    processor: processors[0]?.model.trim() ?? null,
    processor_threads: processors.length,
    memory_bytes: os.totalmem(),
    memory_free_bytes: os.freemem(),
    computer_running_seconds: Math.round(os.uptime()),
    disk: await diskFacts(dataFolder),
    screens: screen.getAllDisplays().map(({ size, scaleFactor }) => ({ ...size, scaleFactor })),
    graphics: await graphicsFacts(),
  };
}

async function diskFacts(folder: string): Promise<object | null> {
  try {
    const { blocks, bavail, bsize } = await statfs(folder);
    return { size_bytes: blocks * bsize, free_bytes: bavail * bsize };
  } catch {
    return null;
  }
}

/** Only the numbers of the maker and the model. The hardware check of the engine knows more. */
async function graphicsFacts(): Promise<object[] | null> {
  try {
    const info = (await app.getGPUInfo('basic')) as { gpuDevice?: Record<string, unknown>[] };
    return (info.gpuDevice ?? []).map((device) => ({
      vendor: Number(device['vendorId']),
      device: Number(device['deviceId']),
      active: device['active'] === true,
    }));
  } catch {
    return null;
  }
}
