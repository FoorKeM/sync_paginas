import asyncio
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import AsyncMock, patch

import menu
import sesion_sync
from sesion_sync import ERP, POS, Fuente, Sincronizador
from utils import ErrorCredenciales


class PlaywrightFalso:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


class FuenteFalsa(Fuente):
    """Fuente sin navegador que anota lo que ocurre en `eventos`."""

    def __init__(self, nombre, modulo, eventos, descarga=0.0, fallos=0, fallos_carga=0):
        self.nombre, self.modulo, self.eventos = nombre, modulo, eventos
        self.demora, self.fallos, self.fallos_carga = descarga, fallos, fallos_carga
        self.log = lambda _mensaje: None
        self.log.solo_archivo = lambda _mensaje: None
        self.medidor = sesion_sync.MedidorEtapas(self.log, nombre)

    def preparar(self):
        pass

    async def descargar(self, _page, _carpeta, _turno, al_pulsar):
        self.eventos.append(f"pedir {self.nombre}")
        al_pulsar()
        await asyncio.sleep(self.demora)
        if self.fallos:
            self.fallos -= 1
            raise RuntimeError("Defontana no respondió")
        self.eventos.append(f"bajar {self.nombre}")
        return f"{self.nombre}.xlsx", self.nombre

    async def cargar(self, _page, nombre, _ruta):
        if self.fallos_carga:
            self.fallos_carga -= 1
            raise RuntimeError("Mercadohouse no confirmó")
        self.eventos.append(f"subir {self.nombre}")


class SesionBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.eventos = eventos = []
        self.error_mh = self.error_defontana = None
        prueba = self

        class Defontana:
            page = object()

            def __init__(self, *_args):
                self.turno = asyncio.Lock()
                self.abiertos = set()

            async def abrir(self):
                eventos.append("login defontana")
                if prueba.error_defontana:
                    raise prueba.error_defontana

            async def modulo(self, cual):
                if cual not in self.abiertos:
                    eventos.append(f"abrir {cual}")
                    self.abiertos.add(cual)
                return self.page

            async def cerrar(self):
                eventos.append("cerrar defontana")

        class Mercadohouse:
            page = object()

            def __init__(self, *_args):
                pass

            async def abrir(self):
                eventos.append("login mercadohouse")
                if prueba.error_mh:
                    raise prueba.error_mh

            async def cerrar(self):
                eventos.append("cerrar mercadohouse")

        for parche in (
            patch.object(sesion_sync, "async_playwright", PlaywrightFalso),
            patch.object(sesion_sync, "SesionDefontana", Defontana),
            patch.object(sesion_sync, "SesionMercadohouse", Mercadohouse),
            patch.object(sesion_sync, "guardar_diagnostico", new_callable=AsyncMock),
        ):
            parche.start()
            self.addCleanup(parche.stop)

    def fuentes(self, **cambios):
        return [
            FuenteFalsa("Artículos", POS, self.eventos, 0.05, **cambios.get("articulos", {})),
            FuenteFalsa("Packs", POS, self.eventos, 0.01, **cambios.get("packs", {})),
            FuenteFalsa("Precios", ERP, self.eventos, 0.01, **cambios.get("precios", {})),
        ]


