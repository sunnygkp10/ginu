"""Rich pages in the scratchpad: everything page-side lives in this package.
htmlpad design, layer 1. The user's
"modular build" decision puts the whole feature in one place — storage,
validator, verbs, guide and template here; the frame and kit stylesheet in
`vori-web/src/pages/` — and the rest of the app gets thin hooks into it:

- `store`  — `~/.vori/pages/<id>/`: fragment, manifest, shown-turn links
- `check`  — the static validator; produces the manifest and plain form
- `verbs`  — `taskctl page …`, local and on the session socket
- `guide`  — `taskctl page guide`, read from `seed/guide.md`

A page is HTML, CSS and inline SVG with `data-` attributes and no author
script (design §5.3). The component that travels names the id and carries
the plain form; the HTML never rides in state or a conversation line.
"""
