# Implementation status

Version 2.0.0, 2026-12-24. Everything below was measured on made-up data in a cloud build machine. **Nothing was deployed, and no other repository was touched.**

## The short version

The roadmap is built and tested in all three forms: Mac app, private server, and library for another product. It is ready for your review. It is **not yet cleared for real files**. Four things stand between here and there:

1. **It has never run on a real DGX Spark or a GPU.** The arm64 image was tested on an ordinary Arm machine.
2. **One known security hole in a package has no fix yet.** See "Open security item".
3. **No outside person has reviewed the security.** Two AI reviewers did, separately from the work, and found 31 problems. All are fixed, but that is not the same thing.
4. **You have not approved a go-live.** That is yours to decide.

## What will feel different

- The app opens through the link it prints at start.
- **Family Graph or a model on another machine must now use https.** Your managed Spark server offers Family Graph on plain `http://[box-ip]:30500`, and the app now refuses it. Use an SSH tunnel until that server has https.
- More questions about who is who. A list with only names, where one name is on several rows, now asks once per name.
- Old keys still open. The app offers to encrypt them.
- Restored and cleaned files are rebuilt, so formulas come out as values.

## Branch and commits

Branch `claude/dazzling-lovelace-gjjzje`, from `b2f2d42`.

| Commit | What |
|---|---|
| `9a18194` | Security, formats, detection, identity and case engine |
| `cc57c52` | Phase 1. The nine P0 security findings in the desktop app |
| `b009704` | Phases 2 and 3. Test files with known answers, and the gaps they showed |
| `3eb1124` | Phase 4. Library, separate file reader, local analysis |
| `9673ee4` | Phase 4. Server API, sign-in, jobs, handoffs, command line, sample host app |
| `bb7c723` | Phase 6. Workspace screens |
| `ef5c376` | Phase 5. Image, Compose, K3s, CI, benchmark, first review's fixes |
| `fc2ccfe` | Second review's fixes |
| `516613c` | Tests for hidden content, hostile files and older formats. Limit on model answers |
| `414e569` | Guides, changelog, PRD, business spec, project rules |
| `7dbbfdc` | Client for the API |
| `1fc0158` | CSV fix for Python 3.11 and 3.12, found by the pull request checks |
| `5c607bc` | Tests no longer trip over random codes |

Commits that only touch this file are not listed.

## Done, by phase

| Phase | State |
|---|---|
| 0. Threat model, decisions, what we will not build | Done. `docs/ARCHITECTURE.md`, `docs/DECISIONS.md` |
| 1. P0 security, SEC-01 to SEC-09 | Done, with a test for each |
| 2. Who is who, detection, formats | Done, except the formats listed under "Not built" |
| 3. AI round trip and restore | Done |
| 4. Library, server, optional connections | Done. Every connection is off by default and tested against a stand-in |
| 5. Spark and container deployment | Built and tested on ordinary machines. Not on a Spark |
| 6. Workspace | Done. The main path runs in a real browser on every test run |
| 7. Documents and handover | Done, with this file |

## Test evidence

| Check | Result |
|---|---|
| Automated tests, Python 3.11 and 3.13 | **525 passed, 0 failed, 0 skipped** |
| Same tests on GitHub's own machines | See the pull request. Two are skipped there, the browser walkthrough and one network check, because those machines lack what they need |
| Browser walkthrough of the workspace | Passed |
| amd64 image, locked down with no network | 5 of 5 file kinds, 0.3 to 1.4 s each |
| arm64 image, same | 5 of 5 file kinds, emulated and on a real Arm machine at GitHub |
| Whole stack over HTTPS: clean, approve, restore | Passed for xlsx, docx to pdf, pdf to docx |
| Backup, wipe, restore into an empty store | Passed with the documented commands. 19 records |
| Change of vault key | Passed, and the stack still worked after |
| 5 people, 3 files each, at once | All 15 passed in 18 s |
| File reader killed during use | The request failed with an error, nothing was released, and it worked again after restart |
| Containers trying to reach the internet | Refused from service, reader and model |
| K3s 1.31 on amd64 | Round trip passed, also after the service pod was replaced. Network rules held |
| Known holes in packages | 1, see below |

K3s ran inside a container, with one low-level workaround that belongs to that test machine. After that run the model manifest got a read-only model folder. That small change and the one-off model download job have not run on K3s.

### The rows of the acceptance matrix

| | Where it is tested |
|---|---|
| 1. No labelled value released | `tests/core/test_corpus.py`, `tests/core/test_second_review.py` |
| 2. Nothing leaves unapproved, digest changes void it | `tests/core/test_engine.py`, `tests/security/test_sec_desktop.py` |
| 3. Network stays inside | `tests/security/`, and the running stack |
| 4. Vault, wrong key, tampering, expiry, recovery | `tests/security/`, `tests/service/`, `tests/core/test_engine.py` |
| 5. Namesakes, families, conflicting IDs | `tests/core/test_engine.py`, `tests/core/test_second_review.py` |
| 6. Hidden parts of Word, Excel and PDF | `tests/core/test_hidden_layers.py` |
| 7. Google | **Partly.** Exported files work. There is no direct Google connection |
| 8. Damaged and hostile AI answers | `tests/core/test_engine.py`, `tests/test_second_review_desktop.py` |
| 9. Cleanup, cancel, restart, manifests | `tests/core/test_engine.py`, `tests/service/` |
| 10. Full suite, clean install, model benchmark | This page and `.github/workflows/ci.yml` |

