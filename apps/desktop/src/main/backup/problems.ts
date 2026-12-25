/** What the user reads when a backup or a restore does not work. */
import type { Problem } from '../../preload/contract';
import { UnfitName } from './contents';
import { DamagedBackup, NotABackup, WrongPassword } from './seal';

export class BackupFailed extends Error {
  constructor(readonly problem: Problem) {
    super(problem.code);
  }
}

const problem = (code: string, detail: string, nextStep: string, status = 409): Problem => ({
  status,
  code: `backup.${code}`,
  detail,
  next_step: nextStep,
});

const size = (bytes: number): string =>
  bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.ceil(bytes / 1e6))} MB`;

export const newerApp = (made: string, running: string): Problem =>
  problem(
    'newer_version',
    `This backup was made by version ${made} of the app, and version ${running} is running. Nothing was changed.`,
    `Install version ${made} or newer on this computer, then restore the backup.`,
  );

const notABackup = (): Problem =>
  problem(
    'not_a_backup',
    'This file is not a backup of this app.',
    'Choose a file that ends with “.nxbackup”.',
  );

const wrongPassword = (): Problem =>
  problem(
    'wrong_password',
    'This password does not open the backup. Nothing was changed.',
    'Check the keyboard language and Caps Lock, then try again. Without the password nobody can open it, not even we.',
  );

const damaged = (): Problem =>
  problem(
    'damaged',
    'The password is right, but a part of this file is missing or was changed. Nothing was restored.',
    'Copy the file again from where it comes from, or use another backup.',
  );

export const noSpace = (needed: number, free: number): Problem =>
  problem(
    'no_space',
    `This needs ${size(needed)}, and the disk has ${size(free)} free. Nothing was changed.`,
    'Free some space, or choose a folder on another disk.',
    507,
  );

/** FAT32, which many USB sticks have, stops at this size. */
export const FAT32_LIMIT = 2 ** 32 - 1;
export const tooLargeForDisk = (bytes: number): Problem =>
  problem(
    'too_large_for_disk',
    `This backup has about ${size(bytes)}, and the disk is formatted as FAT32, which takes no file over 4 GB. Nothing was saved.`,
    'Choose another disk, or format this one as exFAT, which deletes what is on it. Without the base models the backup may be small enough.',
    507,
  );

export const placeIsGone = (): Problem =>
  problem(
    'place_is_gone',
    'The file or folder is not there. Is the disk plugged in? Finished backups were not changed.',
    'Plug in the disk, or choose another place.',
    404,
  );

/** The organisation has set the place, so the user can only ask. */
const ASK = 'Ask the person who manages this app in your organisation.';

export const placeIsAway = (folder: string): Problem =>
  problem(
    'place_is_away',
    `The app cannot reach the place that your organisation has set for backups: ${folder}`,
    `Connect to the network of your organisation, then try again. If that does not help: ${ASK}`,
    404,
  );

export const noPlace = (): Problem =>
  problem(
    'no_place',
    'Your organisation has set no place for backups that works. No backup was made.',
    ASK,
  );

const diskFull = (): Problem =>
  problem(
    'disk_full',
    'The disk is full. The unfinished files were removed, and finished backups were not changed.',
    'Free some space, or choose another disk.',
    507,
  );

const refused = (): Problem =>
  problem(
    'refused',
    'The computer does not let the app use this file or folder.',
    'Choose another place, or change the rights of the folder.',
    403,
  );

const diskFailed = (code: string): Problem =>
  problem(
    'disk_failed',
    `The disk stopped working (${code}). The unfinished file does not count, and finished backups were not changed.`,
    'Check that the disk is plugged in, then try again.',
    507,
  );

export const folderNotEmpty = (): Problem =>
  problem(
    'folder_not_empty',
    'There is already something in this folder. A backup is never restored over other files.',
    'Choose another folder.',
  );

const unfitName = (file: string): Problem =>
  problem(
    'unfit_name',
    `The workspace has a file whose name does not work on every system: ${file}`,
    'Rename or move this file, then make the backup again.',
  );

export const noWorkspace = (): Problem =>
  problem('no_workspace', 'No workspace is open.', 'Open the workspace that you want to back up.');

export const nothingChosen = (): Problem =>
  problem(
    'nothing_chosen',
    'The app no longer knows which file or folder this is.',
    'Choose it again.',
    400,
  );

export const isBusy = (): Problem =>
  problem('busy', 'Another backup or restore is still going on.', 'Wait until it is done.');

export const noSafePlace = (): Problem =>
  problem(
    'no_safe_place',
    'This computer has no safe place for the password, so the app cannot make backups by itself.',
    'Set up the password store of the system, for example GNOME Keyring or KWallet, then start the app again. Until then, make backups yourself.',
  );

export function problemFrom(error: unknown): Problem {
  if (error instanceof BackupFailed) return error.problem;
  if (error instanceof NotABackup) return notABackup();
  if (error instanceof WrongPassword) return wrongPassword();
  if (error instanceof DamagedBackup) return damaged();
  if (error instanceof UnfitName) return unfitName(error.message);
  const { name, code } = error as NodeJS.ErrnoException;
  if (code === 'ENOSPC' || code === 'EDQUOT') return diskFull();
  if (code === 'ENOENT' || code === 'ENOTDIR') return placeIsGone();
  if (code === 'EACCES' || code === 'EPERM' || code === 'EROFS') return refused();
  return diskFailed(code ?? name);
}
