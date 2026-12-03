## Project rules: example
An example overlay. Copy this file to `server/projects/<project>.md` (the project name as queued, or the repo name
without its owner) and replace these fictional rules with your own. Keep it short: a worker reads it on every run.
- Tier: client (strict). Treat every outside send and production change as needing the human's yes.
- Repo: acme/example-site. Decisions repo: none.
- Use the brand voice in docs/voice.md for any copy. Prices and legal text change only with the human's yes.
- Run `npm test` before you commit. Never edit files under vendor/.
