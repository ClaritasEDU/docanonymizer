# DocAnonymizer

Take names and other personal details out of a document, let an AI work on it, then put the names back into the answer. All of it on a machine you control.

Every person gets a code such as `[PERSON_...]`. The same person has the same code in every file of a case. Two people who share a name get two codes. The list that connects codes to people is encrypted and never leaves.

The output is pseudonymized, not anonymous. What a document says can still point to someone, so a person reads and approves every file before it goes anywhere.

## Pick how to run it

| | For | Start here |
|---|---|---|
| **Desktop** | One person on a Mac | [docs/QUICKSTART.md](docs/QUICKSTART.md) |
| **Your own server** | A small team, on an NVIDIA DGX Spark or any Linux server | [docs/DEPLOY.md](docs/DEPLOY.md) |
| **Inside another product** | Adding it to an app you already have | [docs/INTEGRATION.md](docs/INTEGRATION.md) |

All three use the same core, so they find, check and restore the same way. No other application has to change, and each connection is off until you turn it on.

Status, test results and known limits are in [IMPLEMENTATION-STATUS.md](IMPLEMENTATION-STATUS.md). How it is built and what it protects against is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Run it on a Mac

```bash
cd ~/doc-anonymizer && python3 -m venv .venv
```

```bash
cd ~/doc-anonymizer && .venv/bin/pip install --require-hashes -r requirements/desktop.lock
```

```bash
cd ~/doc-anonymizer && .venv/bin/python run.py --open
```

You also need a local model. The quick start covers that.

## How a file goes through

1. **Read.** The file is opened in a separate, locked-down process. Anything that cannot be carried over is listed, such as comments, macros or pictures.
2. **Find.** Rules, column titles, name lists and the local model each look for personal details.
3. **Who is who.** Names join only when an ID or two kinds of evidence agree. The rest is a question for you.
4. **Review.** You see the page beside its cleaned copy.
5. **Check.** A new file is written, opened again and searched for anything left. A problem blocks it.
6. **Approve.** Your approval covers exactly those bytes. Any change cancels it.
7. **Restore.** Paste or drop the AI's answer. Codes that cannot be matched are listed, never guessed.

## File types

| | In | Comes out as |
|---|---|---|
| Spreadsheets | xlsx, xls, ods, csv | xlsx, csv |
| Documents | docx, doc, odt, rtf, txt, md, html | docx, pdf, md, txt |
| Slides | pptx, ppt, odp | docx, pdf, md, txt |
| PDF and scans | pdf, png, jpg, tiff | docx, pdf, md, txt |

Older Office files need LibreOffice. Scans need Tesseract. The server image has both. For Google files, download them as xlsx, docx or pptx first.

The output is a new, plain file. Text, tables, headings and bold survive. Pictures, colors, comments, formulas and page layout do not.

## Which model

Measured with version 1 on a messy 25-row pledge sheet with spouses and phone numbers inside notes:

| Model | Found | |
|---|---|---|
| llama3.2 (3B) alone | 91 of 112 | without the app's own rules |
| llama3.2 with the app's rules | 111 of 112 | missed one spouse in a note |
| llama3.1:8b with the app's rules | 112 of 112 | about 3x slower |

Use `llama3.1:8b` or larger for real files. Models that run in someone's cloud are refused, even when a program on your own machine offers them.

---

## Working with one file (ANONYMIZE and UNANONYMIZE tabs)

1. On ANONYMIZE, drop a file, click `[ DETECT PII ]`, review, click `[ CONFIRM AND SCRUB ]`.
2. If the final check finds something, mask it or say why it may stay. The file is released only when nothing is open.
3. `[ COPY FOR AI ]` copies the text with one sentence that asks the AI to keep the codes as they are.
4. On UNANONYMIZE, pick the keys, then paste the answer or drop the file.

These tabs use shorter codes with 12 characters that are never used twice, so one answer can be restored against many keys. Keys are encrypted with a key from your Mac's Keychain. To use one on another computer, export it with a passphrase and use `[ IMPORT KEY FILE ]` there.

---

