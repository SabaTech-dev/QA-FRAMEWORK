# reports/qa — persistencia por run y detección de flaky

- Cada run persiste `<fecha>-<card>.json` (fecha = UTC `YYYY-MM-DDTHHMMSS`; hora evita sobreescribir runs del mismo día/card).
- Schema: `{ date, card, commit, engine, results:[{id, outcome, duration}] }`; id = `classname::name`, outcome ∈ passed/failed/error/skipped.
- Ejecutar con persistencia: `scripts/qa-run-with-persist.sh <card-id> [pytest args...]`, o `QA_CARD=<card> ./run_reporting_tests.sh`.
- Flaky (30 días, mismo commit): `scripts/qa-flaky-scan.sh` (`--json` maquina, `--handoff` sección markdown para el handoff de Alfred Review).
- El stack invisible (invisible-playwright 0.7.2 / invisible-core 20.15.0 / playwright 1.60.0) queda intacto: esta persistencia solo consume junit de pytest.
