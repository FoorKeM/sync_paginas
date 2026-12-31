"""
Catálogo local de Tivendo: el nombre de cada artículo y pack.

Los listados que baja la sincronización se borran al terminar. Aquí quedan los
nombres, que usan las vistas previas y los avisos de cambio de precios.
"""

import json
import os
import re
import unicodedata
from pathlib import Path

ARCHIVO = "catalogo.json"


def normalizar_encabezado(texto) -> str:
    """Quita tildes y espacios para comparar sin depender de la codificación exacta."""
    sin_tildes = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Z0-9]", "", sin_tildes.upper())


def leer_listado(archivo: Path) -> dict[str, dict[str, str]]:
    """{código: {"nombre": ...}} de un listado de artículos o packs."""
    from openpyxl import load_workbook

    productos: dict[str, dict[str, str]] = {}
    libro = load_workbook(archivo, read_only=True, data_only=True)
    try:
        filas = libro.active.iter_rows(values_only=True)
        for fila in filas:
            encabezados = [normalizar_encabezado(valor) for valor in fila]
            # «CDIGO»: algunos listados traen la tilde dañada.
            codigo = next((i for i, v in enumerate(encabezados) if v in ("CODIGO", "CDIGO")), None)
            if codigo is not None and "NOMBRE" in encabezados:
                nombre = encabezados.index("NOMBRE")
                break
        else:
            return {}
        for fila in filas:
            clave = str(fila[codigo] or "").strip().upper()
            texto = str(fila[nombre] or "").strip()
            if clave and texto:
                productos[clave] = {"nombre": texto}
    finally:
        libro.close()
    return productos


def leer(carpeta: Path) -> dict[str, dict[str, dict[str, str]]]:
    """{"articulos": {...}, "packs": {...}}; vacío si aún no se ha sincronizado."""
    try:
        datos = json.loads((Path(carpeta) / ARCHIVO).read_text(encoding="utf-8"))
        return {k: v for k, v in datos.items() if isinstance(v, dict)}
    except (OSError, ValueError, AttributeError):
        return {}


def guardar(carpeta: Path, tipo: str, listado: Path) -> int:
    """Reemplaza los «articulos» o «packs» guardados por los del listado recién bajado."""
    productos = leer_listado(listado)
    if not productos:
        return 0  # mejor lo anterior que quedarse sin nada
    datos = {**leer(carpeta), tipo: productos}
    destino = Path(carpeta) / ARCHIVO
    temporal = destino.with_suffix(".tmp")
    temporal.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
    os.replace(temporal, destino)
    return len(productos)
