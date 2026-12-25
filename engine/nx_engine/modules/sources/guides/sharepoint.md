# Connect SharePoint: a guide for your administrator

Somebody in your company wants to read documents from a SharePoint site with Nx FineTuningApp. The app runs on that person's computer. It has no server of ours in between, and it only reads.

You need about 15 minutes, and these roles:

- to register an app and give admin consent: Privileged Role Administrator or Global Administrator
- to give the app access to one site: an account that may use the permission `Sites.FullControl.All` in Graph Explorer

## 1. Register the app

1. Open the Microsoft Entra admin center, then **App registrations**, **New registration**.
2. Enter a name, for example "Nx FineTuningApp, claims". Choose **Accounts in this organizational directory only**.
3. Copy the **Application (client) ID** and the **Directory (tenant) ID** from the overview page. The user has to enter both.

Then decide who signs in:

| | The app itself | A user, with their own account |
| --- | --- | --- |
| Good for | Syncs on a schedule, without a person | One person who may already read the site |
| What it can read | The sites that you name in step 3 | The sites that you name in step 3, and only what this user may read there |
| What you set up | **Certificates & secrets**, **New client secret**. Give the user its value, not its ID, in a safe way. Note when it ends | **Authentication**, **Add a platform**, **Mobile and desktop applications**, with the address `http://localhost` |

Microsoft prefers the second way where it is possible, because the app can then never read more than the user.

## 2. Give one permission

Under **API permissions**, choose **Add a permission**, **Microsoft Graph**. Choose **Application permissions** when the app itself signs in, or **Delegated permissions** when a user does. Then choose **Grant admin consent**.

| Permission | Needed | Why |
| --- | --- | --- |
| `Sites.Selected` | Yes | The app may then read the sites that you name in step 3, and no other. By itself it gives access to nothing |
| `Sites.Read.All` | No. Choose it in place of `Sites.Selected` only when you want the user to search all sites by name | It reads **every** site of your company, or every site that the signed-in user may read. Then step 3 is not needed |

The app needs no permission to write. Remove `User.Read` if you like, because the app does not use it.

## 3. Name the site

`Sites.Selected` needs one more step for each site. Do it in Graph Explorer (https://developer.microsoft.com/graph/graph-explorer), signed in as an administrator, with consent to `Sites.FullControl.All` for yourself. The app never gets that permission.

1. Find the ID of the site. For https://contoso.sharepoint.com/sites/Claims:

   ```
   GET https://graph.microsoft.com/v1.0/sites/contoso.sharepoint.com:/sites/Claims
   ```

2. Give the app the role `read`. Put in the ID of the site and the client ID from step 1:

   ```
   POST https://graph.microsoft.com/v1.0/sites/{site ID}/permissions
   Content-Type: application/json

   {
     "roles": ["read"],
     "grantedToIdentities": [
       { "application": { "id": "{client ID}", "displayName": "Nx FineTuningApp, claims" } }
     ]
   }
   ```

To take the access away, delete this permission again, or delete the app registration:

```
GET    https://graph.microsoft.com/v1.0/sites/{site ID}/permissions
DELETE https://graph.microsoft.com/v1.0/sites/{site ID}/permissions/{permission ID}
```

## 4. Let the app know who may see each document

A model can tell what it learned to everybody who may use it. So the app keeps who may see each document, and asks SharePoint again at each sync. This step is optional. Without it, the user enters by hand who may see the documents.

Microsoft shows the whole list only to an owner. With the role `read` from step 3, the app sees only a part of it. It then says that it does not know the access, and treats the documents as restricted. You can choose:

| What you give | What the app then knows |
| --- | --- |
| The role `read` in step 3 | Not who may see the documents. The user enters it by hand |
| The role `owner` in place of `read` in step 3 | Who may see each document. This role also allows changes. The app never makes one: it can send only `GET` |

For groups, the app can also find out who is in them, and whether an account was deleted. These permissions are optional too. Give them like in step 2, with admin consent:

| Permission | What for |
| --- | --- |
| `GroupMember.Read.All` | The members of a group that has access, also of the groups inside it |
| `User.Read.All` (application) or `User.ReadBasic.All` (delegated) | Whether an account still exists |

A group of the site itself, such as "Claims Owners", has no list of members that Microsoft Graph shows. The user can say in the app which group of your company it stands for.

## 5. Open the way in your network

The app connects from the user's computer, with HTTPS on port 443, to these three names only. The user sees them and has to agree first.

| Name | Why |
| --- | --- |
| `login.microsoftonline.com` | Sign in |
| `graph.microsoft.com` | List the files |
| `contoso.sharepoint.com`, with your own name | Download the files |

If a Conditional Access policy covers this app, the user's computer has to meet it.

## 6. What to give the user

- the address of the site
- the tenant ID and the client ID
- the value of the client secret, if the app itself signs in

If the app says that it cannot find the site although steps 2 and 3 are done, the user can enter the **site ID** from step 3 as the address under **Choose the place**.

## What the app does

- It sends only `GET` requests to Microsoft Graph and SharePoint. A test in our code stops a version that could send anything else.
- It asks for each file once, and later only for what has changed. When Microsoft asks it to slow down, it waits.
- It reads the newest **published** version. It leaves out files that are checked out, never published, or encrypted by a sensitivity label, and says so.
- It names itself `ISV|Nexgile|NxFineTuningApp` in your logs.
- The client secret, or the sign-in of the user, is in the secret store of the user's computer. The documents are in the workspace on that computer.

## State of this guide

Written on 25 December 2026 from the documentation of Microsoft. **It has not been tried in a real company yet.** The pages behind it:

- https://learn.microsoft.com/graph/permissions-selected-overview
- https://learn.microsoft.com/graph/api/site-post-permissions
- https://learn.microsoft.com/graph/api/driveitem-delta
- https://learn.microsoft.com/graph/api/driveitem-get-content
- https://learn.microsoft.com/graph/api/driveitem-list-permissions
- https://learn.microsoft.com/graph/api/group-list-transitivemembers
- https://learn.microsoft.com/entra/identity-platform/scenario-desktop-app-configuration
