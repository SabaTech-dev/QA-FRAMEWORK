# No-Unicode-Normalization (F-6, card d77bc90f item h)

**Estado:** documentacion de diseno — el stack NO normaliza Unicode (NFC/NFD) en ningun punto del pipeline.

## Alcance

- Inputs de API (JSON bodies): se almacenan tal cual llegan, sin normalizacion NFC/NFD.
- Almacenamiento (Postgres/SQLite/Redis): sin normalizacion en escritura ni lectura.
- Comparaciones de strings (busquedas, dedup, matching): byte-wise/sensible a la forma.
- El frontend React renderiza tal cual (los navegadores visualizan ambas formas igual).

## Consecuencias practicas

1. **Duplicados visuales no detectados:** "Jose" en NFC (U+00E9) y NFD (U+0065 U+0301) son
   strings distintos - las busquedas exactas y los unique constraints NO los igualan.
2. **Busquedas substring:** un needle NFC no matchea un haystack NFD y viceversa.
3. **Longitudes:** las validaciones por longitud cuentan codepoints distintos entre formas.
4. **Indices:** los indices b-tree de Postgres ordenan por byte (collation), no por forma.

## Por que NO normalizar (decision conservadora, F-6)

- Normalizar silenciosamente los inputs muta datos de usuario (perdida reversible solo parcial).
- Los nombres propios y textos de usuario pueden requerir la forma original (NFD en
  ciertos alfabetos, combinaciones intencionales).
- El riesgo actual es de UX en busquedas, no de seguridad ni integridad.

## Si se necesita normalizar en el futuro (no implementado)

- Punto unico recomendado: normalizar a NFC en el borde de entrada (pydantic validator
  con unicodedata.normalize NFC) + indices Postgres con collation unicode-nfc.
- NUNCA normalizar retroactivamente sin migracion planificada (los hashes/ids existentes
  quedan inconsistentes con los re-embed).

---
*F-6 del triage de follow-ups menores QA-FW (card d77bc90f, origen fbe1e86d item 4/29-ago).*
