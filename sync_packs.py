"""
PACKS: Tivendo Punto de Ventas → Mercadohouse.

Exporta Artículos > Packs y lo carga en
Configuración > Importadores > Lista de Packs.
El recorrido común (accesos, descargas y cargas) está en sesion_sync.py.
"""

import asyncio

from app_paths import runtime_path
from sesion_sync import FuentePOS, sincronizar_fuentes


class Packs(FuentePOS):
    nombre = "Packs"
    seccion = "Packs"
    catalogo = "packs"
    archivo_respaldo = "packs.xlsx"
    pestana_mh = "LISTA DE PACKS"
    # Mercadohouse ha mostrado el botón de artículos dentro de la pestaña de packs.
    botones_mh = (
        "CARGAR LISTA DE PACKS",
        "CARGAR LISTA DE ARTÍCULOS",
        "CARGAR LISTA DE ARTICULOS",
    )

    def describir(self):
        return ("ℹ️ Sincroniza el catálogo completo — no depende de la sucursal activa",)


FUENTE = Packs(runtime_path("log_packs.txt"))


if __name__ == "__main__":
    asyncio.run(sincronizar_fuentes(FUENTE))
