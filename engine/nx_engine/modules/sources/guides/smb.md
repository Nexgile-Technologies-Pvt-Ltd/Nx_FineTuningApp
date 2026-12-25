# Connect a file share: a guide for your administrator

Somebody in your company wants to read documents from a file share, such as `\\files\claims`, with Nx FineTuningApp. The app runs on that person's computer. It has no server of ours in between, and it only reads: it lists folders and opens files.

**First ask whether you need this.** When the share is already connected on the computer as a drive or a folder, the user can add it as "Folder on this computer". Then nothing here is needed. This guide is for a share that is not connected there, or for a user of its own for the app.

## 1. A user that may only read

Make a user for the app, for example `COMPANY\nx-reader`. It needs no other rights in your network.

| Where | The smallest permission |
| --- | --- |
| Windows, the share | **Read** |
| Windows, the folder (tab **Security**) | **Read**, for this folder, subfolders and files. On a folder, this holds "List folder" and "Read attributes" |
| Samba on Linux | `read only = yes` is fine. The user needs `r` and `x` on the folders, and `r` on the files |

If the user may see the names and not open the files, the app says so when it checks the connection. If the user may not open one folder, the app lists that folder with the reason and reads the others.

Many companies lock a user after a few wrong passwords. The app tries a password only once for each sync.

## 2. What the server has to offer

- **SMB 2 or newer.** The app does not use SMB 1.
- **Signing in with a name and a password** (NTLM, or Kerberos when the app runs on Windows). On macOS and Linux only NTLM works. If your server only takes Kerberos, connect the share on the computer, and add it as "Folder on this computer".
- **No guests.** The app refuses a server that does not know the user and lets it in as a guest.

The app signs everything that it sends. It also encrypts it when the server offers SMB 3 with encryption. We recommend that.

## 3. A share on the internet, such as Azure Files

The user chooses "On the internet" in the app. Then the app only connects with encryption. The user name for Azure Files is `localhost\` and the name of the storage account, and the password is the access key of the account. This key opens everything in the account, writing too. So a drive that is connected on the computer with the user's own account is the safer way.

## 4. What the user has to know

1. The address of the share, for example `\\files.company.example\claims`. The app cannot list the shares of a server.
2. The user, as `COMPANY\nx-reader` or `nx-reader@company.example`, and the password in a safe way.

The app keeps the password in the secret store of the user's computer.

## 5. If your network has a firewall

The app connects to the file server on port **445** (TCP), and to nothing else. For another port, the user writes the address as `smb://files.company.example:4450/claims`. The user sees the address and has to allow it.

## Good to know

- When the connection breaks, the app connects again and goes on at the same place in the file.
- Links, folders where another disk is connected, and folders of DFS that lead to another server are not followed. The report names them. Connect the place that they lead to as its own source.
- Recycle bins and snapshots of common file servers are left out.
- Files that were moved to an archive (offline files) are listed with the reason and not opened. Opening them would bring them all back.
- Other people can go on changing, moving and deleting files while the app reads them.

## State of this guide

Written on 25 December 2026. The app read a share of a real **Samba** server (4.19, on Linux) with a user that may only read. **It has not been tried with a Windows file server, a Windows domain, a network storage device or Azure Files yet.** The pages behind it:

- https://learn.microsoft.com/en-us/windows-server/storage/file-server/smb-security
- https://learn.microsoft.com/en-us/windows-server/storage/file-server/smb-signing-overview
- https://learn.microsoft.com/en-us/azure/storage/files/storage-how-to-use-files-windows