## Community ids for spreadsheets (Family Graph)

Rosters and parishioner lists can carry one lifelong id per person (`[I…]`, I plus 16 hex) and per household (`[F…]`, F plus 16 hex), the same id in every file, every year, and every product. Family Graph issues and remembers those ids. Doc Anonymizer never mints one, it asks Family Graph.

This layer applies only to spreadsheets (xlsx, xls, ods, csv) and only when Family Graph is configured. PDFs, DOCX, PPTX, scans, and text files make zero Family Graph calls and are anonymized exactly as before.

**Connect it (one time).** Family Graph runs on the same machine or inside the firewall. Issue a key that carries only the `roster` scope. On a hand-built box:

```bash
cd ~/familygraph
node bin/family-graph.js issue-key docanonymizer roster
```

On the managed Spark server (Family Graph runs in Kubernetes there), run it inside the Family Graph pod, as root on the server:

```bash
k3s kubectl -n familygraph exec -it deploy/familygraph -- node bin/family-graph.js issue-key docanonymizer roster
```

Then in Doc Anonymizer click `[ FAMILY GRAPH: OFF ]`, enter the URL (`http://127.0.0.1:3500` when Family Graph is on the same machine, an `https://` address when it is anywhere else), paste the key, pick the roster type (SCHOOL, PARISH, OTHER), `[ TEST ]`, `[ SAVE ]`. Settings live in `familygraph.json` (0600, gitignored). The key is never shown again or logged. A non-local URL is refused, with no override, because the call carries the whole roster. Changing the URL requires re-entering the key.

The desktop app always listens on 127.0.0.1:5000 and refuses any other Host name (a LAN name or IP in the browser gets a 403).

- **Managed Spark server.** Family Graph there answers on plain `http://[box-ip]:30500`. **Since version 2 the app refuses that address**, because the whole roster would cross the network unencrypted. Until that server offers https, use an SSH tunnel to it and enter the local end of the tunnel, `http://127.0.0.1:[port]`.
- **Hand-built box** with both apps side by side. Reach Doc Anonymizer from your Mac through an SSH tunnel (`ssh -L 5000:127.0.0.1:5000 [user]@[spark-host]`, then open the launch link it printed).

**What happens on a roster.**

1. After detection, the rows go to Family Graph as a dry-run plan. Nothing is written there.
2. The preview shows `COMMUNITY IDS` counts plus a card for each person or household the rules could not settle: `[ SAME PERSON ]` / `[ NEW PERSON ]` / `[ NOT A PERSON ]` (households get SAME / NEW HOUSEHOLD). `[ CONFIRM AND SCRUB ]` stays disabled until every `[?]` is answered.
3. `[ CONTINUE WITHOUT COMMUNITY IDS ]` is an explicit choice. If Family Graph is unreachable the app says so and never silently falls back.
4. On confirm, the commit goes to Family Graph first, then the scrub runs. Name cells become `[I…]`, the household column becomes `[F…]` (or a FAMILY_ID column is appended and removed again on restore). Surnames, free-text mentions, emails, phones, and addresses keep their per-value tokens.
5. The key file records the identity registry, every rewritten cell, and the Family Graph source, so restoring the file puts back exactly what was there and restoring an AI answer turns `[I…]` back into the name.

A one-column sheet is sent only when its header is a name header (Name, Student Name, Full Name), and every person on it becomes a review item.

**Retry safety.** Every commit carries an idempotency key. If the outcome is unknown (timeout, dropped connection, 5xx) the file is frozen: decisions cannot change, and the only ways on are `[ CONFIRM AND SCRUB ]` again, which resends the identical request (Family Graph replays the stored result, nothing is written twice), or `[ CANCEL ]`. If the Family Graph URL or key changed while frozen, the resend is not sent. Decisions Family Graph reports as stale are dropped and the preview says why.

**Timeouts** (seconds, in `.env`): `FAMILYGRAPH_TIMEOUT_S` for quick calls (default 10), `FAMILYGRAPH_ROSTER_TIMEOUT_S` for plan and commit (default 600). A 2,000-row roster planned in about 9 s in testing (longer on a small machine), and Family Graph holds its other requests until it finishes.

