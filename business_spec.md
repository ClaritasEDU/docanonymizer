# Business Spec: Doc Anonymizer

**Last updated:** 2026-09-28  
**Status:** v1.4 - unique 12-character identifiers and the AI round trip (anonymize -> analyze in any AI tool -> restore the answer) are built and tested. v1.5 adds lifelong community identifiers for spreadsheets, issued by Family Graph (built and tested on branch claude/gracious-archimedes-8xhkgx, 284 tests passing)

---

## The Problem

Public LLMs are powerful analytical tools. But the most valuable documents - donor lists, personnel records, financial reports, legal contracts - contain PII that cannot legally or ethically be sent to a third-party server. This creates a hard wall: the data that most needs analysis is the data that can't be shared.

Existing anonymization tools are either cloud-based (defeating the purpose) or require technical setup that non-developers can't manage. There is no simple, local, reversible document anonymizer built for a non-technical operator.

---

## The Solution

A locally-hosted web app that runs entirely on the user's machine. It accepts any major document format, uses a locally-running LLM to detect PII, and replaces every instance with a consistent labeled placeholder. The original document never leaves the machine.

The core flow the owner uses it for:

1. Add a spreadsheet (or any document).
2. Names, emails, phone numbers, addresses (and the other PII categories) become unique 12-character hex identifiers like `[PERSON_3A4F9C2B1D0E]`. With Family Graph connected, the people and households on a spreadsheet get their lifelong community ids instead (`[I…]`, `[F…]`) - see Community Identifiers below.
3. See the anonymized output on screen, verified clean.
4. Paste it into any AI tool for analysis.
5. Bring the AI's answer back. Every identifier becomes the real value again - with no chance of mixing up two people, two addresses, or two phone numbers.

The key design decisions that make this useful rather than just safe:

**Unique identifiers, one per value, never reused.** (Owner decision 2026-09-27, replacing the v1.3 shared-suffix design.) Every distinct value gets its own 12-character hex identifier: Jane Smith is `[PERSON_3A4F9C2B1D0E]`, her email is `[EMAIL_7C1B0A94E2D3]`. The same value repeated anywhere keeps its identifier, so counts, rankings, and joins still work for analysis. No identifier is ever issued twice - not within a file and not across files - because every new ID is checked against all saved keys and a permanent ledger of issued IDs. Two spreadsheets pasted into the same AI chat can never collide.

Why the change: under v1.3, Jane's name, email, and phone shared one suffix (`_3A4F`). When an AI answer referred to just the ID, or relabeled it, there was no way to know whether it meant her name or her email - and v1.3 could even give two different name variants the same placeholder. One ID per value makes every identifier a one-to-one pointer back to exactly one original. The relational structure an analyst needs is still there: in a spreadsheet the row carries it, and the key file records which values the model believed belong together (`linked_to`).

**Comprehensive PII coverage.** 17 PII categories covering the full range of sensitive data types: names, email, phone, address, SSN/tax IDs, organizations, financial account data, dates of birth, student/employee IDs, IP addresses, usernames, grades/GPA, medical and health information, immigration status, race/ethnicity, religion, and gender/pronouns. A SANITIZE ALL mode covers everything by default. Sensitive categories are visually flagged so the operator knows what they are enabling.

**Mandatory human preview.** Before any file is written, the operator reviews every detected PII span highlighted inline with its proposed replacement. False positives can be deselected. Nothing is scrubbed until the operator explicitly confirms. This step cannot be skipped.

**Deep scrub, not just find-and-replace.** Replacing visible text is not enough. DOCX and XLSX files contain PII in hidden layers: tracked changes, revision history, comments, and author metadata embedded in XML. The app strips all of these, walks every XML file in the document archive, and constructs the output as a freshly built file - never a modified copy of the original binary. There is no path by which the original content can survive in the output.

**Verified clean before release.** After scrubbing, the app re-extracts all text from the output file and scans it against both the replacement map and a set of regex patterns for common PII formats. The download button stays disabled until this scan returns zero matches. The operator sees a visible VERIFIED confirmation before the file is available.

