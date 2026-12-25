"""Runs on the GPUs of the team server's cluster (E15.9). See docs/decisions/E15.9.md.

- `settings.py` what the installation says about the cluster
- `kube.py` a small client for the Kubernetes API
- `queues.py` the shares of the business units, as queues of Kueue
- `manifests.py` the job of one run
- `view.py` what the cluster says about our runs, read at most every few seconds
- `reasons.py` why a run waits and when it probably starts, in words
- `line.py` and `agent.py` the connection from the pod of a run to this app
- `place.py` one run from its first wait to its end
- `service.py` all of it behind one object
"""
