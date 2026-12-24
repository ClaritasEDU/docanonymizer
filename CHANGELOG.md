# Changelog

## 2.0.0 - 2026-12-24

One core, three ways to run it: on a Mac, on your own server, or inside another product.

### Added
- **Workspace.** Cases with several files, who-is-who questions, the original beside the cleaned copy, a final check, approval, restore.
- **Who is who.** Same-name people are told apart by IDs, birth dates, contact details and relatives. Anything unclear is a question.
- **Server.** Accounts and roles, an API at `/v1`, HTTPS, encrypted storage, backup, restore, key change. Docker Compose and K3s files for arm64 and amd64.
- **Library and API** for other products, with a sample host app and a sample receiver. Everything optional and off by default.
- **More files.** PDF as output, scans and pictures through local text recognition, slides, older Office files.
- **Analysis.** Sums, averages and comparisons done by code on approved files, and questions to the local model with sources.
- **Outside analysis.** Off by default, approved files only, in a container of its own.
- Exact package lists with checksums, automatic checks on every pull request, a benchmark.

### Changed, and you may notice
- The desktop app opens through the link it prints at start.
- A model or Family Graph on another machine must use **https**. A plain `http://[box-ip]` address that worked before is refused.
- New keys are encrypted. Old ones still open, and the app offers to convert them.
- The final check can hold a file until each finding is masked or explained. Before, some were only warnings.
- Files come out rebuilt from what was read, so hidden parts cannot ride along. Formulas become their values.
- Models that run in a cloud are refused, even through a local program.
- `tiktoken` is gone. It downloaded a file on first use.

### Removed from normal use
- GitHub push. It is a development switch for made-up files now.

### Fixed
- 31 findings from two independent reviews, each with a test. The serious ones: forms with titles down the side kept their values, a sorted table could get another person's birth date back, a masked name could leave its other half, and a damaged case file could smuggle in an approval.

### Before
Versions before 2.0.0 are described in `session_notes.md`.
