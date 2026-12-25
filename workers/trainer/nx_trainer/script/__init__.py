"""Custom training scripts (TRN-16).

A team brings its own training code as a package (`nx.script/v1`, see
`nx_engine.contracts.training.ScriptManifest`). The worker runs it in a locked-down process
(`box`), feeds it the rows and the base model through `nx_script` (`api`), turns what it reports
into the usual events (`backend`), and takes only safetensors from it (`results`). The result
then goes through the same gate as any other run.

Nothing here imports PyTorch: the script brings its own use of it, in its own process.
"""
