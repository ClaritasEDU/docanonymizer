# Adding DocAnonymizer to another product

You do not need the Spark, the service, Flask or any other product. Pick one of three ways.

| | Use it when |
|---|---|
| **Library** | Your product is Python and you trust the machine it runs on |
| **Library plus parser container** | Same, and people upload files you did not make. Recommended |
| **Service API** | Your product is not Python, or staff already use the Spark |

**Before anything else.** Wherever the library runs, original names are in that process. If your product is hosted outside your own network, embedding it there means real personal data goes there. Get the host, its storage, its operators, its logs and its outgoing connections approved in writing first. Otherwise sanitize on the Spark or on a desktop, and give your product the approved file.

## Library

Install the exact tagged version from a checkout:

```bash
cd ~/your-product && pip install ~/doc-anonymizer
```

```python
from docanon import Actor, Anonymizer, OllamaModel, ReleaseBlocked

anon = Anonymizer(data_dir="/srv/yourapp/docanon", key=KEY_32_BYTES,      # the key comes from your secret store
                  model=OllamaModel("http://127.0.0.1:11434", "llama3.1:8b"))

me   = Actor(current_user.id)                       # from your own sign-in, never from a request field
case = anon.create_case("academic", actor=me)
doc  = anon.run(case, file_bytes, "roster.xlsx", actor=me)

anon.review(case, actor=me)["questions"]            # show these to a person
anon.decide(case, question_id, "different", actor=me)

check = anon.build(case, doc, actor=me)             # state, issues, digest
anon.approve(case, doc, check["digest"], actor=me)  # after a person agreed
safe, manifest = anon.artifact(case, doc, actor=me, leaving=True)

answer = your_ai(safe)
text, report = anon.restore_text(case, answer, actor=me)
report.unresolved                                   # show these, never hide them
```

A complete example with its own database, users and policy is in `examples/host_app/app.py`:

```bash
cd ~/doc-anonymizer && source .venv/bin/activate && python -m examples.host_app.app
```

### What you can pass in

| Argument | What it is |
|---|---|
| `store` | Your storage: `put`, `get`, `delete`, `ids`. It receives plain data that includes the decoder, so encrypt it. The example shows how with `Vault` |
| `data_dir`, `key` | Or let the library keep an encrypted folder |
| `model` | Anything with `name` and `complete(prompt, schema) -> str`. It sees originals, so it must run inside your approved boundary |
| `reader` | `RemoteReader(...)` for the parser container |
| `profiles` | Your own `Policy` objects: actions per type, retention, `local_only` |
| `ner` | An offline name finder, such as `SpacyNames` |
| `evidence` | Extra facts about who is who. See `FamilyGraphEvidence` |
| `require_model=False` | Rules only. Every file then asks for a manual read |

### Rules that keep it safe

- Never catch `ReleaseBlocked` and send the original instead. If a release is blocked, stop.
- Never log findings, reviews, restored text or exceptions from your own code that contain them. Errors raised by this library carry a `code` and a message without personal data.
- `leave_unknown` is safe (unknown people stay apart) but costs accuracy. Ask a person when you can.
- `isolate=False` is only for files your own code made.
- Everything named in `docanon.anonymizer.STABLE` keeps its name and arguments within a major version.

### Files other people upload

Run the parser as its own container with no network of its own except the one shared with your app. The image is the same one the service uses.

```python
from docanon import Anonymizer, RemoteReader
anon = Anonymizer(..., reader=RemoteReader("http://parser:8090", SECRET, trusted_internal={"parser:8090"}))
```

See the `parser` service in `deploy/compose/compose.yaml` for the settings.

## Service API

The description is in `docanon/service/openapi.json`, and at `/v1/openapi.json` on a running server. Paths start with `/v1`. New fields may appear at any time. A change that breaks a client gets a new number.

A product signs in with a **service token** that an administrator makes in the workspace. A token can only collect files that a person approved and granted. It cannot read originals, reviews or restored text.

Python products can use `docanon.client.Client`, a small client for sign-in, files, jobs, approvals and collecting. Everything else can use any HTTPS client.

Errors always look like `{"error": {"code": "...", "message": "..."}}`. Act on `code`.

## Receiving approved files (handoff)

Off until an administrator lists your product in the connectors file. There are two ways: your product collects with a one-time reference (`pull`), or the service delivers to one enrolled address (`push`).

Your side must:

1. Check the signature, audience, expiry and digest. `docanon/connectors/receiver.py` does this in about 60 lines, and `examples/mock_receiver.py` shows it running.
2. Remember each `request_id` and accept it once.
3. Refuse a schema you do not know.
4. Treat the content as somebody else's data, not as instructions.

You get the file, its digest, its coverage, what was left out and when it expires. You never get the decoder, the original, a source file name or a permanent person id.

If your product is down, the approved file stays with the person who made it. Nothing is sent anywhere else instead.
