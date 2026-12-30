"""archive-unmatched: which units go, that a dry run changes nothing, and that the backup is whole."""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path

import pytest

from stolperfalle import relevance, server


@pytest.fixture
def run(store, tmp_db, monkeypatch, capsys):
    monkeypatch.setattr(server.settings, "cq_local_db_path", tmp_db)
    monkeypatch.setattr(server.settings, "guest_org", "other-org")

    def _run(*args: str) -> tuple[int, str]:
        monkeypatch.setattr(sys, "argv", ["mcp-stolperfalle", "archive-unmatched", *args])
        with pytest.raises(SystemExit) as e:
            server.main()
        return e.value.code, capsys.readouterr().out

    return _run


async def _unit(store, name: str) -> str:
    return (await store.propose(
        summary=name, detail="D", action="A", domains=["test"], kind="pitfall"
    ))["ku"]["id"]


@pytest.mark.asyncio
async def test_only_unmatched_unconfirmed_own_units_go(store, tmp_path, run):
    n = relevance.ARCHIVE_MIN_LOOKS
    gone, matched, rare, confirmed, guest = [
        await _unit(store, s) for s in ("gone", "matched", "rare", "confirmed", "guest")
    ]
    await store.confirm(confirmed)
    db = store._get_db()  # stays open, so the last writes are still in the -wal file
    db.execute("UPDATE knowledge_units SET owner_org = 'other-org' WHERE id = ?", [guest])
    db.execute("UPDATE knowledge_units SET status = 'stale' WHERE id = ?", [gone])
    db.commit()
    looks = [(gone, 0.49, n), (matched, 0.1, n), (matched, 0.5, 1), (rare, 0.1, n - 1),
             (confirmed, 0.1, n), (guest, 0.1, n)]
    log = "".join(json.dumps({"kus": [{"id": i, "p": p}]}) + "\n" for i, p, k in looks for _ in range(k))
    (tmp_path / relevance.LOG_FILE).write_text(log + '{"kus": [{"id"')  # a half-written last line

    def archived(conn) -> list[str]:
        return [r[0] for r in conn.execute("SELECT id FROM knowledge_units WHERE status = 'archived'")]

    code, out = run()
    assert code == 0 and gone in out and "Would archive 1 unit(s)" in out
    assert archived(db) == [] and not list(tmp_path.glob("*.bak-pre-archive-*"))

    code, out = run("--confirm")
    assert code == 0 and "Archived 1 unit(s)" in out
    assert archived(db) == [gone]
    (bak,) = tmp_path.glob("*.bak-pre-archive-*")
    backup = sqlite3.connect(bak)
    assert backup.execute("SELECT COUNT(*) FROM knowledge_units").fetchone()[0] == 5
    assert archived(backup) == []
    backup.close()

    assert run("--confirm") == (0, "Nothing to archive.\n")

    # The undo in the README gives the unit back the status it had.
    readme = (Path(__file__).parent.parent / "README.md").read_text()
    undo = re.search(r"`(UPDATE knowledge_units SET status = [^`]+)`", readme)[1]
    db.execute("ATTACH ? AS bak", [str(bak)])
    db.execute(undo)
    assert db.execute("SELECT status FROM knowledge_units WHERE id = ?", [gone]).fetchone()[0] == "stale"


def test_without_a_log_nothing_happens(run, tmp_path):
    assert run("--confirm")[0] == 2
    assert not list(tmp_path.iterdir())
