# Estado del proyecto

Bitácora compartida entre Codex y Claude Code. Se lee al bajar la última versión y se actualiza al terminar cada cambio (ver `AGENTS.md`).

## Versión actual

- **Código en `master`:** v1.9.88 (`version.py`), sin publicar
- **Último release publicado:** v1.9.87 — 2026-12-31 (los otros PC se actualizan a esta)
- **Release en borrador:** v1.9.77 (revertido el 2026-11-20; no publicar)

## Nombres de sucursales

**Libertador y Las Compañías son la misma sucursal** (Los Libertadores 1476). `LIBERTADOR` es solo la clave interna de `config.py`; al usuario se le dice siempre «Las Compañías». Las balanzas de Fiambrería y Carnicería son de ahí. Las otras sucursales son La Cantera 3055 y Balmaceda 599.

## En curso

**Balanzas con el Excel de Tivendo y nombres en los avisos, v1.9.88 — programado, sin publicar (pedido por el usuario el 2026-12-31).**

- El Excel trae el código de Tivendo (`A021742`) y la balanza usa el «Código barra interno» del listado de artículos (`00524`): antes el paso final no reconocía ninguno. `catalogo.py` guarda nombre y código corto en `%LOCALAPPDATA%\MercadohouseSync\catalogo.json` cada vez que se sincronizan artículos o packs.
- Eso también devuelve los nombres a los avisos: desde v1.9.82 los listados bajados se borran al terminar y salía «Nombre no disponible». En un PC sin catálogo aparecen después de la primera sincronización.
- Solo se usa el código interno de cinco números y no repetido. Un artículo que no está en el listado se avisa. Sigue igual: solo la sucursal Las Compañías, y lo dudoso (cambio de más de 30 %, producto en las dos balanzas) queda para «Revisar balanza».
- Probado con el Excel real del usuario y `consultar` real, sin cambiar nada. **Falta:** un ciclo real con Excel o programado que cambie un precio de balanza. Candidato: `portable/candidato_v1.9.88/MHSync.exe` (solo en el PC donde se generó).

**PLU nuevos por Telegram, v1.9.87 — hecho y publicado (2026-12-31).** El usuario lo probó en el PC dedicado y dijo que funcionó bien.

- Botón «Ingresar PLU nuevo»: se mandan los `.txt` de la página de PLUS («fiambreria letra M1.txt»), el bot los revisa juntos, muestra PLU, nombre, precio y si reemplaza a otro, y al confirmar se cargan en la balanza. Archivos: `balanza.py`, `telegram_bot.py`, `menu.py`. Sin reintento automático.
- Usa las órdenes `consultar_plus` y `cargar_plus`, con formato definitivo en `ORDENES.md`; el `Cargar en LabelNet.exe` del 31-12-2026 12:32 ya las tiene. `consultar_plus` probado con el programa real y tres archivos del usuario. No consta si ya se probó con un PLU nuevo, con varios archivos o en Carnicería. Nunca usar `cargar_plus` real en pruebas.

**Precios en las balanzas, v1.9.86 — hecho y probado con un cambio real desde Telegram (2026-12-31).** Publicado el 2026-12-31 a pedido del usuario.

- `balanza.py` llama a `Cargar en LabelNet.exe` (proyecto CARTELES) según su acuerdo: `C:\proyectos\CARTELES\cargar-labelnet\respaldo\fuente\ORDENES.md`. Si no está ahí, mira junto a `MHSync.exe` y si no lo busca solo en el PC (hasta 15 s; el usuario lo tiene en el Escritorio del PC dedicado). Otra ruta: `%LOCALAPPDATA%\MercadohouseSync\balanza.json` con `{"programa": "..."}`.
- Telegram: botón «Cambiar precio balanza» (Tivendo y balanza, con confirmación). Ciclo completo con Excel y programado: al final cambian solo la balanza con los precios que Tivendo aceptó; lo dudoso queda para el botón «Revisar balanza» (24 horas). «Subir precios (Excel)» no toca balanzas.
- Un problema de balanza no marca como fallida la subida, pero impide el apagado. Otra sucursal o PC sin el programa: se avisa y no impide el apagado.
- Un resultado incierto nunca se repite solo: hay que imprimir una etiqueta.
- Probado: programa falso (`tests/programa_balanza_falso.py`) y `consultar` con el programa real, también desde un .exe. El usuario hizo un cambio real desde el PC dedicado en Carnicería (SM120, `00493`): LabelNet mostró «OK.», pero el programa de balanzas lo devolvió como `incierto`; la etiqueta salió con el precio nuevo, así que sí llegó. **Falta:** probar Fiambrería (SM101) y el ciclo con Excel o programado con balanzas reales. El proyecto CARTELES ya corrigió que no reconociera la confirmación (ahora relee la balanza); falta copiar ese `.exe` al PC dedicado y probarlo. Nunca usar `cambiar` real en pruebas.
- Candidato: `portable/candidato_v1.9.86/MHSync.exe` (solo en el PC donde se generó).
- A la hora programada Windows debe tener la sesión abierta y sin bloquear.

