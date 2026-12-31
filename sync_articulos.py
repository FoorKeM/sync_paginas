"""
ARTÍCULOS: Tivendo Punto de Ventas → Mercadohouse.

Exporta Artículos > Listado de artículos y lo carga en
Configuración > Importadores > Lista de Artículos.
El recorrido común (accesos, descargas y cargas) está en sesion_sync.py.
"""

import asyncio

from app_paths import runtime_path
from sesion_sync import FuentePOS, sincronizar_fuentes


class Articulos(FuentePOS):
    nombre = "Artículos"
    seccion = "Listado de artículos"
    catalogo = "articulos"
    archivo_respaldo = "listado_articulos.xlsx"
    pestana_mh = "LISTA DE ARTÍCULOS"
    botones_mh = ("CARGAR LISTA DE ARTÍCULOS",)

    def describir(self):
        return ("ℹ️ Sincroniza el catálogo completo — no depende de la sucursal activa",)


FUENTE = Articulos(runtime_path("log_articulos.txt"))


if __name__ == "__main__":
    asyncio.run(sincronizar_fuentes(FUENTE))
