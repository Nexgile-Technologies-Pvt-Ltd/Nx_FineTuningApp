# Connect Google Cloud Storage: a guide for your administrator

Somebody in your company wants to read documents from a bucket with Nx FineTuningApp. The app runs on that person's computer. It has no server of ours in between, and it only reads: it lists the names in the bucket and opens files.

## 1. The smallest permission

The role **Storage Object Viewer** (`roles/storage.objectViewer`) on the bucket is enough. Give it on the one bucket, and not on the project:

```
gcloud storage buckets add-iam-policy-binding gs://claims-documents \
  --member="serviceAccount:nx-reader@your-project.iam.gserviceaccount.com" \
  --role="roles/storage.objectViewer"
```

The app uses two rights of this role: `storage.objects.list` and `storage.objects.get`. A role of your own with only these two works as well.

Only if you need it: with the right `storage.buckets.list` on the project, the user can choose the bucket from a list. Without it, the user enters its name.

## 2. How the app signs in

| | A service account | A person, with their own Google account |
| --- | --- | --- |
| Good for | A sync on a schedule, without a person | One person who may already open the bucket |
| What you set up | **IAM & Admin**, **Service Accounts**, **Create service account**. Then **Keys**, **Add key**, **Create new key**, **JSON** | **Google Auth Platform**, **Audience**: **Internal**. **Data Access**: the scope `https://www.googleapis.com/auth/devstorage.read_only`. Then **Clients**, **Create client**, type **Desktop app** |
| What the user gets from you | The JSON file, in a safe way | The client ID and the client secret |

With **External** in place of **Internal**, and the status "Testing", each sign-in is over after seven days.

If Google says that keys are not allowed: in organizations made since May 2024, the rule `iam.managed.disableServiceAccountKeyCreation` is on. Somebody with the role Organization Policy Administrator can allow it for this one project.

The app keeps the key and the sign-in in the secret store of the user's computer.

## 3. What the user has to know

1. The name of the bucket.
2. The key file, or the client ID and the client secret.
3. Only for choosing from a list, when a person signs in: the ID of the project.

## 4. If your network has a firewall

| Address | What for |
| --- | --- |
| `storage.googleapis.com` | List and download the files |
| `oauth2.googleapis.com` | Sign in |

The user sees both and has to allow them. A person who signs in also opens `accounts.google.com` in their own browser.

## Good to know

- Google charges for reading from the classes **Nearline**, **Coldline** and **Archive**, most of all for Archive. The app reads each file once, and again only when it changes. Leave out what you do not need with the start of the names, for example `contracts/2026/`.
- The app reads only the newest version of each file.
- Buckets where the requester pays do not work. The app names no project to pay for it.
- To take the access away, remove the role from the bucket, or delete the key.

## State of this guide

Written on 25 December 2026 from the documentation of Google. **It has not been tried in a real company yet.** The pages behind it:

- https://docs.cloud.google.com/storage/docs/access-control/iam-roles
- https://docs.cloud.google.com/storage/docs/storage-classes
- https://docs.cloud.google.com/storage/docs/requester-pays
- https://docs.cloud.google.com/storage/docs/json_api/v1/objects/list
- https://support.google.com/cloud/answer/15549945
- https://docs.cloud.google.com/organization-policy/manage-baseline-constraints