---

## Tests

Everything runs on made-up data, with a stand-in for the model and no network.

```bash
cd ~/doc-anonymizer && .venv/bin/pip install --require-hashes -r requirements/dev.lock
```

```bash
cd ~/doc-anonymizer && .venv/bin/python -m pytest -q -n auto
```

---

## Project layout

```
~/doc-anonymizer/
  docanon/               # the core, used by all three ways to run it
    core/                # finding, who is who, codes, checking, restoring, cases
    formats/             # reading and writing files, text recognition
    security/            # encryption, storage, safe connections to local servers
    workers/             # opening untrusted files apart from everything else
    service/             # the server: API, sign-in, jobs, workspace screens
    connectors/          # optional: handing approved files on, outside analysis
  app/                   # the desktop app (ANONYMIZE and UNANONYMIZE, Family Graph)
  static/ templates/     # its screens
  deploy/                # Docker Compose, K3s, checks for a running server
  examples/              # a made-up host app and a made-up receiver
  benchmarks/            # made-up files and measurements
  requirements/          # exact, checked package lists
  tests/
  web/                   # the browser demo
```

---

## Privacy rules

- The app talks only to a model on this machine or, over https, on your own network. For rosters it can also talk to your own Family Graph. Proxy settings are ignored and redirects are refused.
- Mappings are encrypted on disk. Working copies are deleted when a run ends, fails or is cancelled.
- Logs have counts, times and error names. Never text, names or codes.
- The desktop app answers only on 127.0.0.1, only to the link it prints at start, and only to its own page.
- GitHub push exists only for development with made-up files, behind `DOCANON_DEV_GITHUB_EXPORT=1`.

---

## Web edition (a demo)

**Not approved for sensitive files.** It matches patterns only, has no model, no final check of the finished file, and no who-is-who questions. Use it to show the idea, with made-up data.

`web/index.html` is a second, standalone version of the tool - one HTML file
with zero dependencies that runs entirely inside the browser tab. Nothing is
ever uploaded: the "site" is just static code, and the deploy's security policy
(`connect-src 'none'` in `netlify.toml`) makes it technically impossible for
the page to send your document anywhere. Close the tab and nothing remains.

How it differs from the local app:

| | Local app | Web edition |
|---|---|---|
| PII detection | Local LLM (17 categories) | Pattern matching (9 categories) + your custom terms list |
| Formats | pdf docx xlsx csv txt + more | txt md csv docx xlsx |
| Where it runs | Your Mac | Any browser, still 100% on-device |
| Outputs | Anonymized file + key.json | Anonymized file + decoder ring .txt + key.json |

Pattern matching is weaker than an LLM at spotting names, so the web edition
adds a CUSTOM TERMS box - paste the names and organizations you know are in the
document and they are guaranteed to be caught. The preview step still shows
every match for you to confirm or reject before anything is produced.

Key files are interchangeable: a key.json produced by the web edition works in
the local app's unanonymize tab (use `[ IMPORT KEY FILE ]`), and vice versa.
Both editions use the same unique 12-character identifiers and the same
matching and restore rules. The web edition supports the same AI round trip:
`[ COPY FOR AI ]` on the output, and a paste box on the DEANONYMIZE tab that
restores the AI's answer against one or more key files. Its record of issued
IDs lives in the browser's own storage (random IDs only, never document
content).

### Deploy to Netlify (one-time, ~2 minutes)

Option A - drag and drop, no account linking:

1. Go to https://app.netlify.com/drop
2. Drag the `web` folder from this repo onto the page
3. Done. Netlify gives you a URL immediately.

Option B - connect the repo (auto-redeploys when the code changes):

1. Netlify dashboard: Add new site > Import an existing project
2. Pick GitHub and select `ClaritasEDU/docanonymizer`
3. Netlify reads `netlify.toml` automatically (publish dir: `web`, no build command)
4. Deploy

To test locally before deploying, just open the file in a browser:

```bash
cd ~/doc-anonymizer
open web/index.html
```
