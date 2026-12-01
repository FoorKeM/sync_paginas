# Entrega del programa

Cuando se cambie código de MercadohouseSync, ejecutar las pruebas y generar `MHSync.exe` con `MercadohouseSync.spec`. Dejarlo listo para abrir y dar al usuario su ruta exacta. La versión va en `version.py` y dentro del menú, no en el nombre del archivo. El punto de entrada es `menu.py`; `utils.py` y los módulos `sync_*.py` no se abren directamente para probar el programa completo.

No publicar una versión en GitHub ni reemplazar el ejecutable estable sin que el usuario lo pida.

# Trabajo alternado entre agentes

El usuario trabaja este proyecto alternando entre Codex y Claude Code. GitHub (`FoorKeM/sync_paginas`, rama `master`) es la fuente común entre ambos.

1. **Al empezar** (cuando el usuario pida bajar la última versión, o antes de cualquier cambio): ejecutar `git fetch` y revisar `git status`. Si hay cambios locales sin commitear, avisar al usuario y no descartarlos: pueden ser trabajo del otro agente sin subir. Luego ejecutar `git pull --ff-only` en `master` y confirmar la versión de `version.py` frente al último release.
2. **Ponerse al día:** leer `ESTADO.md` y `git log --oneline -15`, y revisar con `git show --stat` los commits que no figuran en el historial de `ESTADO.md`. Antes de trabajar, decirle al usuario en pocas líneas en qué va el proyecto: versión del código y del último release, lo último que se hizo y quién lo hizo, qué quedó en curso y qué está pendiente.
3. **Al terminar cada cambio:** actualizar `ESTADO.md` en el mismo commit: versión, una línea nueva en "Historial reciente" (fecha, versión, agente y qué cambió), lo que quede en "En curso" y los pendientes resueltos o nuevos. Si se publicó un release, actualizar también "Último release publicado". Luego hacer commit y push a `master` en GitHub, para que el otro agente parta desde ahí. Los mensajes siguen el formato `fix:`/`feat:` + descripción + versión (por ejemplo `fix: ... v1.9.82`).
4. **Si se deja algo a medias:** subirlo igual, describirlo en "En curso" de `ESTADO.md` (qué falta, qué archivos toca y si el exe está generado o probado) y no publicar release.

Subir código no actualiza los otros PC; eso solo ocurre al publicar un release, y se hace únicamente cuando el usuario lo pide. Un release es un tag `vX.Y.Z` sobre `master`, con título `MHSync vX.Y.Z`, una nota breve en español y un único asset `MHSync.exe` (el `dist/MercadohouseSync.exe` generado con el spec).