Optimización y limpieza por etapas (pedida por el usuario el 2026-12-29).

- **Etapa 1, v1.9.82 — hecha y publicada en v1.9.84.** El usuario probó con cuentas reales «Sync todo» (62,9 s, tres cargas confirmadas) y «Sync Precios» (42,0 s). Falta probar con cuentas reales el ciclo completo (también lo usan los cambios programados), Upload Precios y Stock Negativo. `sesion_sync.py` hace un solo acceso a cada sistema para todas las fuentes. Artículos/packs (POS) y precios (ERP) se descargan a la vez; las cargas a Mercadohouse van de a una y en orden, porque los artículos deben existir antes que sus packs y precios.
  - Pruebas: 165 automáticas y `python tests/navegador_simulado.py` (navegador real con páginas simuladas, sin red ni claves).
  - Referencia anterior: la suma de medianas de artículos, packs y precios por separado era de unos 127 s (registros desde el 12-11-2026).
- **Etapa 2, v1.9.83 — hecha.** Código sin uso borrado con aprobación del usuario. Falta decidir sobre los archivos viejos de este PC (`portable/`, `build/` y los Excel de `downloads`): no borrar sin preguntar.
- **Mejoras de velocidad aplazadas por el usuario (2026-12-29):** pedir la lista de precios antes de abrir Punto de Ventas, dejar Mercadohouse en Importadores mientras baja, y leer más rápido el XLS de precios (unos 3 s). No hacerlas sin que las pida.
- **Etapa 3 — pendiente:** pasar Upload Precios y Stock Negativo a la sesión común; separar `menu.py`.

## Pendientes y observaciones

Detectados al revisar el proyecto; ninguno está decidido todavía.

- Edge abre `edge://downloads-hub/` al comenzar una descarga; no es un módulo cargando (ver `abrir_modulo_defontana`). Un clic en una pestaña que está detrás puede quedar esperando: usar `turno` y `traer_al_frente`.
- El Buscador de Códigos lee `config_sucursal.json` de MHSync: no mover ni renombrar ese archivo.
- `README.md` desactualizado: no menciona Telegram, stock negativo, bandeja ni autoactualizador, y dice que `credenciales.py` no está en el repo (sí está; lo excluido es `credenciales.json`).
- `menu.py` tiene unas 2.200 líneas y mezcla interfaz, orquestación, programación, bandeja, bot y actualización.
- En `portable/MercadohouseSync/` (local, fuera de git) se acumulan ejecutables viejos `MHSync_V1.9.x.exe`.

## Historial reciente

Lo más nuevo arriba. Una línea por cambio: fecha, versión, agente y qué cambió.

- 2026-12-31 — v1.9.88 — Claude — El ciclo reconoce los productos de balanza del Excel de Tivendo y vuelven los nombres a los avisos. Sin publicar.
- 2026-12-31 — v1.9.87 — Claude — **Publicada.** Ingresar PLU nuevos en la balanza mandando los archivos por Telegram.
- 2026-12-31 — v1.9.86 — Claude — **Publicada.** MHSync busca solo el programa de balanzas en el PC; si es una versión antigua, se avisa y no se abre.
- 2026-12-30 — v1.9.85 — Claude — Cambio de precios en las balanzas de Las Compañías: botón en Telegram con confirmación, y paso final del ciclo con Excel y del programado. Publicado en v1.9.86.
- 2026-12-29 — v1.9.84 — Claude — **Publicada.** Al abrir el menú se borra el `MHSync.exe` descargado que quedaba en `%TEMP%\MercadohouseSync` después de actualizar.
- 2026-12-29 — v1.9.83 — Claude — Se borra código sin uso: informe Excel de stock negativo, guardado de sesión del navegador (con su opción en Configuración) y dos funciones de `utils.py`. Al abrir se elimina el `browser_session.json` de versiones anteriores.
- 2026-12-29 — v1.9.82 — Claude — Sincronización con un solo acceso por sistema y descargas a la vez; los reintentos repiten solo la fuente que falló; el primer clic perdido del portal se repite a los 3 s en vez de 8 s; los Excel descargados se borran al terminar.
- 2026-12-01 — sin versión — Claude — Se crean `ESTADO.md` y las reglas de trabajo alternado en `AGENTS.md`.
- 2026-11-26 — v1.9.81 — Ajuste de stock negativo sin informe Excel; espera de guardado de 10 min; Telegram distingue éxito confirmado de resultado incierto.
- 2026-11-26 — v1.9.80 — Confirmación de stock por Telegram con un único resumen (sucursal, cantidad, omitidos).
- 2026-11-26 — v1.9.79 — Ajuste de stock negativo desde Telegram.
- 2026-11-20 — v1.9.77 revertida — Reintento de sincronización sin reenviar claves (deshecho).
- 2026-11-20 — v1.9.76 — Acceso a Tivendo por portal.defontana.com; abre POS o ERP desde el panel.
- 2026-11-16 — v1.9.75 — Comando /menu permanente en Telegram.
