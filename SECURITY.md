# Security

## Report a problem

Email **security@ginu.ai**. Please don't open a public issue.

Tell us:

- what an attacker could do
- the steps to reproduce it
- your Ginu version or commit, and your operating system

Leave out other people's data, and remove tokens and private conversations from
any logs. Please give us a chance to fix the problem before you publish it.

Fixes go into the newest release and the `main` branch. Older releases aren't
patched.

## What to expect from Ginu

Some things are by design, so please don't report them as problems on their
own:

- By default the agent runs commands and edits files without asking, and can
  reach your home folder. The README explains
  [how to start more carefully](README.md#read-this-first).
- The permission modes decide what the agent asks about. They aren't a sandbox.
- Any program already running as you can read `~/.vori`.

We do want to hear about these:

- another website or another user on the computer controlling your Ginu
- an action that should have asked you first and didn't
- someone joining a phone session they weren't invited to
- leaked tokens, recordings or conversations
- an update being accepted without a valid signature
