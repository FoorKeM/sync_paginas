# Estado del proyecto

Bitácora compartida entre Codex y Claude Code. Se lee al bajar la última versión y se actualiza al terminar cada cambio (ver `AGENTS.md`).

## Versión actual

- **Código en `master`:** v1.9.81 (`version.py`)
- **Último release publicado:** v1.9.81 — 2026-11-26 (los otros PC se actualizan a esta)
- **Release en borrador:** v1.9.77 (revertido el 2026-11-20; no publicar)

## En curso

Nada en curso.

## Pendientes y observaciones

Detectados al revisar el proyecto; ninguno está decidido todavía.

- `menu.py` (aviso de apagado rechazado en `modo_automatico`): el texto aparece con caracteres corruptos (`âš ï¸`).
- `README.md` desactualizado: no menciona Telegram, stock negativo, bandeja ni autoactualizador, y dice que `credenciales.py` no está en el repo (sí está; lo excluido es `credenciales.json`).
- `menu.py` tiene unas 2.265 líneas y mezcla interfaz, orquestación, programación, bandeja, bot y actualización.
- En `portable/MercadohouseSync/` (local, fuera de git) se acumulan ejecutables viejos `MHSync_V1.9.x.exe`.

## Historial reciente

Lo más nuevo arriba. Una línea por cambio: fecha, versión, agente y qué cambió.

- 2026-12-01 — sin versión — Claude — Se crean `ESTADO.md` y las reglas de trabajo alternado en `AGENTS.md`.
- 2026-11-26 — v1.9.81 — Ajuste de stock negativo sin informe Excel; espera de guardado de 10 min; Telegram distingue éxito confirmado de resultado incierto.
- 2026-11-26 — v1.9.80 — Confirmación de stock por Telegram con un único resumen (sucursal, cantidad, omitidos).
- 2026-11-26 — v1.9.79 — Ajuste de stock negativo desde Telegram.
- 2026-11-20 — v1.9.77 revertida — Reintento de sincronización sin reenviar claves (deshecho).
- 2026-11-20 — v1.9.76 — Acceso a Tivendo por portal.defontana.com; abre POS o ERP desde el panel.
- 2026-11-16 — v1.9.75 — Comando /menu permanente en Telegram.
