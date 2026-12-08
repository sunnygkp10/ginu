"""Adapters — vori's own store, projected out to whatever a vendor's tool
expects to find in its own directory.

The user's generalised principle (decision 4): *vori's data never lives inside
a vendor's directory. Integration with a specific CLI is always an adapter
over vori's own store, never a dependency of it.*

So everything in this package reads the vault and writes somewhere else,
never the reverse. Swapping the Claude CLI for another agent runner means
writing a sibling of `claude_skills.py`; it never means moving an item, and
it never means an area module learning what a vendor's layout looks like.
"""
