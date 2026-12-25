/** What the user reads when an update does not work. The version that runs is never affected. */
import type { Problem } from '../../preload/contract';

export class UpdateFailed extends Error {
  constructor(readonly problem: Problem) {
    super(problem.code);
  }
}

const problem = (code: string, detail: string, nextStep: string, status = 409): Problem => ({
  status,
  code: `update.${code}`,
  detail,
  next_step: nextStep,
});

export const notTrusted = (): Problem =>
  problem(
    'not_trusted',
    'This update was refused, because it does not carry the signature of the maker of this app. Nothing was changed.',
    'Ask whoever runs the update address, or get the files again from the maker.',
  );

export const changedFile = (name: string): Problem =>
  problem(
    'file_changed',
    `“${name}” was refused, because it is not the file that the maker signed. It was deleted, and nothing else was changed.`,
    'Try again. If it happens again, a program or a server on the way changes the file, so ask IT.',
  );

export const recordMissing = (): Problem =>
  problem(
    'record_missing',
    'The files “release.json” and “release.json.sig” are not beside this installer, so nobody can tell who made it.',
    'Put both files into the same folder as the installer. They come from the same place. Then choose the installer again.',
  );

export const wrongFile = (): Problem =>
  problem(
    'wrong_file',
    'This file is not the installer of the app for this computer.',
    'Choose the installer for this system, with “release.json” in the same folder.',
  );

export const notNewer = (version: string, current: string): Problem =>
  problem(
    'not_newer',
    `This file has version ${version}, and version ${current} is running.`,
    'Choose the installer of a newer version.',
  );

export const noInstaller = (version: string): Problem =>
  problem(
    'no_installer',
    `The update address has version ${version}, but no installer for this computer.`,
    'Ask whoever runs the update address to add it.',
  );

export const brokenOff = (): Problem =>
  problem(
    'broken_off',
    'The connection broke off before the update was complete.',
    'Try again. It goes on where it stopped.',
    503,
  );

/** The engine half that asks an address comes later than this one (#40). */
export const onlyFromFile = (): Problem =>
  problem(
    'only_from_file',
    'This version of the app cannot ask an update address yet.',
    'Use “Update from a file” instead.',
    501,
  );

export const engineAway = (): Problem =>
  problem(
    'engine_away',
    'The part of the app that connects to the network is not ready.',
    'Open a workspace, then try again.',
    503,
  );

export const wouldNotInstall = (version: string): Problem =>
  problem(
    'not_installed',
    `Version ${version} could not be installed. The version that you had is still here and works.`,
    'Try again. If it happens again, look into your security software, because it may have stopped the installer.',
  );

export const noWayBack = (): Problem =>
  problem(
    'no_way_back',
    'The installer of the previous version is no longer on this computer.',
    'Get it from where you got this app, and install it by hand. Your workspaces stay.',
    404,
  );
