import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook

import catalogo
import sesion_sync
import sync_articulos
import upload_precios
from sesion_sync import Sincronizador
from test_sesion_sync import PlaywrightFalso

ENCABEZADO = ["Código", "Nombre", "Unidad", "Precio", "Código barra interno", "Código barra externo"]
QUESO = ["A021742", "QUESO GAUDA FRUTILLAR GRANEL LCO- UY000", "KL", "1990", "00524", "00524"]
PAPEL = ["A014819", "PAPEL SCOTT", "UN", "990", "7806500404736", "00378"]


def listado(ruta, *filas):
    libro = Workbook()
    for fila in (ENCABEZADO, *filas):
        libro.active.append(fila)
    libro.save(ruta)
    return ruta


class CatalogoTests(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.carpeta = Path(temporal.name)
        self.excel = self.carpeta / "bajado.xlsx"  # el nombre no sirve para buscarlo después

    def test_names_survive_the_deleted_download(self):
        self.assertEqual(catalogo.guardar(self.carpeta, "articulos", listado(self.excel, QUESO, PAPEL)), 2)
        self.excel.unlink()
        detalles = upload_precios.detalles_productos_para_vista_previa({"a021742", "A014819", "A1"}, self.carpeta)
        self.assertEqual(detalles, {"A021742": {"nombre": QUESO[1]},
                                    "A014819": {"nombre": "PAPEL SCOTT"}})

    def test_articles_and_packs_do_not_erase_each_other(self):
        catalogo.guardar(self.carpeta, "articulos", listado(self.excel, QUESO))
        catalogo.guardar(self.carpeta, "packs", listado(self.excel, ["P000631", "PACK", "", "", "00524", ""]))
        self.assertEqual(catalogo.guardar(self.carpeta, "articulos", listado(self.excel)), 0)
        self.assertEqual(set(upload_precios.detalles_productos_para_vista_previa(
            {"A021742", "P000631"}, self.carpeta)), {"A021742", "P000631"})

    def test_damaged_catalog_is_ignored(self):
        for texto in ("{roto", "[]", '{"articulos": 3}'):
            (self.carpeta / catalogo.ARCHIVO).write_text(texto, encoding="utf-8")
            self.assertEqual(catalogo.leer(self.carpeta), {})


class SesionCatalogoTests(unittest.IsolatedAsyncioTestCase):
    async def _sincronizar(self, carpeta, fallo=None):
        fuente = sync_articulos.Articulos(Path(carpeta) / "log.txt")

        async def nada(*_a, **_k):
            return None

        async def descargar(_page, destino, *_a):
            destino.mkdir(parents=True, exist_ok=True)
            return "x.xlsx", listado(destino / "x.xlsx", QUESO)

        fuente.descargar, fuente.cargar = descargar, nada
        with patch.object(sesion_sync, "async_playwright", PlaywrightFalso), \
             patch.object(sesion_sync, "DESCARGA_DIR", Path(carpeta) / "bajadas"), \
             patch.object(sesion_sync, "USER_DATA_DIR", Path(carpeta)), \
             patch.object(sesion_sync.SesionDefontana, "abrir", nada), \
             patch.object(sesion_sync.SesionDefontana, "modulo", nada), \
             patch.object(sesion_sync.SesionMercadohouse, "abrir", nada), \
             patch.object(sesion_sync.catalogo, "guardar", side_effect=fallo or catalogo.guardar):
            sincronizador = Sincronizador([fuente])
            await sincronizador.ejecutar()
        self.assertEqual((sincronizador.completadas, sincronizador.errores), ([fuente], {}))
        self.assertEqual(list((Path(carpeta) / "bajadas").iterdir()), [])

    async def test_sync_leaves_the_catalog_and_deletes_the_excel(self):
        with tempfile.TemporaryDirectory() as carpeta:
            await self._sincronizar(carpeta)
            self.assertEqual(catalogo.leer(carpeta)["articulos"]["A021742"]["nombre"], QUESO[1])

    async def test_catalog_problem_does_not_fail_the_sync(self):
        with tempfile.TemporaryDirectory() as carpeta:
            await self._sincronizar(carpeta, fallo=OSError("disco lleno"))


if __name__ == "__main__":
    unittest.main()
