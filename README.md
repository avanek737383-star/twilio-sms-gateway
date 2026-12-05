# twilio-sms-gateway

Private backup of the live SMS/voice gateway that runs on the home server
(NUC, `/root/myserver`). It powers the Twilio SMS AI line, the portfolio
site's chat/voice endpoints, and the daily digest pipeline.

## Files

- `sms_gateway.py` and the `sms_*.py` modules — the SMS pipeline (evidence,
  search, weather, media, updates/digest, personality, conversions)
- `servingcall.py` — the portfolio site chat/voice serving layer
- `portfolio_guardrails.py`, `ip_redaction.py`, `run_redacted.py`,
  `sanitize_existing_logs.py` — safety/redaction helpers
- `voice_training.py`, `configure_twilio.py` — training-status and Twilio
  setup utilities (interactive; credentials are prompted for, never embedded)
- `test_*.py`, `verify_*.py` — the test and verification suites
- `run-*.sh`, `*.initd` — service launchers (OpenRC)
- `start_ai.sh` — the legacy all-in-one launcher (uvicorn + ngrok +
  Tailscale Funnel), included in sanitized form: the API key the original
  embeds inline is replaced with the placeholder
  `<insert_your_api_key_Here>`. The live file on the server is unchanged.
- `requirements-*.txt` — Python dependencies for the evidence/MMS extras

## NOT in this repo (by design)

- `phone-config.json` (and its `.bak` copies) — live configuration holding
  the Twilio credentials; the code reads it at runtime. It lives only on
  the server.
- `SMS_OPERATIONS.md`, `PORTFOLIO_AI_OPERATIONS.md` — internal operations
  manuals with live operational detail; kept on the server only.
- All `*.bak-*` / `*.pre-*` backups, all stage directories, logs
  (`gateway.log`, `uvicorn.log`, …), live state JSON
  (`portfolio_answers.json`, `training-status.json`, telemetry), the
  `venv`, and `__pycache__`.

## Audit note

Every file in this snapshot was scanned line-by-line for embedded
credential values before pushing (Dec 5, 2026): none were found in the
pushed set — credentials are read from `phone-config.json` or prompted
for interactively. Production code on the server remains the source of
truth; this repo is a safety copy, not a deploy source.
