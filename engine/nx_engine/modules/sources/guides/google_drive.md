# Connect Google Drive: a guide for your administrator

Somebody in your company wants to read documents from Google Drive with Nx FineTuningApp. The app runs on that person's computer. It has no server of ours in between, and it only reads: it lists files and downloads them.

You need a project in the Google Cloud of your company. Any project works, and the Drive API costs nothing extra. Allow about 15 minutes.

## 1. Who signs in

| | A service account | A person, with their own Google account |
| --- | --- | --- |
| Good for | A sync on a schedule, without a person | One person who may already open the files |
| What it can read | Only the folders and shared drives that you share with it | Everything that this person may open |
| What you set up | Steps 2, 3 and 5 | Steps 2 and 4 |

Take the service account when you can. It sees nothing until somebody shares a folder with it, so it is the smaller permission.

## 2. Switch on the Drive API

In the Google Cloud console, choose the project, then **APIs & Services**, **Library**, **Google Drive API**, **Enable**. It can take some minutes until this works.

## 3. Make a service account

1. **IAM & Admin**, **Service Accounts**, **Create service account**. Enter a name, for example `nx-reader`. Give it **no role** in the project. It needs none.
2. Open the account, then **Keys**, **Add key**, **Create new key**, **JSON**. A file is downloaded.
3. Give this file to the user in a safe way. Whoever has it can read what is shared with the account. Google cannot show it a second time.

If Google says that keys are not allowed: in organizations made since May 2024, the rule `iam.managed.disableServiceAccountKeyCreation` is on. Somebody with the role Organization Policy Administrator can allow it for this one project. Or take the way of step 4.

## 4. Or let a person sign in

1. **Google Auth Platform**, **Audience**: choose **Internal**. Then only people of your company can use it. With **External** and the status "Testing", each sign-in is over after seven days.
2. **Data Access**: add the scope `https://www.googleapis.com/auth/drive.readonly`. It is the only one that the app asks for.
3. **Clients**, **Create client**, type **Desktop app**.
4. Give the user the **client ID** and the **client secret**.

If your company controls which apps may use Drive, allow this client in the Google Admin console, under **Security**, **Access and data control**, **API controls**.

## 5. Share the folder

Share the folder with the email address of the service account, for example `nx-reader@your-project.iam.gserviceaccount.com`, with the role **Viewer**. That is the smallest role that works.

- For a whole shared drive, add the address as a member with the role **Viewer**. This needs somebody who manages the drive.
- The option that viewers may download has to stay on. If it is off, Google gives out no content, and the app lists each file with this reason.
- Some companies do not allow sharing with addresses outside the company. The address of a service account counts as one of those. Make the exception for the domain `your-project.iam.gserviceaccount.com`.

### Let the app know who may see each file

A model can tell what it learned to everybody who may use it. So the app keeps who may see each file, and asks Google again at each sync. Google shows this only to an account that may **share** the file. With the role Viewer, the app does not know it. It then treats the files as restricted, and the user enters by hand who may see them.

If you want the app to know it by itself, give the address the role **Editor** for a folder, or **Contributor** for a shared drive. These roles also allow changes. The app never makes one: its sign-in is limited to `drive.readonly`, so Google would refuse it.

## 6. What the user has to know

1. The key file, or the client ID and the client secret.
2. Which folder or shared drive to choose. The app shows a list of what is shared.

The app keeps the key and the sign-in in the secret store of the user's computer.

## 7. If your network has a firewall

| Address | What for |
| --- | --- |
| `www.googleapis.com` | List and download the files |
| `oauth2.googleapis.com` | Sign in |

The user sees both and has to allow them. A person who signs in also opens `accounts.google.com` in their own browser.

## Good to know

- Documents, slides and drawings of Google are read as PDF, and tables as Excel. Google makes such a copy only up to **10 MB**. A larger document is skipped, with the reason.
- Forms, sites and maps of Google cannot be read.
- A shortcut to a file is read once, if the app may open that file. A shortcut to a folder is not followed. Connect that folder as its own source.
- Files in the bin are left out.
- To take the access away, stop sharing the folder, or delete the key.

## State of this guide

Written on 25 December 2026 from the documentation of Google. **It has not been tried in a real company yet.** The pages behind it:

- https://developers.google.com/workspace/drive/api/guides/api-specific-auth
- https://developers.google.com/identity/protocols/oauth2/service-account
- https://developers.google.com/identity/protocols/oauth2/native-app
- https://support.google.com/cloud/answer/15549945
- https://developers.google.com/workspace/drive/api/reference/rest/v3/permissions
- https://developers.google.com/workspace/drive/api/guides/ref-roles
- https://docs.cloud.google.com/organization-policy/manage-baseline-constraints
