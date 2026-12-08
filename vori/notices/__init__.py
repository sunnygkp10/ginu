"""Service notices: the operator's channel to every installed Ginu.

    parse.py   the file's rules, as one pure function
    check.py   the fetch, the local.json cache, the trigger callback
    pen.py     the single `notices` slice writer
    acts.py    `notice_dismiss`

A small static JSON file on the releases host. No file, a 404 or an empty
list means the app does nothing at all.
"""
