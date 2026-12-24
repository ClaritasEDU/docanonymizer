"""An unrelated pretend application that uses DocAnonymizer as a library.

It keeps its own storage, its own users and its own rules. There is no web
server, no Spark and no other product here. Made-up data only.

    python -m examples.host_app.app
"""

from __future__ import annotations

import json
import sqlite3

from docanon import Actor, Anonymizer, Policy, ReleaseBlocked, StaticKey, Vault


class SqliteStore:
    """The host's database as storage: four methods. Records are sealed with
    the host's key before they reach the table."""

    def __init__(self, path: str, key: bytes):
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("CREATE TABLE IF NOT EXISTS docanon (kind TEXT, id TEXT, body TEXT, PRIMARY KEY (kind, id))")
        self._vault = Vault(StaticKey(key))

    def put(self, kind, rec_id, payload, owner=""):
        self._db.execute("REPLACE INTO docanon VALUES (?, ?, ?)", (kind, rec_id, json.dumps(self._vault.seal(kind, rec_id, payload, owner))))

    def get(self, kind, rec_id, owner=None):
        r = self._db.execute("SELECT body FROM docanon WHERE kind = ? AND id = ?", (kind, rec_id)).fetchone()
        return self._vault.open(json.loads(r[0]), kind, rec_id, owner) if r else None

    def delete(self, kind, rec_id):
        return self._db.execute("DELETE FROM docanon WHERE kind = ? AND id = ?", (kind, rec_id)).rowcount > 0

    def ids(self, kind):
        return [r[0] for r in self._db.execute("SELECT id FROM docanon WHERE kind = ? ORDER BY id", (kind,))]


class HelpDesk:
    """The pretend product: summarizes support files with an AI it calls itself."""

    def __init__(self, db: str, key: bytes, model, ai):
        self.anon = Anonymizer(store=SqliteStore(db, key), model=model,
                               profiles={"support": Policy("support", "Support files", retention_days=3)})
        self.ai = ai

    def start(self, user_id: str, data: bytes, name: str) -> dict:
        me = Actor(user_id)                                     # from the host's own sign-in, never from a request field
        case = self.anon.create_case("support", actor=me)
        doc = self.anon.run(case, data, name, actor=me)
        return {"case": case, "document": doc, "questions": self.anon.review(case, actor=me)["questions"]}

    def send(self, user_id: str, case: str, doc: str, confirmed_digest: str) -> str:
        """After a person looked at the check. No approval, no AI call."""
        me = Actor(user_id)
        self.anon.approve(case, doc, confirmed_digest, actor=me)
        safe, _ = self.anon.artifact(case, doc, actor=me, leaving=True)
        answer = self.ai(safe)
        text, report = self.anon.restore_text(case, answer, actor=me)
        if not report.complete:
            text += f"\n({len(report.unresolved)} codes could not be matched and were left as they are.)"
        return text


def main() -> None:
    import os

    class RulesOnly:                                            # stands in for a local model in this example
        name = "none"

        def complete(self, prompt, schema=None):
            return "[]"
    seen = []

    def pretend_ai(data: bytes) -> str:
        seen.append(data)
        return "Summary of " + data.decode().splitlines()[0]
    desk = HelpDesk(":memory:", os.urandom(32), RulesOnly(), pretend_ai)
    t = desk.start("user-1", b"Customer: Ava Example, phone 512-555-0101, order 7\nThe lamp arrived broken.", "ticket.txt")
    try:
        desk.send("user-1", t["case"], t["document"], "sha256:not-checked")
    except ReleaseBlocked as exc:
        print("before the check:", exc)
    check = desk.anon.build(t["case"], t["document"], actor=Actor("user-1"))
    print("check:", check["state"])
    print("restored answer:", desk.send("user-1", t["case"], t["document"], check["digest"]))
    print("the AI saw:", seen[0].decode())


if __name__ == "__main__":
    main()
