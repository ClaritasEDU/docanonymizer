# Quick start on a Mac

This puts the app on your own computer. Nothing you open in it leaves the machine.

## What you need

- Python 3.11 or newer
- A model that runs on your Mac. [Ollama](https://ollama.com) is the easy one.
- Optional: LibreOffice for older Office files, Tesseract for scans

```bash
brew install ollama tesseract
```

```bash
brew install --cask libreoffice
```

```bash
ollama pull llama3.1:8b
```

Use a model whose files are on your computer. Names that end in `cloud` run on someone else's server, and the app refuses them.

## Install

Every package is pinned to an exact, checked file.

```bash
cd ~/doc-anonymizer && python3 -m venv .venv
```

```bash
cd ~/doc-anonymizer && .venv/bin/pip install --require-hashes -r requirements/desktop.lock
```

## Run

```bash
cd ~/doc-anonymizer && .venv/bin/python run.py --open
```

Your browser opens the app through a link that works for this launch only. Typing `http://localhost:5000` on its own shows a page that says to use the link. It is also printed in the terminal.

## First file

Open the WORKSPACE tab.

1. Start a case. A case is a set of files that belong together. The same person gets the same code in all of them, and nowhere else.
2. Pick what kind of material it is. That choice sets the rules, for example whether a birth date becomes a year.
3. Drop a file in.
4. Answer the questions about who is who. Two people can share a name. When you are not sure, leave it open and each one gets a code of their own.
5. Read the page beside its cleaned copy. Mask anything that was missed.
6. Press the check. It opens the finished file again and looks for anything left.
7. Approve, then download or copy.

When the AI answers, open RESTORE in the same case and paste its answer or drop its file. Codes that cannot be matched are listed and left alone.

The ANONYMIZE and UNANONYMIZE tabs from version 1 are still there. They suit one file at a time, and rosters that use Family Graph.

## Coming from version 1

Your old keys still work. They were plain files, and new ones are encrypted.

1. Update the code, then run the install line above again.
2. Start the app with the new link.
3. On the UNANONYMIZE tab the app offers to encrypt the old keys. It keeps a plain backup of each until you delete them there.
4. Test one restore first, then delete the backups.

The key that opens them is in your Mac's Keychain. To move a single key to another computer, export it from the app with a passphrase. Copying the encrypted file by itself will not work.

Two things changed that you may notice. A model or Family Graph on another machine must use `https`. And GitHub push is gone from the normal app.

## If something goes wrong

```bash
cd ~/doc-anonymizer && .venv/bin/python -m docanon.cli doctor
```

The log is `~/doc-anonymizer/anonymizer.log`. It has times, counts and error names, never text from your files, so it is safe to paste into Claude Code.
