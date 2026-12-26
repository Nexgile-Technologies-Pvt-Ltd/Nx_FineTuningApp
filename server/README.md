# The team server

The engine of Nx FineTuningApp on a Kubernetes cluster of your own. One installation is for one customer. It keeps its tables in your PostgreSQL and its files in your S3-compatible storage. The reasons for each choice are in [docs/decisions/E02.1.md](../docs/decisions/E02.1.md).

## What you need

- Kubernetes 1.33 or newer, and Helm 3 or 4.
- PostgreSQL 16 or newer, with an empty database and a user who may make tables in it. Leave `max_connections` at 100, its default, or raise [`max_locks_per_transaction`](https://www.postgresql.org/docs/current/runtime-config-locks.html), because a restore makes all tables at once. The check before the installation says when it is too low. Connect to it directly, or through a pooler in session mode. A pooler in transaction mode does not work, because the engine holds a lock for as long as it runs.
- A bucket in a storage that speaks the S3 protocol (Amazon, Google, or a server of your own), or a container in Azure Blob Storage. And keys that may read, write, list and delete in it.
- Room for all of it: [docs/sizing.md](../docs/sizing.md) says how much memory and disk, from measurements with 50,000 documents and 10 million requests.
- The image of the server in a registry that the cluster can read. There is no public one yet, so build it: `docker build -f server/Dockerfile -t registry.example.com/nx-server:0.1.0 .`

## Install

1. An administrator of the cluster makes a namespace, and gives the person who installs the rights in [installer-role.yaml](installer-role.yaml). These are all the rights that the chart needs. The server itself needs none, except for [training in the cluster](#training-in-the-cluster).
2. Make a secret with the passwords. `token` is what a caller of the API has to send.

   ```
   openssl rand -hex 32 > token
   openssl rand -base64 32 > encryption-key
   openssl rand -hex 32 > gateway-key
   kubectl -n nx create secret generic nx-secrets --from-file=token --from-file=encryption-key --from-file=gateway-key \
     --from-file=database-password --from-file=storage-access-key --from-file=storage-secret-key
   ```

   Keep a copy of `encryption-key` outside the cluster. It locks the passwords and files that the server keeps, and nobody can open them without it. Your own key service can keep this key instead, see [docs/customer-keys.md](../docs/customer-keys.md).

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

## Encryption

| Way | How it is encrypted |
| --- | --- |
| People and agents to the ingress | `ingress.tlsSecretName` names the certificate |
| The ingress to the server and its gateway, Prometheus to the metrics, and Kubernetes to its questions whether a pod is ready | `tls.secretName` names a certificate for the pods themselves, see below |
| The server to the database and the storage | On by default, and their certificates are checked. `ca.configMap` adds the authority of your company |
| Between the server, its gateway and training runs | Always, with keys that they make themselves |

Without `tls.secretName` the way from the ingress to the pods is open inside the cluster. Set it unless something else in your cluster encrypts it, such as a service mesh:

1. Put a certificate into a secret of the type [`kubernetes.io/tls`](https://kubernetes.io/docs/concepts/configuration/secret/#tls-secrets), or let your certificate manager do it. The server takes a renewed one within two minutes, without a restart. When a new one cannot be used, the old one stays, and the log says so.
2. Tell your ingress that the pods speak HTTPS. For NGINX this is the annotation `nginx.ingress.kubernetes.io/backend-protocol: "HTTPS"` in `ingress.annotations`. For [Traefik](https://doc.traefik.io/traefik/v3.8/reference/routing-configuration/kubernetes/ingress/) it is `traefik.ingress.kubernetes.io/service.serversscheme: https` in `service.annotations`. Others have a setting of their own.

With `signIn.enabled`, the database user has to be a normal user, without `SUPERUSER` and `BYPASSRLS`. Otherwise PostgreSQL would not keep the projects apart, and the server refuses to start.

## Upgrade

Use the same command with the new chart. The job upgrades all tables in one transaction before the new version starts. When it fails, Helm marks the release as failed, nothing in the database has changed, and the old version goes on.

- **Agents get answers all the time.** The gateway has a pod of its own. The new one takes over when it is ready, and the old one ends its open answers, for up to `gateway.drainSeconds` (300 seconds).
- **The API and the screens** are away for about a minute. Jobs go on afterwards.
- **A model that runs inside the server** stops with it. Run a model that has to answer during an upgrade outside of the server.

**To go back:** `helm rollback nx -n nx --wait`. The version before works on the database of the new one, so you need no backup. When a version cannot do that, it says which change stands in its way and does not start. Then use the backup from before the upgrade.

How long a release is supported is in [docs/support-policy.md](../docs/support-policy.md).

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

## Monitoring

The server tells nobody anything until you say where. None of this holds a word of a prompt, an answer or a document.

| Setting | What you get |
| --- | --- |
| `telemetry.traces.endpoint=http://collector.monitoring.svc:4318` | Traces for your OpenTelemetry collector, over OTLP/HTTP. One trace shows a request of an agent from its caller to the model. When the collector wants a key, put it into the secret as `traces-headers`, with one `name: value` on each line |
| `telemetry.metrics.enabled=true` | `/metrics` for Prometheus, at port 17864 of the service `nx-nx-server-metrics`. The ingress does not lead there. With `tls.secretName` it speaks HTTPS, which the annotation `prometheus.io/scheme` says |
| always | Logs at the output of the pods, one JSON object on each line. `logs.content=true` adds the text of unexpected errors, which can hold a part of a document |

- **Find a request:** each answer of the gateway carries `x-nx-request-id`, and each answer of the API `x-trace-id`. A caller that sends `traceparent` gets its own trace continued.
- **Availability:** `GET /api/v1/core/server/availability?month=2026-12` shows the figure of a month with its formula, for all models together and for each one. `nx_availability_ratio` is the same figure for this month.
- **Worth an alarm:** `nx_ready` is 0, `nx_gateways` is 0, `nx_backup_problems` is above 0, `nx_licence_days_left` is low, or `nx_spans_dropped` grows.
- When the collector is down, 2,048 spans wait and the rest is dropped. No request is slowed.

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

`helm uninstall nx -n nx` leaves the database, the bucket and the volume with unfinished files. To remove the volume too, set `data.deleteOnUninstall=true` before, or delete the claim afterwards. The chart never deletes the database or the bucket. Uninstall before you delete the namespace: Kubernetes allows a gateway ten minutes for its open answers, and with `kubectl delete namespace` alone it looks again only after five.

## When it is not ready

`/health/ready` says which part cannot be used, and so does the log: `kubectl -n nx logs deployment/nx-nx-server`. The server looks again every five seconds and goes on by itself.

## Without a GPU

Everything works except training: its software needs an NVIDIA GPU. A small model can take its tests and give answers on the processor of the server, but slowly. Set `gpu.enabled=true` to run the server on a node with a GPU.

## Training in the cluster

Training can run in pods of its own, on GPUs that several business units share. [Kueue](https://kueue.sigs.k8s.io/) decides who comes next. How it works is in [docs/decisions/E15.9.md](../docs/decisions/E15.9.md). An administrator of the cluster does this once:

1. Install Kueue. We tested version 0.21.2.
2. Make a namespace that holds nothing but these runs, an account for the server, and give the account [its rights](../engine/nx_engine/modules/compute/cluster/rights.yaml):

   ```
   kubectl create namespace nx-runs
   kubectl -n nx create serviceaccount nx-server
   sed -e 's/SERVER_NAMESPACE/nx/' -e 's/SERVER/nx-server/' -e 's/RUNS/nx-runs/' -e 's/NAME-runs/nx-runs/' \
     engine/nx_engine/modules/compute/cluster/rights.yaml | kubectl apply -f -
   ```

   With two installations in one cluster, replace `NAME-runs` by another name for each.

Then add this to `my-values.yaml` and upgrade:

```yaml
serviceAccount: nx-server
cluster:
  enabled: true
  namespace: nx-runs
```

A server without a way to the internet needs the training software as a file. The bundle from "Install without internet access" brings it, and `GET /api/v1/core/server/bundle` lists its `path`. Add that path as `cluster.settings.software`. All other settings are in [settings.py](../engine/nx_engine/modules/compute/cluster/settings.py).

The pods of the runs reach the server at port 8443 of the service `nx-nx-server-runs`, and nobody else does.

## Tests

`uv run pytest server/tests/test_chart.py` needs only `helm`. The tests in a cluster are explained in [docs/decisions/E02.1.md](../docs/decisions/E02.1.md#a-cluster-for-the-tests).
