# Connect Azure Blob Storage: a guide for your administrator

Somebody in your company wants to read documents from a container with Nx FineTuningApp. The app runs on that person's computer. It has no server of ours in between, and it only reads: it lists the names in the container and opens files. It never writes, deletes, copies or restores anything.

## 1. Choose how the app signs in

| | What it can do | What you set up |
| --- | --- | --- |
| **Microsoft account of the user** | What this person may read. You can take it back at any time | An app registration (step 2) and a role for the person (step 3) |
| **App registration with a client secret** | What the role of the app allows. Good for a sync on a schedule, without a person | An app registration (step 2) and a role for the app (step 3) |
| **Shared access signature** | What the signature names, until it ends. Quick to make, and hard to take back | A signature for the container (step 4) |
| **Access key** | **Everything** in the whole storage account, writing and deleting too. The app only reads, but whoever has the key can do more. Take it only for a test | Copy the key from **Security + networking**, **Access keys** |

## 2. Register an app

Only for the first two ways.

1. Open the Microsoft Entra admin center, then **App registrations**, **New registration**. Choose **Accounts in this organizational directory only**.
2. Copy the **Application (client) ID** and the **Directory (tenant) ID** from the overview page. The user has to enter both.
3. If the user signs in: under **Authentication**, add the platform **Mobile and desktop applications** with the address `http://localhost`. Under **API permissions**, add **Azure Storage**, **user_impersonation**, and choose **Grant admin consent**.
4. If the app signs in by itself: under **Certificates & secrets**, choose **New client secret**. Give the user its value, not its ID, in a safe way.

## 3. Give the role

Open the container, then **Access Control (IAM)**, **Add role assignment**. Choose the role **Storage Blob Data Reader**, and as the member the person or the app registration. The roles Owner and Contributor do not allow reading files by themselves.

The role on one container is enough. The user then enters the name of the container. To choose it from a list, the role has to be on the whole storage account.

It can take some minutes until a new role works.

## 4. Or make a shared access signature

Open the container, then **Shared access tokens**. Choose the permissions **Read** and **List** and nothing else, an end that fits your rules, and **HTTPS only**. Copy the **Blob SAS token**.

Both permissions are needed. With **List** alone, the app shows the names and can open no file. With **Read** alone, it cannot see which files there are.

## 5. What the user has to know

1. The name of the storage account, for example `contosoclaims`, or its address, for example `https://contosoclaims.blob.core.windows.net`.
2. The name of the container.
3. What belongs to the way that you chose: tenant ID and client ID, client secret, signature or key.

The app keeps secrets in the secret store of the user's computer, and never writes them into a log.

## 6. If your network has a firewall

| Address | What for |
| --- | --- |
| `{account}.blob.core.windows.net` | The files |
| `login.microsoftonline.com` | Only for the first two ways |

The user sees each address and has to allow it. If the storage account itself only lets some networks in, add yours under **Networking**.

## Good to know

- Files in the access tier **Archive** are listed and skipped, with the reason. The app never brings them back, because that costs money. If you change the tier of a file, the next sync reads it.
- The app reads only the newest version of each file, and no snapshots and no deleted files.
- In an account for Data Lake Storage (hierarchical namespace), folders are entries of their own. The app does not count them as files.

## State of this guide

Written in December 2026 from the documentation of Microsoft. The signature and the access key were tried with the storage emulator of Microsoft. **Nothing has been tried in a real account yet.** The pages behind it:

- https://learn.microsoft.com/en-us/rest/api/storageservices/authorize-with-azure-active-directory
- https://learn.microsoft.com/en-us/rest/api/storageservices/list-blobs
