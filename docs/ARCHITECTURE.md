# How DocAnonymizer is built, and what it protects against

## One core, three ways to run it

| Mode | Who it is for | What runs |
|---|---|---|
| Spark standalone | A team, from the browser, on the private network | `docanon.service` in containers |
| Embedded | A developer adding this to another product | `import docanon`, or the parser as its own container |
| Desktop | One person on one Mac | `app/` on 127.0.0.1 |

All three use the `docanon` package. No other product has to be installed, running or changed. Every connection to another product is off until an administrator turns it on.

```
 docanon/core        what a case is, finding, who is who, tokens, final check, release, restore
 docanon/formats     reading files, writing brand-new ones, conversion, text recognition, size limits
 docanon/security    encrypted storage, keys, the network guard, private files
 docanon/workers     reads untrusted files in a separate process or container
 docanon/service     sign-in, API, jobs, the workspace page
 docanon/connectors  optional: handoffs, outside analysis, Family Graph evidence
 app/                the desktop app, and its older 12-character key files
```

`docanon` itself imports no web server, opens no connection and creates no file. The host passes in storage, key, model and policy.

## Trust boundary

```
            private network                     |  this machine only
                                                |
  browser --TLS--> proxy --> service -----------+--> encrypted cases (volume)
                             |  |  |            |    vault key (separate secret)
                             |  |  +------------+--> model    no way out
                             |  +---------------+--> parser   no way out, no key, no store
                             |
                             +- - - - - - - - - - -> outbound (off by default)
                                approved bytes only        |
                                                           v
                                                      outside AI
```

What crosses each line:

1. **Browser to service.** Originals and restored text, over TLS, to a signed-in person who owns the case or was given it.
2. **Service to parser.** The raw file. The parser has no key, no other file and no network. Its answer is treated as untrusted and checked.
3. **Service to model.** Source text. The model must be on this machine or on an enrolled server with a verified certificate. "Cloud" models that a local server would pass on are refused.
4. **Approved bytes to anyone else.** Only through a release: a person approved exactly those bytes, by digest.
5. **The mapping never leaves.** The one exception is a whole case that its owner exports, sealed with a passphrase.

## Threats and answers

| Threat | Answer | Where it is tested |
|---|---|---|
| Something personal was missed | Rules, column headers, a local model, then a second independent check of the finished file. Anything open blocks or asks | `tests/core/test_corpus.py` |
| Something hidden in the file | Output is written from scratch, from content that was read. What was left out is listed | `tests/core`, `tests/regression` |
| Two people with one name become one | Names never join people. Evidence does, and a contradiction stops it. Otherwise a person decides | `tests/core/test_engine.py` |
| The file changes after approval | Approval is for one SHA-256 digest. A new decision takes the approval back | `tests/core`, `tests/service` |
| Someone guesses another person's case id | Ids are 128-bit random, and every call checks the owner anyway. The answer is "not found" | `tests/service/test_service.py` |
| A document attacks the reader | Separate process or container, size and time limits, no macros, no network | `tests/embedded`, `deploy/tests` |
| A document gives the AI instructions | Its text is data. Model answers count only when the words are really there | `tests/core` |
| An AI answer attacks on the way back | Shown as text. Formulas are neutralized. Unknown codes are listed, never guessed | `tests/core`, `tests/ui` |
| The disk or a backup is stolen | AES-256-GCM, one data key per record, and the vault key is kept somewhere else | `tests/service`, `tests/core` |
| Logs or errors say too much | Codes, counts and times only. Tests look for planted names | `tests/security`, `tests/service` |

## What it does not promise

- **This is pseudonymization, not anonymization.** Facts that remain, such as a rare job title and a date, can still point to a person. Read the file before you share it.
- It does not find every name. No tool does. A rare name in plain prose needs the local model, and then your eyes.
- It does not read handwriting reliably. Such pages are flagged for a manual look.
- An administrator of the server, or anyone who controls the host program in embedded mode, can reach the memory of the process.
- Deleting removes the keys and the records. On an SSD, nobody can promise that old blocks are physically gone.
- It does not certify compliance with any law.

## Not built, on purpose

- A gateway that other products must pass through, a shared database, or a shared account system.
- Automatic fallback to an outside AI, ever.
- Writing back to Google, Family Graph or any other source.
- Keeping the original layout pixel for pixel. A safe new file matters more.
