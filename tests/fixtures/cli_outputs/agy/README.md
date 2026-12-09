# agy fixtures

- `success.json`: REAL output of `agy 1.5.25 -p ... --output-format json --json-schema <schema> --effort low --mode plan --sandbox`
  recorded 2026-12-09 (conversation id replaced by a placeholder). Note `structured_output`, `status: SUCCESS`, `usage`.
- Everything else here is SYNTHETIC (hand-written): `success_response_only.json`, `success_object.json`,
  `bad_schema.json` and the `error_*.stderr.txt` files. Error output has not been recorded.
