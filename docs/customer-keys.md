# Keep the key of a team server with your own key service

This page is for the person who runs a team server. With it, the data of the server can be read only as long as your key service says yes. You can take the key back at any time.

What the app does with the key, and why, is in [decisions/E20.9.md](decisions/E20.9.md).

## What you get

The server has one random key. It encrypts all stored files and all passwords. Your key service locks this key, and the server asks it every minute to open it again.

| What you do | What happens |
| --- | --- |
| You take the key back, for example by switching it off or by removing the rights of the app | Within about a minute after your key service refuses, no stored file and no password can be read. Jobs stop, and models are taken out of use. People see why. Admins still reach the page “Security”. |
| You give it again | Everything goes on by itself, after 10 seconds. Nothing is lost. |
| Your key service does not answer | The server goes on for 10 minutes with the key in its memory. Then it locks the data as well. |
| You make a new version of the key | An admin presses “Lock it with the newest version” on “Security”, “Keys and regions”. Nothing stops. |

**What it does not do**

- Text in the database, such as the names of projects or the pieces of a document, is not encrypted by the app. Switch on the encryption with your own key at the provider of your database as well.
- Backups of the app have a key of their own, `backup-key`. Taking the key of the server back does not lock them. Keep `backup-key` where you can take it away too.
- Whoever has copied the key out of the memory of the running server before can go on using that copy.

## Set it up

You need two files in the secret of the server, beside the others. Their folder is `/run/nx/secrets`, or the one in `NX_SECRETS_DIR`.

| File | What is in it |
| --- | --- |
| `key-service.json` | Which key service and which key. Nothing secret. |
| `key-service-login` | The password of the app at the key service. Leave it out when the cluster or the cloud says who the app is. |

Add the files, then start the server again. If they are not right, the server does not start, and its log says why.

No screen of the app can change these files. Otherwise somebody who can sign in could choose another key service, and you would lose control.

### HashiCorp Vault or OpenBao

The key is in the engine “Transit”.

```json
{
  "kind": "hashicorp",
  "address": "https://vault.example.com:8200",
  "internal": true,
  "key": "nx",
  "way": "credential",
  "client_id": "the role ID of an AppRole"
}
```

- `key-service-login` holds the secret ID of the AppRole.
- Inside a cluster, use `"way": "computer"` with `"role": "…"`, the role in the login “kubernetes”. Then there is no password.
- `mount` is `transit`, unless you say another one. `namespace` is there if you use one.

The app needs this policy, and nothing else:

```hcl
path "transit/encrypt/nx" { capabilities = ["update"] }
path "transit/decrypt/nx" { capabilities = ["update"] }
```

### Azure Key Vault

The key is an RSA key.

```json
{
  "kind": "azure",
  "address": "https://claims.vault.azure.net",
  "key": "nx",
  "way": "credential",
  "tenant": "the ID of your directory",
  "client_id": "the ID of the app registration"
}
```

- `key-service-login` holds the client secret.
- With a managed identity, use `"way": "computer"`. `client_id` is needed only if the computer has several.
- The app needs to wrap and unwrap with this key. The role “Key Vault Crypto Service Encryption User” can do that and no more.

### AWS Key Management Service

```json
{
  "kind": "aws",
  "region": "eu-central-1",
  "key": "arn:aws:kms:eu-central-1:111122223333:key/…",
  "way": "computer"
}
```

- `computer` works in EKS and on EC2. Otherwise use `"way": "credential"` with `"client_id": "the access key ID"`, and put the secret access key into `key-service-login`.
- The app needs `kms:Encrypt` and `kms:Decrypt` for this key.
- `address` is for an endpoint of your own inside your network.

### Google Cloud KMS

```json
{
  "kind": "google",
  "key": "projects/claims/locations/europe-west3/keyRings/nx/cryptoKeys/server",
  "way": "computer"
}
```

- With `"way": "credential"`, `key-service-login` holds the JSON file of a service account.
- The role “Cloud KMS CryptoKey Encrypter/Decrypter” on this key is enough.

## Move to a key service, or to another one

**From the file `encryption-key`:** leave it in the secret, add the two new files, and start the server again. The key service has the key from now on. Look at “Security”, “Keys and regions”: the state is “Works”. Then remove `encryption-key` from the secret, and keep a copy somewhere safe for as long as you keep backups of the database from before today.

**From one key service to another:** put the new one into `key-service.json`, and the one before into the list `earlier`:

```json
{
  "kind": "aws",
  "region": "eu-central-1",
  "key": "alias/nx-new",
  "way": "computer",
  "earlier": [{ "kind": "aws", "region": "eu-central-1", "key": "alias/nx", "way": "computer" }]
}
```

Start the server again, look at the page, then take the list out.

No data is encrypted again for any of this. Only the key of the server gets another lock.

## Take the key back, and try it before you need it

1. Switch the key off, or remove the rights of the app at your key service.
2. The page “Keys and regions” says “Locked” within about a minute. The admins get an alert, if you have set up a chat for alerts.
3. Give the key again. After 10 seconds everything goes on.

Your key service can need time of its own until a change counts. Google says up to a minute for a key version that is switched off, and in rare cases hours (<https://docs.cloud.google.com/kms/docs/consistency>). Azure says several minutes for a role that was removed (<https://learn.microsoft.com/en-us/azure/key-vault/general/rbac-guide>). Add that to the minute of the app.

**If you delete the key** at your key service, nobody can ever read the files and passwords of this server again, not even we. That is meant so.

## Backups and older keys

A backup of the database opens only with the key that locked it on its day. “Keys and regions” lists which key counted from when to when. So keep an older key, or an older version of it, for as long as you keep backups from its time.
