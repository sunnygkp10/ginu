"""The storage layer.

Everything durable lives under one directory: the Git vault (the truth),
logs (append-only firehoses), index (derived), cache (re-derivable),
models (downloaded weights). vori is the vault's only writer; every
mutation is one commit, and the commit is the audit log.
"""
