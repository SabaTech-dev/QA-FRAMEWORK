# TODO — Deuda técnica de dependencias

> Actualizado 2027-01-01 (triaje card 0da962f1; estado original 2026-10-15). La mayoría de la deuda
> de esta lista quedó resuelta en diciembre de 2026 (ver `CHANGELOG.md`, parches Dependabot P0–P2).

## Resueltas (dic-2026)
- ✅ **vitest 0.34.6 → 3.2.6** (critical #84) + `@vitest/coverage-v8` 3.2.6.
- ✅ **tinypool → 2.1.2** (critical #180/#181) vía lockfile overrides.
- ✅ **vite 5.4.21 → 6.4.4** (high #93 / medium #94 / #40).
- ✅ **python-jose → PyJWT** (P0 CVE-2026-85394); alerts pip de jose/nltk/starlette/ecdsa cerradas.
- ✅ **pytest 9**: requirements en 9.x (core `9.0.3`, dashboard `9.1.1`, dev pin `9.2.0`) — deuda de migración a majors de pytest cerrada.

## Pendientes (watch)
- **esbuild ≤ 0.24.2** (medium, alerta #34): sin fix publicado; dev/build-only. Subir junto a la próxima major de vite si aplica.
- **undici**: parcheado a 7.30.1; vigilar nuevas advisories (quedaron 1 medium abierta al patched).

## Nota
dotenv/brace-expansion/source-map-js quedaron parcheados en PR #284 (merged). Las alerts pip de python-jose/nltk/starlette/ecdsa ya no existen en requirements.txt de main.
