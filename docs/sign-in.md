# Set up the sign-in of the team server

Your own login service signs people in, with your own second factor. The team server never sees a password. The desktop app without a server needs none of this.

You need the address of the team server, the setup code and an admin of your login service. It takes about 15 minutes.

## 1. Open the first setup

1. Read the setup code. It is the value `NX_SETUP_CODE`, which the Helm chart makes and keeps as a Kubernetes secret.
2. Connect the app to the server and enter the code. It opens the settings of the sign-in and nothing else.
3. Enter the address that people type, such as `https://models.example.com`. It must start with `https://`.

The code stops working for good when the first admin has signed in.

## 2. Tell your login service about the server

| | OIDC | SAML |
| --- | --- | --- |
| Address for answers | `https://<server>/api/v1/security/sign-in/oidc/answer` | `https://<server>/api/v1/security/sign-in/saml/answer` |
| Name of this app | Your login service gives you a client ID | `https://<server>/api/v1/security/sign-in/saml/metadata` |
| What you enter in the app | Issuer, client ID, client secret | The metadata file of your login service |

Choose OIDC if you can. Its keys change by themselves, while a SAML certificate has to be replaced by hand.

| Service | What to do | Groups arrive as |
| --- | --- | --- |
| **Microsoft Entra ID** (OIDC) | Register an app of the kind “Web”. The issuer is `https://login.microsoftonline.com/<tenant ID>/v2.0`. Add a group claim, and choose [“Groups assigned to the application”](https://learn.microsoft.com/en-us/entra/identity/hybrid/connect/how-to-connect-fed-group-claims), because Entra leaves the groups out for people in more than 200 | IDs such as `1f0c…`, not names |
| **Microsoft Entra ID** (SAML) | Create an enterprise application with single sign-on. Add a group claim in the same way. The limit is 150 groups | IDs. Name the claim `groups` |
| **Okta** (OIDC) | Create a web app. Under Sign On, [add a groups claim](https://developer.okta.com/docs/guides/customize-tokens-groups-claim/main) named `groups` with a filter. The issuer is `https://<your Okta domain>`. In the app, set the scopes to `openid profile email groups` | Names |
| **Google Workspace** (SAML) | [Add a custom SAML app](https://knowledge.workspace.google.com/admin/apps/set-up-your-own-custom-saml-app) and turn it on for your people. Choose up to 75 groups under group membership, and name the attribute `groups` | Names |
| **Keycloak** (OIDC) | Create a client with client authentication and the PKCE method S256. In its dedicated scope, add the mapper “Group Membership” with the claim name `groups`, and turn off “Full group path”. The issuer is `https://<server>/realms/<realm>` | Names |
| **Keycloak** (SAML) | Create a SAML client and turn off “Client signature required”. Use the name ID format `persistent` | Names |
| **AD FS** (SAML) | Add a relying party trust with the metadata address of this server. [Send a persistent name ID](https://learn.microsoft.com/en-au/entra/external-id/direct-federation-adfs), and the groups as a claim named `groups` | As you choose |

For SAML, also send the attributes `name` and `email`. Without them, people see the name ID.

## 3. Turn on the second factor

Do this in your login service, for example with a conditional access policy for this app. The server writes into the activity log how each person proved who they are, if your login service says it (`amr` or `acr` in OIDC, `AuthnContextClassRef` in SAML).

## 4. Give roles to groups

1. Give one group the role Admin for the whole server. Do this first.
2. Give other groups the role Builder, Approver or Viewer, for one project or for all.
3. Sign in as a member of the admin group. The first setup closes.

Somebody in several groups has the roles of all of them. Somebody in none is refused, and the activity log says why.

## 5. Let your login service send its people and groups (optional)

Many login services can send their people and groups by themselves, with the standard SCIM 2.0. Then somebody whom you remove there is out here with their next click, and not only when their session ends.

1. In the app, open Security › Sign-in, and make a token for this login service. The app shows the address `https://<server>/api/v1/security/scim/v2` and the token, once.
2. Enter both at your login service, assign the people and groups, and start it.
3. Wait until the app shows people and groups. An admin has to be among them.
4. Turn on “The list decides who gets in”. From then on only people from the list can sign in, and their roles come from the groups in the list. Before that, the list only shuts people out, and the groups of each sign-in count.

The app has to find the same person in the list and at the sign-in. It compares the ID of the sign-in with `externalId`, and then with `userName`. It never uses the mail address, because some login services let people change their own.

| Service | What to set |
| --- | --- |
| **Microsoft Entra ID** (OIDC) | In the app, set the claim for the ID to `oid`. In the [attribute mapping](https://learn.microsoft.com/en-us/entra/identity/app-provisioning/customize-application-attributes) of the provisioning, set `externalId` to `objectId`. Microsoft's own example uses `mailNickname`, which does not fit |
| **Microsoft Entra ID** (SAML) | Nothing, if the name ID is the user principal name. `userName` is the same |
| **Okta** (OIDC) | Nothing. `externalId` is the ID that Okta also uses at the sign-in |
| **Okta** (SAML) | Nothing, if the name ID is the Okta user name |
| Others | `externalId` or `userName` has to be the ID that the service sends at the sign-in |

If they do not fit, the app refuses step 4 and says so. So nobody locks everybody out by mistake.

**How soon it counts.** The app ends all sessions of a person in the moment in which the message arrives. When the message arrives is up to your login service. Okta sends it at once. Entra ID sends its changes [about every 40 minutes](https://learn.microsoft.com/en-us/entra/identity/app-provisioning/use-scim-to-provision-users-and-groups). If it is urgent, choose “Provision on demand” in Entra ID, or take the role away from their group in the app.

**Somebody comes back.** When your login service switches somebody off and later on again, they do not get in by themselves. An admin of this server has to say yes once, on the same page.

The app keeps only the name, the user name, the mail addresses and the ID of each person, and whether they are switched on. It ignores everything else that arrives, also a password.

## How long people stay signed in

| Rule | At the start (proposed) | Possible |
| --- | --- | --- |
| Longest session | 8 hours | 15 minutes to 24 hours |
| Without use | 1 hour | 5 minutes or more |

Without step 5, somebody whom you remove at your login service can go on until their session ends. To stop them at once, choose “Sign out everywhere” for them, or remove the role of their group.

## When something does not work

| What people see | What to do |
| --- | --- |
| “You have no role on this server” | Their groups did not arrive, or none of them has a role. The activity log shows how many groups arrived |
| “You are in more groups than the login service can send” | Send only the groups that are assigned to the app |
| “Its clock and the clock of this server may differ” | Compare both clocks. Two minutes of difference are fine |
| “The certificate of the login service has ended” | Add the new certificate. The app warns 30 days before. Two certificates can be valid at the same time |
| “The login service calls itself …” | Enter the issuer exactly as the message shows it |
| “Your company's login service does not have you in its list for this app” | Assign the person to this app at your login service, and wait until it has sent them. Then compare the IDs, as in step 5 |
| “Your access was switched off once” | An admin of this server lets the person in again, under Security › Sign-in |
| “The login service encrypts its answer a second time” | Turn off encrypted assertions for this app. The connection is encrypted already |

## What was tested

Keycloak 26.8.2 with OIDC and SAML, on 25 December 2026. The steps for the other services come from their own documentation, and nobody has tried them with this app yet. For step 5, the messages of Entra ID and Okta were made after their guides, and not recorded from a real tenant.