class SincronizadorTests(SesionBase):
    async def test_one_login_per_system_and_uploads_keep_requested_order(self):
        sinc = Sincronizador(self.fuentes())
        await sinc.ejecutar()
        self.assertEqual(self.eventos.count("login defontana"), 1)
        self.assertEqual(self.eventos.count("login mercadohouse"), 1)
        # Precios termina de bajar primero, pero los artículos se cargan antes.
        self.assertLess(self.eventos.index("bajar Precios"), self.eventos.index("bajar Artículos"))
        self.assertEqual([e for e in self.eventos if e.startswith("subir")],
                         ["subir Artículos", "subir Packs", "subir Precios"])
        self.assertEqual(sinc.errores, {})

    async def test_erp_opens_while_the_first_pos_file_is_generated(self):
        await Sincronizador(self.fuentes()).ejecutar()
        self.assertLess(self.eventos.index("pedir Artículos"), self.eventos.index("abrir erp"))
        self.assertLess(self.eventos.index("abrir erp"), self.eventos.index("bajar Artículos"))

    async def test_a_failed_source_does_not_stop_the_others(self):
        sinc = Sincronizador(self.fuentes(articulos={"fallos": 1}))
        await sinc.ejecutar()
        self.assertEqual([f.nombre for f in sinc.completadas], ["Packs", "Precios"])
        self.assertEqual([f.nombre for f in sinc.errores], ["Artículos"])

    async def test_rejected_password_cancels_downloads_and_closes_browsers(self):
        self.error_mh = ErrorCredenciales("Mercadohouse")
        with self.assertRaises(ErrorCredenciales):
            await Sincronizador(self.fuentes()).ejecutar()
        self.assertFalse([e for e in self.eventos if e.startswith("subir")])
        self.assertIn("cerrar defontana", self.eventos)
        self.assertIn("cerrar mercadohouse", self.eventos)

    async def test_cancelling_closes_browsers(self):
        tarea = asyncio.create_task(Sincronizador(self.fuentes()).ejecutar())
        await asyncio.sleep(0.02)
        tarea.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await tarea
        self.assertIn("cerrar defontana", self.eventos)
        self.assertIn("cerrar mercadohouse", self.eventos)


class MenuSincronizarTests(SesionBase):
    def _modulos(self, fuentes):
        for modulo, fuente in zip((menu.sync_articulos, menu.sync_packs, menu.sync_precios), fuentes):
            parche = patch.object(modulo, "FUENTE", fuente)
            parche.start()
            self.addCleanup(parche.stop)

    async def _ejecutar(self, funcion):
        with patch.object(menu, "ESPERA_REINTENTO", 0), \
             patch.object(menu, "borrar_sesion_guardada"), \
             patch.object(menu, "_resultados_operacion", []) as resultados, \
             redirect_stdout(StringIO()):
            return await funcion(), list(resultados)

    async def test_retry_repeats_only_the_missing_source(self):
        self._modulos(self.fuentes(packs={"fallos_carga": 1}))
        ok, resultados = await self._ejecutar(menu.run_sync_todo)
        self.assertTrue(ok)
        for nombre in ("Artículos", "Packs", "Precios"):
            self.assertEqual(self.eventos.count(f"subir {nombre}"), 1, nombre)
        self.assertEqual(self.eventos.count("bajar Artículos"), 1)
        self.assertEqual([(r["nombre"], r["ok"]) for r in resultados],
                         [("Sync Artículos", True), ("Sync Packs", True), ("Sync Precios", True)])

    async def test_persistent_failure_reports_each_source(self):
        self._modulos(self.fuentes(precios={"fallos": 9}))
        ok, resultados = await self._ejecutar(menu.run_sync_todo)
        self.assertFalse(ok)
        self.assertEqual([r["ok"] for r in resultados], [True, True, False])
        self.assertIn("RuntimeError", resultados[-1]["detalle"])
        self.assertEqual(self.eventos.count("pedir Precios"), menu.MAX_REINTENTOS)

    async def test_failed_upload_skips_prices_but_syncs_the_catalogue(self):
        self._modulos(self.fuentes())
        with patch.object(menu, "run_upload", new_callable=AsyncMock, return_value=False):
            ok, resultados = await self._ejecutar(menu.run_completo)
        self.assertFalse(ok)
        self.assertNotIn("pedir Precios", self.eventos)
        self.assertIn("subir Packs", self.eventos)
        self.assertIn("Omitido", resultados[-1]["detalle"])

    async def test_confirmed_prices_reach_the_price_source_and_are_cleared(self):
        fuentes = self.fuentes()
        vistos = []
        original = fuentes[2].descargar

        async def descargar(*args):
            vistos.append(dict(menu.sync_precios.PRECIOS_ESPERADOS))
            return await original(*args)

        fuentes[2].descargar = descargar
        self._modulos(fuentes)
        with patch.object(menu.upload_precios, "ULTIMOS_PRECIOS_CONFIRMADOS", {"A001": 990}):
            ok, _ = await self._ejecutar(menu.run_precios)
            self.assertEqual(menu.upload_precios.ULTIMOS_PRECIOS_CONFIRMADOS, {})
        self.assertTrue(ok)
        self.assertEqual(vistos, [{"A001": 990}])
        self.assertEqual(menu.sync_precios.PRECIOS_ESPERADOS, {})


if __name__ == "__main__":
    unittest.main()
