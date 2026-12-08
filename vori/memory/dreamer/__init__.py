"""The dreamer (memory spec §8): deliberate and slow where the write path
is reactive and fast. Three jobs — consolidation, extraction, hygiene —
each reading the diff since the last pass, writing only through the
reconcile pipeline and VaultWriter, never deleting, and queueing anything
unsafe to the attention queue with the proposed mutation attached.

A fourth stage, `cli-sources`, reads the other CLIs' own memory and
instruction files — only the ones allow-listed by hand, never writing to
them (`cli_sources.py`).
"""
from .runner import Dreamer  # noqa: F401