### Benchmark

Twelve small made-up files with 60 values to hide and 20 to leave alone. Run it yourself with `python -m benchmarks.run`. **It compares versions. It does not predict what a real file would lose**, and I tuned the rules after seeing misses on these same files.

| | Rules only, no model | With llama3.2 (3B), no GPU |
|---|---|---|
| Hidden values found on the first pass | 60 of 60 | 60 of 60 |
| Ordinary values masked by mistake | 0 of 20 | 4 of 20 |
| Same-name rows joined correctly | 3 of 3, no wrong joins | 3 of 3, no wrong joins |
| Time per small file | under 1 s | 8 to 61 s |
| Big sheet | 5,000 rows read in 1.8 s, written and checked in 14.6 s | 20 rows read in 7.7 min |
| Memory of the app at most | 165 MB | 78 MB |

The small model hides more than it should, and you can undo that in the review. It also repeats itself on some pages, and without a GPU that costs minutes. The app cuts such answers off. **Run this on the Spark with the model you mean to use before real files.**

## Tests that changed on purpose

Existing tests were kept unless the roadmap reverses what they said. None was skipped or removed to get a pass.

- `test_endpoints`, `test_community*`: plain http to another machine is now refused, and Family Graph tests sign in with the launch link.
- `test_server`, `test_restore_api`: requests need the launch link, keys are encrypted, GitHub push is absent.
- `test_scrubber_verifier`: findings that were warnings now hold the file.
- `test_restorer`, `test_ids`: keys are encrypted, files on disk get random names, and the check became stricter. Where a test meant "no known value is left", it now says exactly that instead of "passed".
- `test_llm`: the stand-in model server answers the "does this model run here" question.

## Open security item

`pillow` 13.0.0 has CVE-2026-137940, a crash in its `ImageMath` part. There is no fixed version yet. We never call that part. I did not hide the warning, so the `known-vulnerabilities` check on the pull request **will be red until pillow publishes a fix**. You decide whether to accept that for now.

One smaller limit: someone on your network who is not signed in can send a large upload that takes up temporary space until it is refused. The size is capped and the space is separate from your data.

## Independent reviews

Two reviewers who had not written the code tried to break it. The first looked at the server and storage (14 findings), the second at reading, identity and restore (17, four of them critical). The worst ones:

- A form with titles down the side released its values.
- A table the AI had sorted got other people's birth dates and passwords back.
- People with one name were joined without a question.
- The Mac app let an RTF file's author name through.

Each fix has a test: `tests/service/test_review_findings.py`, `tests/core/test_second_review.py`, `tests/test_second_review_desktop.py`. Nobody has reviewed the fixes themselves yet.

## Not built

- Direct Google Docs and Sheets connection. Download as xlsx or docx first.
- Email files, zip files and HEIC pictures.
- Single sign-on, and an adapter for Chamberlain.
- More than one server at a time.
- Outside analysis against a real provider. Tested with a stand-in only.
- Handwriting. Such pages are flagged for a person.

## Known limits

- A rare name in plain text can be missed. The model helps, the final check helps, and a person reading the page is still the last safeguard.
- A father and son with the same name, address and phone, and no "Jr.", can be joined.
- Pictures, layout, comments and formulas do not carry over. The review lists what was left out.
- Everyday words that are also names (Grace, Will, May) are asked about, not masked, when they stand alone.

## Moving from version 1

1. Copy the `keys` folder somewhere safe.
2. Install and start as below.
3. If Family Graph or a model is on another machine, change its address to https.
4. On UNANONYMIZE, let the app encrypt the old keys. Restore one file to test.
5. Delete the plain backups the app kept, and your own copy.

To go back, check out the old version. It reads the old plain keys, not the encrypted ones, so do this before step 5.

## Install and run on a Mac

These assume you merged the pull request.

```bash
cd ~/doc-anonymizer && git checkout main && git pull
```

```bash
cd ~/doc-anonymizer && python3 -m venv .venv
```

```bash
cd ~/doc-anonymizer && .venv/bin/pip install --require-hashes -r requirements/desktop.lock
```

```bash
cd ~/doc-anonymizer && .venv/bin/python run.py --open
```

## Deploy on the Spark

Every command, in order, is in [docs/DEPLOY.md](docs/DEPLOY.md). Start with steps 1 and 7 on made-up files, and send me what they print.

## Before real files

- [ ] You approve the go-live
- [ ] The image test and the smoke test pass on the real server with the real model
- [ ] The benchmark is run there, and someone reads the misses
- [ ] A security person who did not build it has looked
- [ ] The pillow item is fixed or accepted
- [ ] A backup was restored once, and the vault key is stored apart from it
