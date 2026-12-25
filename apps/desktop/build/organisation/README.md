# Nx FineTuningApp for an organisation

For the people who install the app on many computers and decide about some of its settings. The app stores its work in a folder of each user. Neither an install, an upgrade nor a removal touches it.

## Install, upgrade, remove

| | Windows 11, x64 | macOS 14 or newer, Apple Silicon | Ubuntu, Debian | RHEL and relatives |
| --- | --- | --- | --- | --- |
| File | `…-win-x64-all-users.exe` | `…-mac-arm64.pkg` | `…-linux-amd64.deb` | `…-linux-x86_64.rpm` |
| Install and upgrade | `<file> /S` | `installer -pkg <file> -target /` | `apt-get install -y ./<file>` | `dnf install -y ./<file>` |
| Remove | `<file> /S --remove` | see below | `apt-get remove -y nx-finetuningapp` | `dnf remove -y nx-finetuningapp` |
| Runs as | an administrator or the system | root | root | root |
| Goes into | `C:\Program Files\Nx FineTuningApp` | `/Applications` | `/opt/Nx FineTuningApp` | `/opt/Nx FineTuningApp` |

None of these asks a question or opens a window. An upgrade is the same command with a newer file.

Remove it from a Mac:

```
rm -rf '/Applications/Nx FineTuningApp.app'
pkgutil --forget com.nexgile.nxfinetuning
```

The work of each user stays in `%LOCALAPPDATA%\Nx FineTuningApp`, `~/Library/Application Support/Nx FineTuningApp` or `~/.local/share/Nx FineTuningApp`. Delete that folder only when nobody needs the workspaces any more.

### Exit codes on Windows

| Code | Meaning | What to do |
| --- | --- | --- |
| 0 | Done. Also when `--remove` finds nothing to remove | |
| 1618 | Somebody uses the app, so nothing was changed | Try again later. Intune and Configuration Manager do that by themselves with this code |
| 5 | `--close-app` could not close the app | Restart the computer, then try again |
| 112 | The disk is too small. Nothing was changed | Free some space |
| 2 | The version that was there could not be removed | Restart the computer, then try again |

`--close-app` closes the app for everybody on this computer without a question. Work that a user has not saved is lost, and a job goes on from its last checkpoint. Use it only when you have told your users.

On macOS the package stops with an error while somebody uses the app. On Linux the package manager replaces the app while it runs, and the app asks its user to start it again.

### Management tools

- **Microsoft Intune:** add the file as a [Win32 app](https://learn.microsoft.com/mem/intune/apps/apps-win32-add) with the two commands above and the install behaviour "System". Check for the file `C:\Program Files\Nx FineTuningApp\Nx FineTuningApp.exe` and its version.
- **Configuration Manager:** the same commands and the same check, as a script installer.
- **Jamf Pro and other tools for the Mac:** deliver the package, and the profile below as a configuration profile for computers.
- **Linux:** put the package into your own repository, or use the tool that you have. `/etc/nx-finetuningapp/policy.json` is a file like any other in `/etc`.

### When a user has installed the app already

- The copy of the user gives way: when they start it, the copy for all users opens instead. On Windows and macOS that one then removes the copy of the user. An AppImage is a file of the user, so it stays and only opens the other one.
- The workspaces, the settings and the logins stay, because both use the same folder.
- A copy of the user that is newer than yours stays until yours is as new. An older version may be unable to open the workspaces.

### Updates

The app never replaces a copy for all users by itself, because its folder belongs to an administrator. It only tells the user when there is a new version. Set `UpdateMode` to `off` when your tool brings new versions, and nobody sees such a message.

## Settings

You can set any of these, and leave the rest to your users. What you set is locked in the app and shown there as "Set by your organisation". The value that a user had chosen before is kept, and comes back when you no longer set it.

| Name | Kind | What it does | When you do not set it | When your value is not valid |
| --- | --- | --- | --- | --- |
| `UpdateMode` | text | `automatic`: install a new version when the app is closed. `ask`: tell the user, and wait. `off`: never look, and take none from a file | The user decides. It starts with `ask` | `off` |
| `UpdateAddress` | text | The HTTPS address of the folder with `release.json` and the installers. The app takes only what carries our signature | The user decides. It starts with the address that is built into the app | None |
| `UpdateDelayDays` | number | Leave a new version alone until it is this many days old, 0 to 365 | The user decides. It starts with 0 | 30 |
| `AllowedHosts` | list of texts | The app connects to no other computer: `nx.example.com`, `nx.example.com:8443` or `*.example.com`. The three addresses in this table need no entry | The app asks the user before each new host | Only the entries that are valid. None when it is not a list |
| `ModelStore` | text | The HTTPS address of the only server from which base models come | The user decides. It starts with Hugging Face | None. Models can still come from files |
| `TeamServer` | text | The HTTPS address of the only team server. It is in the list from the start, and each user still signs in | Each user adds the servers they want | None |
| `BackupFolder` | text | Where every backup goes. `{user}` is the name of the user, `{computer}` the one of the computer | The user decides for each backup | None, so there are no backups |

- A value that is not valid never keeps the app from starting. It takes the careful choice of the last column, writes a line into its log, and shows the name on the settings screen. A name that it does not know is only written into the log. The log is `logs/desktop.log` in the folder of the user, and it never contains your values.
- When the whole policy cannot be read, every setting gets the value of the last column.
- An empty text means none. For no host at all on Windows, where a list cannot be empty, enter the word `none`.
- An IPv6 address in `AllowedHosts` does not work. Use a name.
- The folders in `BackupFolder` up to the first `{user}` or `{computer}` have to exist, and each user must be allowed to write there. The app makes the rest. Without `{user}`, the backups of all users are in one folder. Each backup is encrypted with a password that its user chooses.
- The app reads the policy when it starts. When you change it later, the app tells its user within about ten minutes that something new counts from the next start.

### Windows

The app reads `HKEY_LOCAL_MACHINE\Software\Policies\Nexgile\Nx FineTuningApp`. Text and numbers are values of this key (`REG_SZ`, `REG_DWORD`). `AllowedHosts` is a key below it with one value for each host.

Use the template in [`windows`](windows): copy `NxFineTuningApp.admx` and the folder `en-US` to `C:\Windows\PolicyDefinitions`, or to the [central store](https://learn.microsoft.com/troubleshoot/windows-client/group-policy/create-and-manage-central-store) of your domain. Intune can [import the two files](https://learn.microsoft.com/en-us/intune/device-configuration/settings-catalog/import-custom-admx-templates).

### macOS

Use a [configuration profile](https://developer.apple.com/documentation/devicemanagement/managedpreferences) for the computer, not for a user, with the domain `com.nexgile.nxfinetuning`. macOS writes it to `/Library/Managed Preferences/com.nexgile.nxfinetuning.plist`, which the app reads. [`macos/nx-finetuningapp.mobileconfig`](macos/nx-finetuningapp.mobileconfig) is an example.

### Linux

Write `/etc/nx-finetuningapp/policy.json` as root, readable for everybody. [`linux/policy.json`](linux/policy.json) is an example.

## What this does not do

These settings guide the app. They do not stop a user who runs another program or changes this one in their own folder. What must not leave your network belongs into your firewall too.

A team server has settings of its own. Nothing of this applies to it.
