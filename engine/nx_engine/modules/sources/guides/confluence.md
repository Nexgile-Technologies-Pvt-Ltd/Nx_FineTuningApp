# Connect Confluence: a guide for your administrator

Somebody in your company wants to read pages from Confluence with Nx FineTuningApp. The app runs on that person's computer. It has no server of ours in between, and it only reads: it lists the pages of a space, and opens them and their attachments.

The app can read what the user of the token may read. So the best way is a user that may only view the spaces that you want to connect.

## Confluence in the cloud

The address of your site ends with `.atlassian.net`.

### 1. A user that may only view

Make a service account in Atlassian Administration: **Directory**, **Service accounts**. Or take a normal user. Give it access to Confluence, and in each space only the permission **View**. Pages with their own restrictions stay closed, unless the user is named there.

### 2. A token that can only read

- For a service account: open it, then **Create credentials**, **API token**.
- For a normal user: sign in as this user, open https://id.atlassian.com/manage-profile/security/api-tokens, then **Create API token with scopes**, and choose **Confluence**.

Choose these scopes and no others:

| Scope | What for |
| --- | --- |
| `read:space:confluence` | Find the space |
| `read:page:confluence` | List and read the pages |
| `read:folder:confluence` | Know in which folder a page is |
| `read:attachment:confluence` | List the attachments |
| `readonly:content.attachment:confluence` | Download the attachments |

These four are optional. With them, the app also shows the names of the people and groups who may see a page. Without them it only knows their IDs, and the user has to say who they are:

| Scope | What for |
| --- | --- |
| `read:space.permission:confluence` | Who may see the space, when it works with roles |
| `read:group:confluence` | The names and the members of groups |
| `read:user:confluence` | The email addresses of the members, if they show them |
| `read:content-details:confluence` | The names of people |

A token is good for 1 to 365 days. Note when it ends. The sync then stops with a message, and the user enters a new token.

A token **without** scopes works too, if the user says so in the app. It can do everything that its user may do, so we do not recommend it.

### 3. What the user has to know

1. The address, for example `https://your-company.atlassian.net`.
2. The email address of the service account or the user. The token belongs to it.
3. The token, in a safe way.

### 4. If your network has a firewall

| Address | What for |
| --- | --- |
| `your-company.atlassian.net` | Find the site |
| `api.atlassian.com` | Pages and attachments, for a token with scopes |
| `api.media.atlassian.com` | The content of attachments |

## Confluence on your own server

It needs Confluence Data Center or Server **7.18 or newer**.

1. Make a user, for example `nx-reader`. Give it the global permission **Can use**, and in each space only **View**.
2. Sign in as this user: profile picture, **Settings**, **Personal Access Tokens**, **Create token**. Choose an end that fits your rules.
3. Give the user the address, for example `https://wiki.company.example/confluence`, and the token in a safe way.

A personal access token can do everything that its user may do. It cannot be limited to reading. So the user behind it has to be one that may only view.

The app keeps who may see each page. Your server tells the restrictions of a page to everybody who may see it. It tells who may see the **space** only to an administrator of this space. If the user behind the token is none, the app says that it does not know the access, treats the pages as restricted, and asks the user of the app to enter it by hand. Then nobody has to make this user an administrator.

The app connects only to this one address. An address without encryption (`http://`) works only inside your own network.

## Good to know

- Each page is a document, and so is each attachment.
- The app reads the text that a visitor sees, with included pages and most macros. It names the parts that it could not read, for example a drawing.
- Not read: blog posts, comments, whiteboards, databases, archived pages, and the spaces of single persons. The user can still choose the space of a person by itself.
- When Confluence asks the app to slow down, it waits.
- To take the access away, delete the token.

The app keeps the token in the secret store of the user's computer, and never writes it into a log.

## State of this guide

Written on 25 December 2026 from the documentation of Atlassian. **It has not been tried with a real Confluence yet.** The pages behind it:

- https://support.atlassian.com/atlassian-account/docs/manage-api-tokens-for-your-atlassian-account/
- https://support.atlassian.com/user-management/docs/manage-api-tokens-for-service-accounts/
- https://support.atlassian.com/confluence/kb/scoped-api-tokens-in-confluence-cloud/
- https://confluence.atlassian.com/enterprise/using-personal-access-tokens-1026032365.html
- https://developer.atlassian.com/cloud/confluence/rest/v2/
- https://developer.atlassian.com/server/confluence/rest/
