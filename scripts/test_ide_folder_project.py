#!/usr/bin/env python3
"""A VS Code tab's project comes from its folder, never from the machine.

Guards (decision 0035 — an id that does not resolve refuses, it does not
default wider):
  - a folder whose git remote is a product's repo artifact belongs to that
    product (and to its one active project)
  - a folder mapped as a project's own repo belongs to that project
  - a folder that matches nothing has NO project, even while the machine has
    an active one — and its turn context carries no `[work` block
  - two products claiming the same remote is ambiguous: no project
  - the main conversation (no folder) still reads the active project

Run:  python scripts/test_ide_folder_project.py   (or pytest)
"""
from __future__ import annotations

import os
import sys
import tempfile
import types

os.environ["VORI_VERIFY"] = "0"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BILLING = "git@github.com:acme/billing.git"
BOOK = "https://github.com/acme/book"


def _repo(parent: str, name: str, remote: str) -> str:
    d = os.path.join(parent, name)
    os.makedirs(os.path.join(d, ".git"))
    with open(os.path.join(d, ".git", "config"), "w") as f:
        f.write(f'[remote "origin"]\n\turl = {remote}\n')
    return d


def _work(tmp: str):
    os.environ["VORI_HOME"] = os.path.join(tmp, "home")
    from vori import work as work_mod
    from vori.storage import bootstrap, secrets
    from vori.storage.index import Index
    from vori.storage.writer import VaultWriter
    v = bootstrap.start(skip_lock=True).vault
    idx = Index.load_or_rebuild(v)
    return work_mod.Work(vault=v, writer=VaultWriter(v, index=idx, content_lint=secrets.lint_content),
                         index=idx)


def _context(work, folder):
    from vori.session import VoiceSession
    me = types.SimpleNamespace(
        _work=work, _memory=None, _personal_catch_up=lambda sent=None: ("", set(), []),
        _folder_recall_scopes=lambda scope: VoiceSession._folder_recall_scopes(me, scope),
        _recall_scopes=lambda: [])
    return VoiceSession._turn_context(me, "hi", folder=folder)


def test_folder_scope() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        work = _work(tmp)
        ok, prod = work.product_create(name="billing", description="invoices",
                                       artifacts=[{"kind": "repo", "identity": BILLING}])
        assert ok, prod
        ok, proj = work.project_create(name="Dunning", product=prod, problem="chase late invoices")
        assert ok, proj
        ok, book = work.project_create(name="Book", problem="write the book", repo=BOOK)
        assert ok, book
        ok, other = work.project_create(name="Unrelated", problem="elsewhere")
        assert ok, other
        assert work.set_active(other)[0]

        billing = _repo(tmp, "billing-checkout", "https://github.com/acme/billing")
        sub = os.path.join(billing, "src", "deep")
        os.makedirs(sub)
        book_dir = _repo(tmp, "book-checkout", BOOK + ".git")
        stranger = _repo(tmp, "stranger", "git@github.com:someone/else.git")
        nogit = os.path.join(tmp, "plain")
        os.makedirs(nogit)

        # remote match, however it was cloned; a subfolder counts
        assert work.scope_for_folder(billing) == {"project": proj, "product": prod}
        assert work.scope_for_folder(sub) == {"project": proj, "product": prod}
        # a project's own repo
        assert work.scope_for_folder(book_dir) == {"project": book, "product": ""}
        # nothing matches: none — NOT the active project
        assert work.scope_for_folder(stranger) == {}
        assert work.scope_for_folder(nogit) == {}
        assert work.scope_for_folder("/no/such/folder") == {}
        assert work.scope_for_folder("") == {}

        # the machine's active project (Unrelated) never reaches a tab
        assert "Unrelated" in work.context_block()
        assert "Unrelated" not in _context(work, billing)
        assert "Dunning" in _context(work, billing)
        assert _context(work, stranger) == ""
        assert _context(work, nogit) == ""
        # the main conversation is unchanged
        from vori.session import VoiceSession
        main = types.SimpleNamespace(_work=work, _memory=None, _personal_catch_up=lambda sent=None: ("", set(), []))
        assert "Unrelated" in VoiceSession._turn_context(main, "hi")


def test_two_products_one_remote_is_ambiguous() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        work = _work(tmp)
        for name in ("one", "two"):
            ok, p = work.product_create(name=name, description="x",
                                        artifacts=[{"kind": "repo", "identity": BILLING}])
            assert ok, p
        d = _repo(tmp, "co", BILLING)
        assert work.scope_for_folder(d) == {}


if __name__ == "__main__":
    test_folder_scope()
    test_two_products_one_remote_is_ambiguous()
    print("ok")