**Full reversibility, including AI output.** A local key file maps every identifier back to the original value. The operator can restore at any time, on any machine that has the key file, without any network access. Restoring works on whatever the AI hands back - pasted text, or a .txt / .md / .csv / .xlsx / .docx file - and tolerates how AI tools mangle identifiers: lowercased, brackets dropped, markdown-escaped (`\[PERSON\_...\]`), relabeled (`[DONOR_...]`), or reduced to the bare 12-character hex. Because each ID is unique, the hex alone is enough to restore safely. Anything that looks like an identifier but isn't in the selected keys (a typo, a truncated ID) is left untouched and listed, never guessed. All saved keys can stay selected at once, since IDs never overlap; keys from another machine can be imported.

**Copy for AI.** The anonymized output has a `[ COPY FOR AI ]` button that prepends one sentence asking the AI to keep identifiers exactly as written. That single instruction is the biggest factor in getting a cleanly restorable answer.

**Any local LLM.** The app connects to any locally-running LLM server - Ollama, LM Studio, llama.cpp, or any OpenAI-compatible endpoint. Multiple endpoints can be configured and switched between. This future-proofs the tool against any single model or runtime becoming unavailable.

**Direct repo delivery.** After a verified scrub, the operator can push the anonymized file directly to a GitHub repository branch. This closes the last gap in the workflow: the clean file goes exactly where the analyst needs it, without the operator manually downloading and uploading it.

**Copy / paste straight from the screen.** Many uses of this tool end with the operator pasting clean text into another app (a chat with a public LLM, a Slack thread, an email). After a verified scrub, the anonymized text is also available right in the page with a one-click `[ COPY ALL ]`. No file download, no opening another app, no risk of grabbing the wrong file. The downloadable file is still produced and verified - on-screen text is an additional output, not a replacement.

---

## Who Uses This

Primary user: a single operator (initially the product owner) who needs to prepare documents for AI-assisted analysis without exposing sensitive data to public services.

Secondary use: small teams where documents pass through a compliance review step before going to analysts who use AI tools.

**Role in the ClaritasEDU school suite (owner ruling 2026-08-06):** this
tool is the designated deep-scrub for school newsletters headed to any
frontier model outside ParentPoint's own guarded extraction pipeline —
e.g. an operator pasting a newsletter into a hosted AI chat for ad-hoc
analysis. ParentPoint's automated pipeline keeps its own roster-driven
name tokenizer; this tool covers what a roster structurally can't know
(non-roster names, addresses, phones — the full 17-category sweep). The
ruling, its Beacon counterpart (already-family-distributed newsletters may
reach Beacon PII-intact — that content is school-published), and the open
integration-shape decision (manual pre-step today; possibly a service on
the school's on-prem box later, using its local LLM — tracked as
parentpoint tracker B50) live in `parentpoint/PROTECTED_DATA_CLASSES.md`
Part 1 ("Newsletters — owner rulings 2026-08-06"). Nothing about this
tool's local-only privacy contract changes: the scrub still never runs in
the cloud, by construction.

---

## Why Local

- HIPAA, FERPA, and diocesan data governance rules prohibit sending certain records to third parties
- Donor confidentiality expectations in Catholic nonprofit fundraising
- Personnel records cannot leave HR systems without authorization
- Legal contracts under NDA cannot be sent externally
- Student records (grades, IEP status, medical accommodations) carry strict handling requirements under FERPA and IDEA

A local tool with no external dependencies satisfies all of these constraints by construction, not by policy. The only permitted external network call is the GitHub push, and only when the operator explicitly initiates it with a verified-clean file. Family Graph, when connected, is not an external call: its URL must be localhost or a private LAN address, with no override.

---

## Scope Boundaries

This is a document preparation tool, not an analysis tool. It anonymizes. It does not summarize, classify, or extract insights. Those jobs belong to the LLM the user runs the anonymized document through afterward.

v1 ships with text-preserving output for PDF and PPTX (formatting not rebuilt). Full format-preserving output for XLSX, DOCX, and CSV. All other major formats extracted to text.

v2 targets PDF rebuild with formatting preserved, and in-place PPTX scrubbing.

---

## Web Edition (added 2026-07-17)

A second delivery channel: `web/index.html`, a single static page deployable to
Netlify. It exists for the case where the operator is away from the machine
running the local LLM but still needs to anonymize before pasting into a
public LLM.

