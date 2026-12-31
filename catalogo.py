"""
Catálogo local de Tivendo: nombre y código de balanza de cada artículo.

Los listados que baja la sincronización se borran al terminar. Aquí queda lo que
otros pasos necesitan de ellos: el nombre para los avisos y el código corto
(«Código barra interno», como 00248) con que las balanzas conocen a «A017925».
"""

import json
import os
import re
import unicodedata
from collections import Counter
from pathlib import Path

ARCHIVO = "catalogo.json"


def normalizar_encabezado(texto) -> str:
    """Quita tildes y espacios para comparar sin depender de la codificación exacta."""
    sin_tildes = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Z0-9]", "", sin_tildes.upper())


def leer_listado(archivo: Path) -> dict[str, dict[str, str]]:
    """{código: {"nombre", "balanza"}} de un listado de artículos o packs.

    «balanza» solo aparece si el código interno tiene cinco números y es de un
    único artículo: con uno repetido se podría cambiar el precio de otro producto.
    """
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
                interno = next((i for i, v in enumerate(encabezados)
                                if v in ("CODIGOBARRAINTERNO", "CDIGOBARRAINTERNO")), None)
                break
        else:
            return {}
        for fila in filas:
            clave = str(fila[codigo] or "").strip().upper()
            texto = str(fila[nombre] or "").strip()
            if not clave or not texto:
                continue
            productos[clave] = {"nombre": texto}
            corto = str(fila[interno] or "").strip() if interno is not None else ""
            if re.fullmatch(r"\d{5}", corto):
                productos[clave]["balanza"] = corto
    finally:
        libro.close()
    veces = Counter(p["balanza"] for p in productos.values() if "balanza" in p)
    for producto in productos.values():
        if veces[producto.get("balanza")] > 1:
            del producto["balanza"]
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
