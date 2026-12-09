# Phase B live acceptance register

Recorded 2026-12-09. Status is **pending** unless evidence below explicitly says otherwise.
The reviewed source is `d6d0043`. Its 405 passing offline tests and cleared code review do
not substitute for live acceptance. The user's closeout/M3-preparation go does not authorize
these live actions.

| Check | Current evidence and status | Evidence required to pass | Authorization/consent |
|---|---|---|---|
| Qwen4 on the Mac | Pending. Earlier B1 evidence served Qwen3.5-9B; the Qwen4 profile was refused by the memory guard on the reported 36 GB machine. | Actual Qwen4 model ID on 127.0.0.1:8000, valid strict-schema call, measured headroom and reasoning mapping. Never bypass the guard; use suitable hardware or explicitly defer this criterion. | Authorize a live run. Any missing weights need separate consent showing their estimated size. |
| CUDA/vLLM | Pending; mocked tests and command construction are evidence only for the offline path. | Supported Linux/Nvidia hardware, verified installed flags, startup/health/schema/reasoning checks and captured results. | Approve required tool installation, image pulls and weight downloads with sizes before starting. |
| llama.cpp | Pending; binary/runtime flags and serving have not been verified live. | Installed binary version/help, startup, health and schema/reasoning checks on a supported machine. | Approve any missing-tool installation or model download, then authorize the run. |
| Cloud adapter smoke | Pending for this final source. Earlier Claude/Codex/agy recordings are historical parser evidence. | Scratch-repo schema, auth, read-only/write and supported resume checks for each installed CLI, with version, invocation, outcome and actual/unknown cost recorded. | Explicit paid/account-backed-call consent for the chosen batch. Show the model and estimate/cap; Codex/Google lack a native USD cap. |
| Qwen Code/built-in local smoke | Pending for the final source. Qwen fixtures are synthetic. | Live local headless result and schema; read-only/write behavior and supported session behavior in a scratch repo. | Authorize the live batch. Cached local inference has no provider token fee; server activation or downloads are not implicitly authorized. |
| Missing real fixtures | Pending: Codex error, Qwen output, Gemini output and agy error cases. | Redacted real recordings, CLI versions/commands/outcomes/costs, provenance and offline parser tests. Synthetic fixtures remain labeled synthetic. | Approve actual invocations that may consume tokens. Approve missing Gemini installation and paid API use separately. |
| Persistent launchd/systemd services | Pending; rendering tests do not prove service installation/startup/removal. | Approved machine-specific installation, startup, status, shutdown and uninstall evidence. Automatic weights must already be cached. | Separate authorization to change persistent services; installation/download consent if needed. |

For every live run, record the date, exact code/CLI/model versions, machine, approved scope,
command, exit/result, redacted evidence path, measured or unknown cost and cleanup. A failed,
skipped, hardware-blocked or unperformed check is not a pass. A deferral must remain explicitly
labeled as a deferral. Do not use a blanket `--yes` without approval for the exact batch.

The M3 five-task live demonstration is a future milestone check, not Phase B evidence. It
also needs separate authorization; fake-adapter integration tests do not count as that demo.