The privacy guarantee holds by construction: the page is static, all
processing happens inside the browser tab, and the deploy's security policy
(connect-src 'none') makes network calls from the page impossible. The
document never leaves the device.

Differences from the local app, accepted as scope:

- Detection is pattern-based (9 categories) plus an operator-supplied custom
  terms list - not LLM-based. Weaker on names; the custom terms box and the
  mandatory preview are the compensating controls.
- Formats: txt, md, csv, docx, xlsx. No PDF.
- Outputs three artifacts per run: the anonymized file, a human-readable
  decoder ring (.txt), and a key.json interchangeable with the local app's
  key files. Either the decoder ring or the key.json drives deanonymize.
- Same identifier rules as the local app (2026-09-27): unique 12-character
  IDs, the same single-pass engine, and the same tolerant restore. The AI
  round trip works in the browser too (copy for AI, paste the answer back,
  one or more keys). Issued IDs are remembered in browser storage (random
  IDs only); if storage is blocked, uniqueness holds within the tab.
- Verification hard-blocks release only on actual replacement-map residue.
  Generic pattern residue is a warning, not a dead end.

---

## Community Identifiers (added 2026-09-28)

The owner's goal: every community member a spreadsheet surfaces (school rosters, parishioner lists) gets one lifelong identifier - `I` + 16 hex for the person, `F` + 16 hex for the household - and the same human is never issued a second one in any product (Family Graph, Doc Anonymizer, MissionIQ, later ParentPoint and TeacherAIde). Two humans never share one.

The product contract:

- **Family Graph is the only minter.** Doc Anonymizer never mints identity. For a tabular file (xlsx, xls, ods, csv) it asks Family Graph whether each person and household already exists. Every other format makes zero Family Graph calls.
- **Obvious cases are automatic, anything uncertain goes to a person.** Family Graph's strict matching decides the clear matches and clear non-matches. Everything else shows up in the preview as a card with [ SAME PERSON ] / [ NEW PERSON ] / [ NOT A PERSON ] (households: SAME / NEW HOUSEHOLD). [ CONFIRM AND SCRUB ] stays disabled until every card is answered. A one-column sheet is only sent when its header is a person-name header, and every name on it is a review item, never automatic.
- **Nothing is minted until the operator confirms.** The preview runs a dry-run plan that writes nothing. On confirm, the commit goes to Family Graph first, then the scrub runs.
- **No silent fallback.** If Family Graph is unreachable or too slow, the app says so. Going ahead without community ids is an explicit [ CONTINUE WITHOUT COMMUNITY IDS ] choice.
- **Retry safe.** Every commit carries an idempotency key, so a resend never writes twice. If the outcome is unknown (timeout, dropped connection, 5xx) the file is frozen: decisions cannot change, and the only ways on are resending the identical request or cancelling the file. Decisions Family Graph reports as stale are dropped and the operator is told why.
- **What gets which id.** Name cells become `[I…]`. Surname cells, free-text mentions, emails, phones, and addresses keep their per-value tokens. A household column becomes `[F…]`, or a FAMILY_ID column is appended and removed again on restore. Formula cells are reported, not rewritten.
- **Restore.** The key file adds the identity registry, the identity cells, and the community source (Family Graph host name, import run ids, category, commit time). The anonymized file restores cell by cell, exactly. AI text restores community ids even when lowercased, un-bracketed, escaped, or reduced to bare hex, but only when a selected key actually holds community ids. If Family Graph later merges two records, the losing id becomes a permanent alias of the winner, so older files still restore and still look up.
- **Connection and secrets.** The [ FAMILY GRAPH - COMMUNITY IDS ] panel takes a URL and an API key, stored in `familygraph.json` (0600, gitignored). The key is never shown again or logged, and it carries only Family Graph's `roster` scope (issued with `family-graph issue-key docanonymizer roster`). Changing the URL requires re-entering the key. Proxy settings are ignored for these calls.
- **Web safety.** The app listens on 127.0.0.1 only, answers only to a localhost Host header (DNS rebinding), and refuses any state-changing request that is not same-origin.
- **Deployment.** Family Graph runs on the local Spark server inside the firewall (Kubernetes, managed from HQ, reachable on the site network at port 30500). Doc Anonymizer is not on that server yet: it runs on the operator's Mac inside the firewall, stays on 127.0.0.1, and calls Family Graph over the site network. On a hand-built box both can run side by side, with Doc Anonymizer reached through an SSH tunnel. Logs hold counts, HTTP status, and timings only - never names, ids, candidate data, or document text.
- **Timeouts.** `FAMILYGRAPH_TIMEOUT_S` for quick calls (default 10 s) and `FAMILYGRAPH_ROSTER_TIMEOUT_S` for plan and commit (default 600 s). A 2,000-row roster took Family Graph about 9 seconds to plan in testing (longer on a small machine), and it holds its other requests until it finishes.

