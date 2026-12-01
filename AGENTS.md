# Review lessons

- When adding fields to a persisted dedupe key, normalize them before checking for duplicates and keep the old key when the new fields are absent.
- When tightening a payload used by saved routines, test their real payloads without fixture defaults and document the pre-switch steps for existing installations.
