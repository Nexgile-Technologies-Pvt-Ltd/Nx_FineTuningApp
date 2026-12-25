# The team server

The engine of Nx FineTuningApp on a Kubernetes cluster of your own. One installation is for one customer. It keeps its tables in your PostgreSQL and its files in your S3-compatible storage. The reasons for each choice are in [docs/decisions/E02.1.md](../docs/decisions/E02.1.md).

## What you need

- Kubernetes 1.33 or newer, and Helm 3.
- PostgreSQL 14 or newer, with an empty database and a user who may make tables in it. Connect to it directly, or through a pooler in session mode. A pooler in transaction mode does not work, because the engine holds a lock for as long as it runs.
- A bucket in a storage that speaks the S3 protocol (Amazon, Google, or a server of your own), or a container in Azure Blob Storage. And keys that may read, write, list and delete in it.
- The image of the server in a registry that the cluster can read. There is no public one yet, so build it: `docker build -f server/Dockerfile -t registry.example.com/nx-server:0.1.0 .`

## Install

1. An administrator of the cluster makes a namespace, and gives the person who installs the rights in [installer-role.yaml](installer-role.yaml). These are all the rights that the chart needs. The server itself needs none.
2. Make a secret with the passwords. `token` is what a caller of the API has to send.

   ```
   openssl rand -hex 32 > token
   openssl rand -base64 32 > encryption-key
   kubectl -n nx create secret generic nx-secrets --from-file=token --from-file=encryption-key \
     --from-file=database-password --from-file=storage-access-key --from-file=storage-secret-key
   ```

   Keep a copy of `encryption-key` outside the cluster. It locks the passwords and files that the server keeps, and nobody can open them without it.

3. Write your settings into `my-values.yaml`. Every setting is explained in [chart/values.yaml](chart/values.yaml). These have to be there:

   ```yaml
   image:
     registry: registry.example.com
     repository: nx-server
   secretName: nx-secrets
   database:
     host: postgres.example.com
   storage:
     bucket: nx-files
   ```

4. See whether the cluster accepts all of it. This changes nothing:

   ```
   helm template nx server/chart -n nx -f my-values.yaml | kubectl -n nx apply --dry-run=server -f -
   ```

5. Install:

   ```
   helm upgrade nx server/chart -n nx -f my-values.yaml --install --wait --timeout 15m
   helm test nx -n nx
   ```

Before anything else, a job looks at the database and the storage, and then makes the tables. When it fails, nothing is installed, and its log names each part that is missing:

```
kubectl -n nx logs job/nx-nx-server-migrate --all-containers
```

## Upgrade

Use the same command with the new chart. The job upgrades all tables in one transaction before the new version starts. When it fails, Helm marks the release as failed, nothing in the database has changed, and the old version goes on.

## Backups

A backup holds the database and all files as they were at one moment. The server makes one every 30 minutes, keeps the first one of each day for 35 days, and restores the newest one every month as a test. Choose another bucket for them, best in another data centre.

```
openssl rand -base64 32 > backup-key      # keep a copy outside the cluster: without it, nobody can restore anything
```

Add the file to the secret of the installation, together with `backup-access-key` and `backup-secret-key`, and set:

```yaml
backup:
  enabled: true
  bucket: nx-backups
  endpoint: https://storage.example.com    # leave it out for Amazon S3
```

`GET /api/v1/core/server/backups` says how they are, and `problems` is empty when all is well. The user of the database has to be allowed to make a schema for the monthly test: `GRANT CREATE ON DATABASE nx TO nx`.

### Restore

1. Make a new, empty database and bucket. Make the secret again. `backup-key` and `encryption-key` have to be the ones of the old installation.
2. Install as above, with these settings as well:

   ```yaml
   restore:
     backup: latest            # or the ID of one
     prefix: nx/nx             # <namespace>/<name> of the old installation
     failedAt: 2026-12-25T10:00Z
   ```

   and with `--timeout 4h`. While it runs, `kubectl -n nx logs -f job/nx-nx-server-migrate` shows how far it is.
3. Read the report at the end of that log. It says what came back, that all digests match, how long it took, and how much was lost.
4. **Make sure that the old server is off.** Then let the new one start its jobs, schedules and backups:

   ```
   kubectl -n nx exec deployment/nx-nx-server -- python -I -m nx_engine --mode server --start-work
   ```

To see which backups there are: `... python -I -m nx_engine --mode server --list-backups --backup-prefix nx/nx`.

## Without internet

Everything comes as one bundle: the images, the chart, base models, a teacher, a judge, add-on packs and their licences. You need a computer with Python 3.9 or newer that reaches your private registry.

1. **Check the tool.** `sha256sum nx-bundle.pyz` has to show the value that you got from us in another way than the bundle.
2. **If the bundle came in parts,** put them together. The tool names each part that has to be copied again:

   ```
   python3 nx-bundle.pyz join /media/disk1 /media/disk2 --to bundle
   ```
3. **Load it into your registry.** Nothing is sent before every file was checked:

   ```
   python3 nx-bundle.pyz load bundle --registry registry.example.com/ai --user nx --ca company.pem
   ```
4. **Install** as above, with the chart of the bundle and one more file with values, which the tool has written:

   ```
   helm install nx bundle/chart/nx-server-*.tgz -n nx -f offline-values.yaml -f my-values.yaml
   ```

   `data.size` needs room for the models. The first start copies them to the volume.
5. **Add the models.** `GET /api/v1/core/server/bundle` lists them with their folders. Load each one with `POST /api/v1/catalogue/models/{id}/files/load` and its `folder`, and each pack with `POST /api/v1/compute/packs/{kind}/install-from-file` and its `path`. After that, `offline.image: ""` at the next upgrade gives the room back.

**To update,** do the same with the next bundle, and `helm upgrade` in step 4. What your registry has already is not sent again.

**To cut a bundle** for smaller disks: `python3 nx-bundle.pyz split bundle --size 4GB --to parts`.

**If something is missing,** the message names the address or the file that was wanted. The server never loads it from outside by itself. Tell us, and the next bundle has it.

### The licence file

Put it into the secret of the installation under the name `licence`, then restart the server. `GET /api/v1/core/server/licence` shows its last day. A warning comes 30 days earlier. After the last day no new training starts, and everything else goes on.

## Remove

`helm uninstall nx -n nx` leaves the database, the bucket and the volume with unfinished files. To remove the volume too, set `data.deleteOnUninstall=true` before, or delete the claim afterwards. The chart never deletes the database or the bucket.

## When it is not ready

`/health/ready` says which part cannot be used, and so does the log: `kubectl -n nx logs deployment/nx-nx-server`. The server looks again every five seconds and goes on by itself.

## Without a GPU

Everything works except training and serving a model inside the cluster. Set `gpu.enabled=true` to run the server on a node with a GPU.

## Tests

`uv run pytest server/tests/test_chart.py` needs only `helm`. The tests in a cluster are explained in [docs/decisions/E02.1.md](../docs/decisions/E02.1.md#a-cluster-for-the-tests).