---

## Operational Decisions (resolved during implementation)

The PRD listed six open questions. All six are resolved as built (items 1-6), followed by later decisions; two items are deferred to v2.

**Resolved:**

1. **Auto-cleanup of `/uploads` and `/output`.** `/uploads/` is purged immediately after every terminal state - success, failure, or cancel - along with any LibreOffice conversion temp directory and staged scrub files. An output that fails verification still contains PII, so it is deleted too (quarantined), never left in `/output/`. Verified outputs and `/keys/` are kept - they are work product.
2. **XLSX formulas containing PII.** The formula cell is not rewritten by the cell pass, but the deep XML pass replaces PII literals inside formula text, and the verifier scans raw sheet XML so formula content can never escape the map scan. `formula_warnings` still surface so the operator can confirm the formula still computes.
3. **LLM timeout mid-chunk.** Retry the chunk (3 attempts with backoff), then abort the whole run. A skipped chunk would ship PII with no safety net - names and addresses have no regex shape the verifier could catch. The earlier "log and continue" behavior was a privacy hole and is gone.
4. **False-positive regex matches in verification.** Verification now has two tiers. Any replacement-map original still present anywhere in the output is a hard fail that blocks release and deletes the output. Generic pattern hits (phone-shaped, IP-shaped strings) are warnings shown in the results panel - they cannot block, because any 10-digit invoice number or version string would otherwise dead-end a clean document.
5. **Operator-added PII terms.** A CUSTOM TERMS box on the anonymize panel takes one term per line (optional `ORG:`-style type prefix). Terms found in the document are guaranteed catches regardless of what the LLM finds. This replaces the deferred highlight-and-tag preview UI with something simpler.
6. **Endpoint locality.** Enforced server-side, not just in the browser. Saving a non-local endpoint requires an explicit override flag, and every LLM call to a non-local endpoint logs a loud warning.

7. **Identifier uniqueness (2026-09-27).** Enforced, not probabilistic: new IDs are checked against the session, every key in `/keys`, `keys/issued_ids.ledger` (append-only, random IDs only, no PII), and IDs issued by the running process.
8. **Legacy 4-character keys (2026-09-27).** Still restore, but only with their tag present (`[PERSON_3A4F]`), since a bare 4-character hex is too common in ordinary text. Old keys that gave two values the same placeholder restore to the longer value and say so. They are opt-in in the key picker; if two selected keys disagree about an identifier, restore refuses and names both keys.
9. **Short numbers (2026-09-27).** A value with no letters and fewer than 7 digits (a grade, room number, ZIP, 5-digit student ID) is replaced only where it stands as a whole number - a grade of 94 does not touch 1945, 94.5, 1,945, cell A94, or row 94 of a spreadsheet, but every item of a comma list like `204518,78704` is caught. Phones, SSNs, and account numbers keep plain substring matching.
10. **Spreadsheet realities (2026-09-27).** Phones, ZIPs, and birthdays stored as numbers or dates are scrubbed (the cell becomes text). Sheet titles are sent to detection and verification. A title containing PII gets the bracket-free form (`ORG_B9442179E0EE`, since Excel forbids brackets in sheet names), or a unique `SHEET_<id>` when that won't fit in 31 characters; every formula, defined name, and pivot reference follows the rename, and the key file records the exact original title so restore is exact. Formulas are only ever changed inside their "string literals" - references like `B7` or `A94` are never touched.
11. **Placeholder protection is exact (2026-09-27).** Only the run's own placeholders are protected from re-replacement. A record number that happens to look like a token (`MRN_000123456789`) is still replaced and still verified.
12. **Overlapping detections (2026-09-27).** When two detected values overlap in the text ("Patient Jane" and "Jane Smith" inside "Patient Jane Smith"), the overlapping stretch is registered as one value with its own ID. Otherwise a fragment ("Smith") would survive that no scan can see.

