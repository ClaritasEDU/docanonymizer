# Decisions

Short records of choices that shape the code. Newest last.

**1. One Python core, not three versions.** (2026-12-24) The desktop app, the service and embedding share `docanon`. The browser-only edition in `web/` is older, matches patterns only, and is not approved for sensitive files.

**2. Write a new file, never clean the old one.** Unknown parts of an Office file are a place to hide things. We read what we understand, write that into a new file, and list what was left out. The cost is layout. The desktop app's older formatted Word and Excel path now builds its files the same way.

**3. Tokens carry 128 random bits and mean something only inside one case.** `[PERSON_` plus 32 hex characters. They are random, not computed from the name, so nobody can test guesses against them. The desktop ANONYMIZE tab keeps its 12-character codes and ledger so that existing keys and habits still work. Both restore.

**4. A name never joins two people.** Records join on an ID from the same issuer, or on independent evidence with nothing against it. A shared phone or address alone is not enough, because families share them. The rest is a question for a person, and "I do not know" is a valid answer that keeps them apart.

**5. The final check does not trust the first one.** It opens the finished file again, reads it with the normal reader, and looks for known values, new findings and half-replaced words. States are BLOCKED, REVIEW REQUIRED and READY FOR APPROVED AI. We never say "anonymous".

**6. Approval is for bytes.** The digest shown is the digest downloaded, handed off or sent.

**7. The service is one process.** Locks, sessions and jobs live in memory. That is simple and right for one server and a school-sized team. A restart signs people out and marks running jobs as interrupted. Nothing half-done is released.

**8. Files are read somewhere else.** On the server that is a container with no network. Elsewhere it is a child process with limits. On Linux it also drops its network when the system allows it. macOS has no simple equivalent, so there the limit is process separation, and Docker gives the stronger form.

**9. The vault key lives apart from the data.** Keychain on a Mac, a mounted secret on a server. The service refuses to start if the key file is inside the data folder. The tradeoff is that a server that restarts unattended has its key available to root.

**10. No outside AI in this app by default.** A separate container can send approved files when an administrator sets it up and records who reviewed the provider's terms. It has no key and checks the signature itself.

**11. Family Graph is evidence, not a dependency.** The library can ask it, read only, whether two people are known to be different. The desktop roster feature that writes community ids stays, with its frozen-resend rules, and now needs https on the network.

**12. Token counting by character.** `tiktoken` downloaded its tables from the internet on first use. An estimate is enough for splitting text.

**13. A local address is not proof of a local model.** Ollama can forward "cloud" models. Both apps ask what a model is before sending any text, and refuse one that runs elsewhere.