13. **The model is not trusted alone (2026-09-27).** Measured against real llama3.2 on a messy 25-row pledge sheet, the model by itself caught 91 of 112 PII values and tagged pledge amounts as PII. Detection now layers deterministic recall on top: precise patterns (email, phone, SSN, card, IP, street address) and, for spreadsheets, column consensus (a column the model mostly tagged as names is all names). Amount-like values are never replaced unless the type is one where a bare number is PII (student ID, grade). Result on the same sheet: 111 of 112 caught, pledge column intact. The residual risk is a name mentioned only in free text that the model misses - the mandatory preview and custom terms are the controls for that. With llama3.1:8b the same sheet scored 112 of 112 (about 3x slower); it is the recommended model for sensitive data.
14. **Model answers must be complete (2026-09-27).** Local model calls stream and time out only when the model stalls; Ollama gets an explicit context window and a JSON schema; an answer that runs out of room is split and rescanned; an answer that can't be read is a failed scan (retry, then stop), never "no PII".
15. **Uploads never linger (2026-09-27).** Starting a new file cancels the unfinished one, closing the tab cancels the run, a run abandoned at the preview for 2 hours is discarded, and anything left in /uploads at startup is deleted.
16. **Preview type toggles (2026-09-27).** One click keeps an entire type as original text across the whole document (for when a model mislabels a whole category).
17. **Community ids are for spreadsheets only (owner, 2026-09-28).** With Family Graph connected, a roster (xlsx/xls/ods/csv) gets one lifelong id per person (`[I…]`) and household (`[F…]`). PDFs, Word files, slides, and plain text never reach Family Graph and come out exactly as they would with it disconnected: no identity fields in the key, no FAMILY_ID column. Protection of those ids is by the exact tokens a roster run wrote, never by their shape, and the forgiving restore of them (lowercase, bare hex) only switches on when a selected key actually holds community ids - a 16-character hex string in an ordinary document is never touched. A slow Family Graph (a large roster can take a minute or two) is waited for, up to `FAMILYGRAPH_ROSTER_TIMEOUT_S` (600 s); if it still does not answer, nothing is scrubbed and the operator retries or explicitly continues without community ids.

**Deferred to v2 (both done in version 2):**

18. Encrypted key files at rest.
19. Marking text in the document itself, now in the workspace.

---

## Version 2 (added 2026-12-24)

**What changed in the product.** It was one person cleaning one file on one Mac. It is now a small core that can run in three places: a Mac, a private server such as an NVIDIA DGX Spark, or inside a product you already have. The promise is the same. Originals and the list of who is who stay where you put them.

**Decisions**

1. **Nobody has to adopt it.** Each connection to another product is optional and off by default. This repository tests them against made-up receivers and changes no other project.
2. **A name is not a person.** Two students can share one. The app joins records on evidence and asks when it is not sure. It never guesses. That costs some clicks on lists that have only names, and we accept that.
3. **A person approves every file.** The app never says a file is anonymous or 100 percent clean. It says what it read, what it left out and what it checked.
4. **Some material stays home.** Enrollment, health, IEP, payroll and HR files are never sent to an outside AI, even after they are cleaned.
5. **Layout is worth less than safety.** Output is a new, plain file.
6. **Outside AI is a separate choice.** It needs an administrator, a review of the provider's terms, and a container that holds no key.
7. **One server, a small team.** No cluster, no single sign-on yet.
8. **The browser edition is a demo.** It is not approved for sensitive files.

**What has to be true before real files go in**

- The owner approves the go-live.
- It has run on the real server with the real model, on made-up files, and the results were read.
- A person who did not build it has looked at the security.
- The backup was restored once, on purpose.
- Someone is named to approve files and someone to hold the vault key.
