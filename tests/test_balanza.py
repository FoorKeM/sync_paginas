import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

import balanza
import menu
import telegram_bot

JAMON = {"codigo": "00469", "nombre": "JAMON", "balanza": "fiambreria", "plu": "169", "precio_balanza": 7841}
LOMO = {"codigo": "00248", "nombre": "LOMO", "balanza": "carniceria", "plu": "48", "precio_balanza": 10000}
QUESO_F = {"codigo": "00300", "nombre": "QUESO", "balanza": "fiambreria", "plu": "30", "precio_balanza": 5000}
QUESO_C = {**QUESO_F, "balanza": "carniceria", "plu": "31"}
POPEN = subprocess.Popen


@contextmanager
def libre():
    yield True


@contextmanager
def ocupado():
    yield False


class BalanzaBase(unittest.IsolatedAsyncioTestCase):
    """Usa siempre el programa falso: nunca puede abrirse el verdadero."""

    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.carpeta = Path(temporal.name) / "carpeta con espacios"
        self.carpeta.mkdir()
        self.programa = self.carpeta / "Cargar en LabelNet falso.py"
        shutil.copy(Path(__file__).with_name("programa_balanza_falso.py"), self.programa)
        (self.carpeta / "balanza.json").write_text(
            json.dumps({"programa": str(self.programa)}), encoding="utf-8")
        self.sucursal = "LIBERTADOR"
        self.llamadas = []

        def abrir(args, **opciones):
            self.assertIsInstance(args, list)
            self.assertEqual(args[0], str(self.programa))
            self.assertNotIn("shell", opciones)
            self.llamadas.append(args)
            return POPEN([sys.executable, *args], **opciones)

        for parche in (
                patch.object(balanza, "CONFIG_FILE", self.carpeta / "balanza.json"),
                patch.object(balanza, "ORDENES_DIR", self.carpeta / "ordenes"),
                patch.object(balanza, "PAUSA_ESPERA", 0.02),
                patch.object(balanza._cfg, "sucursal_activa", side_effect=lambda: {
                    "key": self.sucursal, **balanza._cfg.SUCURSALES[self.sucursal]}),
                patch.object(balanza.subprocess, "Popen", side_effect=abrir)):
            parche.start()
            self.addCleanup(parche.stop)
        self.caso()

    def caso(self, productos=(JAMON, LOMO), **casos):
        (self.carpeta / "caso.json").write_text(
            json.dumps({"productos": list(productos), **casos}), encoding="utf-8")

    def pedidos(self):
        archivo = self.carpeta / "pedidos.jsonl"
        return [json.loads(l) for l in archivo.read_text(encoding="utf-8").splitlines()] if archivo.exists() else []

    async def esperar_respuesta(self):
        """El programa sigue trabajando y termina solo aunque ya no se lo espere."""
        for _ in range(200):
            if list((self.carpeta / "ordenes").glob("*respuesta.json")):
                return
            await asyncio.sleep(0.05)
        self.fail("El programa falso no terminó")


class ProgramaTests(BalanzaBase):
    async def _cambiar(self, tivendo=True, precio=7840, **casos):
        self.caso(**casos)
        filas = (await balanza.consultar([{"codigo": "00469", "precio": precio}], tivendo))["articulos"]
        return await balanza.cambiar(filas, tivendo, aceptar_avisos=True)

    async def test_change_copies_place_and_previous_price(self):
        resultado = await self._cambiar()
        self.assertEqual(resultado["articulos"][0]["resultado"], "ok")
        self.assertEqual(self.pedidos()[-1], {
            "version": 1, "accion": "cambiar", "tivendo": True, "aceptar_avisos": True,
            "articulos": [{"codigo": "00469", "precio": 7840, "balanza": "fiambreria",
                           "plu": "169", "antes": 7841}]})
        self.assertEqual(list((self.carpeta / "ordenes").iterdir()), [])

    async def test_each_answer_is_told_apart(self):
        for caso, resultado, tivendo in (
                ("error", "sin_enviar", "ok"), ("incierto", "incierto", "ok"),
                ("ocupado", "sin_enviar", "no_tocado"), ("sin_pantalla", "sin_enviar", "no_tocado"),
                ("pedido_malo", "sin_enviar", "no_tocado"), ("tivendo_falla", "sin_enviar", "fallo"),
                ("sin_respuesta", "incierto", "sin_dato")):
            with self.subTest(caso):
                fila = (await self._cambiar(cambiar=caso))["articulos"][0]
                self.assertEqual((fila["resultado"], fila["tivendo"]), (resultado, tivendo))
                texto = balanza.linea_resultado(fila)
                self.assertEqual("NO SE SABE" in texto, resultado == "incierto")
                self.assertEqual("Tivendo sí quedó" in texto, tivendo == "ok" and resultado == "sin_enviar")

    async def test_slow_program_is_not_killed_and_result_is_uncertain(self):
        with patch.object(balanza, "SEGUNDOS_CAMBIAR", -9.9):
            fila = (await self._cambiar(cambiar="lento"))["articulos"][0]
        self.assertEqual(fila["resultado"], "incierto")
        await self.esperar_respuesta()

    async def test_waiting_does_not_block_the_loop(self):
        self.caso(consultar="lento")
        tarea = asyncio.create_task(balanza.consultar([{"codigo": "00469", "precio": 1000}], True))
        inicio = time.monotonic()
        await asyncio.sleep(0.05)
        self.assertLess(time.monotonic() - inicio, 1)
        self.assertFalse(tarea.done())
        self.assertEqual((await tarea)["estado"], "listo")

    async def test_other_branch_or_missing_program_never_calls_it(self):
        self.sucursal = "CANTERA"
        r = await balanza.consultar([{"codigo": "00469", "precio": 1000}], True)
        self.assertEqual(r["estado"], "no_disponible")
        self.assertIn("La Cantera", r["mensaje"])
        self.sucursal = "LIBERTADOR"
        self.programa.unlink()
        r = await balanza.consultar([{"codigo": "00469", "precio": 1000}], True)
        self.assertIn("no encontré", r["mensaje"])
        self.assertEqual(self.llamadas, [])

    def test_program_is_searched_in_the_pc(self):
        (self.carpeta / "balanza.json").unlink()
        disco = self.carpeta / "disco"
        habitual = disco / "habitual" / "Cargar en LabelNet.exe"
        nuevo = "--orden".encode("utf-16-le")

        def crear(ruta, contenido=nuevo):
            ruta.parent.mkdir(parents=True, exist_ok=True)
            ruta.write_bytes(contenido)
            return ruta

        with patch.object(balanza, "PROGRAMA_POR_OMISION", str(habitual)), \
             patch.object(balanza, "APP_DIR", disco / "mhsync"), \
             patch.object(balanza, "_encontrado", None), \
             patch.object(balanza, "_raices", return_value=[disco, disco / "no existe"]):
            disco.mkdir()
            self.assertIn("no encontré", balanza.motivo_no_disponible())
            crear(disco / "Windows" / habitual.name)  # carpetas del sistema: no se miran
            crear(disco / "Escritorio" / "Cargar en LabelNet.cmd")
            self.assertIn("no encontré", balanza.motivo_no_disponible())
            crear(disco / "Escritorio" / habitual.name, b"antiguo")
            self.assertIn("versión antigua", balanza.motivo_no_disponible())
            hallado = crear(disco / "a" / "b" / "c" / "Cargar en LabelNet (1).exe")
            self.assertEqual(balanza.ruta_programa(), hallado)
            self.assertEqual(balanza.motivo_no_disponible(), "")
            with patch.object(balanza, "_buscar_programa") as buscar:  # ya lo recuerda
                self.assertEqual(balanza.ruta_programa(), hallado)
                buscar.assert_not_called()
            junto = crear(disco / "mhsync" / habitual.name)
            self.assertEqual(balanza.ruta_programa(), junto)
            crear(habitual)
            self.assertEqual(balanza.ruta_programa(), habitual)

    async def test_old_program_is_never_opened(self):
        self.programa.write_text("version sin ese modo", encoding="utf-8")
        r = await balanza.consultar([{"codigo": "00469", "precio": 1000}], True)
        self.assertIn("versión antigua", r["mensaje"])
        self.assertEqual(self.llamadas, [])

    def test_lines_written_by_the_person(self):
        self.assertEqual(balanza.leer_lineas("00469 7840\n\n 248  $10.990 \n469 7840"),
                         [{"codigo": "00469", "precio": 7840}, {"codigo": "00248", "precio": 10990}])
        for malo in ("", "00469", "A014819 990", "00469 7840.5", "00469 0", "00469 1234567",
                     "00469 7840\n00469 7850", "00000 990", "00469 7.84",
                     "\n".join(f"{i} 990" for i in range(1, 23))):
            with self.subTest(malo), self.assertRaises(ValueError):
                balanza.leer_lineas(malo)

    def test_only_scale_like_codes_leave_the_excel(self):
        self.assertEqual(
            balanza.solo_codigos_de_balanza({"A014819": 990, "7801234567890": 990, "00469": 7840,
                                             "469": 100, "248": 990, "00300": 5}),
            [{"codigo": "00469", "precio": 7840}, {"codigo": "00248", "precio": 990, "corto": True}])

    async def test_uploaded_prices_only_change_when_safe(self):
        self.caso(productos=[JAMON, {**LOMO, "precio_balanza": 1000}, QUESO_F, QUESO_C,
                             {**JAMON, "codigo": "00500", "precio_balanza": 990},
                             {**JAMON, "codigo": "00501", "precio_balanza": 990, "sin_confirmar": True},
                             {**JAMON, "codigo": "00502", "precio_balanza": 990}])
        r = await balanza.cambiar_subidos([
            {"codigo": "00469", "precio": 7990}, {"codigo": "00248", "precio": 2000},
            {"codigo": "00300", "precio": 5100}, {"codigo": "00500", "precio": 990},
            {"codigo": "00501", "precio": 990}, {"codigo": "00502", "precio": 1000, "corto": True},
            {"codigo": "00999", "precio": 990}])
        self.assertFalse(r["ok"])
        self.assertEqual([f["codigo"] for f in r["hechos"]], ["00469", "00501"])
        self.assertEqual([f["codigo"] for f in r["ya_estaban"]], ["00500"])
        self.assertEqual([p["codigo"] for p in r["pendientes"]], ["00248", "00300", "00502"])
        self.assertFalse(self.pedidos()[-1]["tivendo"])
        self.assertFalse(self.pedidos()[-1]["aceptar_avisos"])
        texto = "\n".join(balanza.lineas_subidos(r))
        self.assertIn("$1.000 → $2.000. Cambia mucho", texto)
        self.assertNotIn("00999", texto)

    async def test_uncertain_change_is_not_offered_again(self):
        self.caso(cambiar="incierto")
        r = await balanza.cambiar_subidos([{"codigo": "00469", "precio": 7840}])
        self.assertFalse(r["ok"])
        self.assertEqual(r["pendientes"], [])

    def test_review_is_used_once_and_expires(self):
        articulos = [{"codigo": "00469", "precio": 7840}]
        identificador = balanza.guardar_revision(articulos)
        self.assertEqual(balanza.tomar_revision(identificador), articulos)
        self.assertIsNone(balanza.tomar_revision(identificador))
        self.assertIsNone(balanza.tomar_revision("../../x"))
        with patch.object(balanza, "HORAS_REVISION", -1):
            identificador = balanza.guardar_revision(articulos)
        self.assertIsNone(balanza.tomar_revision(identificador))


class BotBase(BalanzaBase):
    def setUp(self):
        super().setUp()
        self.mensajes = []

        async def api(_token, metodo, payload=None, timeout=35):
            if metodo == "sendMessage":
                self.mensajes.append(payload)

        self.bot = telegram_bot.Bot(
            {"token": "test", "chat_id": 10, "user_id": 20,
             "usuarios": [{"chat_id": 10, "user_id": 20}, {"chat_id": 11, "user_id": 21}]},
            AsyncMock(), consultar_balanza=menu.consultar_balanza_desde_bot,
            cambiar_balanza=menu.cambiar_balanza_desde_bot)
        for parche in (patch.object(telegram_bot, "api", side_effect=api),
                       patch.object(telegram_bot, "cargar_config", return_value=None),
                       patch.object(telegram_bot, "guardar_estado"),
                       patch.object(menu, "trabajo_exclusivo", libre)):
            parche.start()
            self.addCleanup(parche.stop)

    async def escribir(self, texto, chat=10, user=20):
        await self.bot.procesar({"message": {"chat": {"id": chat, "type": "private"},
                                             "from": {"id": user}, "text": texto}})
        await self._terminar()

    async def apretar(self, dato, chat=10, user=20):
        await self.bot.procesar({"callback_query": {
            "id": "1", "from": {"id": user}, "message": {"chat": {"id": chat}}, "data": dato}})
        await self._terminar()

    async def _terminar(self):
        if self.bot.trabajo:
            await asyncio.gather(self.bot.trabajo, return_exceptions=True)
            await asyncio.sleep(0)

    def boton(self, texto):
        for fila in self.mensajes[-1].get("reply_markup", {}).get("inline_keyboard", []):
            for boton in fila:
                if boton["text"].startswith(texto):
                    return boton["callback_data"]
        self.fail(f"Falta el botón {texto}: {self.mensajes[-1]}")

    def cambios(self):
        return [p for p in self.pedidos() if p["accion"] == "cambiar"]

    async def _pedir(self, texto="00469 7840"):
        await self.apretar("balanza")
        await self.escribir(texto)


class BotBalanzaTests(BotBase):
    async def test_full_change_shows_data_and_waits_for_confirmation(self):
        await self._pedir("00469 7840\n00777 990")
        texto = self.mensajes[-1]["text"]
        for dato in ("00469 JAMON", "Fiambrería, PLU 169", "Balanza $7.841", "Tivendo $7.841",
                     "Nuevo: $7.840", "00777", "No está en las balanzas"):
            self.assertIn(dato, texto)
        self.assertEqual(self.cambios(), [])
        confirmar = self.boton("Confirmar")
        await self.apretar(confirmar)
        self.assertIn("✅ 00469 JAMON", self.mensajes[-1]["text"])
        self.assertTrue(self.cambios()[0]["tivendo"])
        self.assertTrue(self.cambios()[0]["aceptar_avisos"])
        await self.apretar(confirmar)  # el botón sirve una sola vez
        self.assertEqual(len(self.cambios()), 1)
        self.assertIn("no está activa", self.mensajes[-1]["text"])

    async def test_warning_is_visible_and_cancel_changes_nothing(self):
        await self._pedir("00469 20000")
        self.assertIn("⚠️ Cambia mucho", self.mensajes[-1]["text"])
        confirmar = self.boton("Confirmar")
        await self.apretar(self.boton("Cancelar"))
        await self.apretar(confirmar)
        self.assertEqual(self.cambios(), [])

    async def test_only_the_same_authorized_person_can_confirm_in_time(self):
        await self._pedir()
        confirmar = self.boton("Confirmar")
        await self.apretar(confirmar, chat=11, user=21)
        self.assertEqual(self.mensajes[-1]["chat_id"], 11)
        await self.apretar(confirmar, chat=99, user=99)
        self.bot.balanzas[20]["vence"] = 0
        await self.apretar(confirmar)
        self.assertIn("venció", self.mensajes[-1]["text"])
        self.assertEqual(self.cambios(), [])

    async def test_code_in_two_places_asks_which(self):
        self.caso(productos=[QUESO_F, QUESO_C, JAMON])
        for eleccion, lugares in (("Carnicería", ["carniceria"]), ("Ambos", ["fiambreria", "carniceria"])):
            with self.subTest(eleccion):
                await self._pedir("00300 5100\n00469 7840")
                self.assertIn("2 lugares", self.mensajes[-1]["text"])
                await self.apretar(self.boton(eleccion))
                await self.apretar(self.boton("Confirmar"))
                self.assertEqual([a["balanza"] for a in self.cambios()[-1]["articulos"]
                                  if a["codigo"] == "00300"], lugares)

    async def test_scale_failure_retries_only_the_scale(self):
        self.caso(cambiar="error")
        await self._pedir()
        await self.apretar(self.boton("Confirmar"))
        self.assertIn("Tivendo sí quedó", self.mensajes[-1]["text"])
        reintentar = self.boton("Reintentar")
        self.caso()
        await self.apretar(reintentar)
        self.assertEqual([p["accion"] for p in self.pedidos()],
                         ["consultar", "cambiar", "consultar", "cambiar"])
        self.assertFalse(self.cambios()[-1]["tivendo"])
        self.assertIn("✅", self.mensajes[-1]["text"])

    async def test_retry_asks_again_if_the_scale_changed(self):
        self.caso(cambiar="error")
        await self._pedir()
        await self.apretar(self.boton("Confirmar"))
        self.caso(productos=[{**JAMON, "precio_balanza": 7500}])
        await self.apretar(self.boton("Reintentar"))
        self.assertEqual(len(self.cambios()), 1)
        self.assertIn("Balanza $7.500", self.mensajes[-1]["text"])
        self.assertIn("solo en la balanza", self.mensajes[-1]["text"])
        await self.apretar(self.boton("Confirmar"))
        self.assertEqual(len(self.cambios()), 2)

    async def test_no_retry_when_uncertain_or_nothing_was_changed(self):
        for caso in ("incierto", "sin_respuesta", "ocupado", "sin_pantalla", "tivendo_falla"):
            with self.subTest(caso):
                self.caso(cambiar=caso)
                await self._pedir()
                await self.apretar(self.boton("Confirmar"))
                self.assertNotIn("reply_markup", self.mensajes[-1])
                self.assertEqual("etiqueta" in self.mensajes[-1]["text"],
                                 caso in ("incierto", "sin_respuesta"))

    async def test_other_branch_and_busy_pc_are_explained(self):
        self.sucursal = "BALMACEDA"
        await self.apretar("balanza")
        self.assertIn("Balmaceda", self.mensajes[-1]["text"])
        self.assertEqual(self.bot.balanzas, {})
        self.sucursal = "LIBERTADOR"
        with patch.object(menu, "trabajo_exclusivo", ocupado):
            await self._pedir()
        self.assertIn("otra tarea en curso", self.mensajes[-1]["text"])
        self.assertEqual(self.pedidos(), [])

    async def test_bad_line_can_be_corrected_and_menu_leaves(self):
        await self._pedir("jamon 7840")
        self.assertIn("No entendí", self.mensajes[-1]["text"])
        await self.escribir("00469 7840")
        self.boton("Confirmar")
        with patch.object(telegram_bot, "enviar", new_callable=AsyncMock):
            await self.escribir("/menu")
        self.assertEqual(self.bot.balanzas, {})

    async def test_review_button_from_the_scheduled_cycle(self):
        with patch.object(telegram_bot, "cargar_config", return_value=dict(self.bot.config)):
            await telegram_bot.avisar_revision_balanza([{"codigo": "00469", "precio": 20000}])
            revisar = self.boton("Revisar")
            self.caso(consultar="ocupado")
            await self.apretar(revisar, chat=11, user=21)
            nuevo = self.boton("Revisar")  # no se pierde si el programa estaba ocupado
            self.assertNotEqual(nuevo, revisar)
            self.caso()
            await self.apretar(nuevo, chat=11, user=21)
            await self.apretar(self.boton("Confirmar"), chat=11, user=21)
        self.assertFalse(self.cambios()[0]["tivendo"])

    async def test_pc_that_only_sends_warnings_gets_no_button(self):
        config = {"token": "test", "chat_id": 10, "modo": "avisos"}
        with patch.object(telegram_bot, "cargar_config", return_value=config):
            await telegram_bot.avisar_revision_balanza([{"codigo": "00469", "precio": 20000}])
        self.assertNotIn("reply_markup", self.mensajes[-1])


class PlusTests(BotBase):
    """Archivos de PLU nuevos enviados por Telegram."""

    def setUp(self):
        super().setUp()
        self.bot.consultar_plus = menu.consultar_plus_desde_bot
        self.bot.cargar_plus = menu.cargar_plus_desde_bot
        self.archivos = {}
        anterior = telegram_bot.api.side_effect

        async def api(token, metodo, payload=None, timeout=35):
            if metodo == "getFile":
                return {"file_path": payload["file_id"]}
            return await anterior(token, metodo, payload, timeout)

        def descargar(_token, ruta, destino):
            destino.write_bytes(self.archivos[ruta])

        for parche in (patch.object(telegram_bot, "api", side_effect=api),
                       patch.object(telegram_bot, "SEGUNDOS_JUNTAR_PLU", 0.05),
                       patch.object(telegram_bot, "_descargar_archivo_telegram", side_effect=descargar)):
            parche.start()
            self.addCleanup(parche.stop)

    @staticmethod
    def linea(plu="74", precio="10790", codigo="00227", nombre="JAMÓN PAVO"):
        return "\t".join([plu, precio, "17", "0", "25", codigo, "997", "0", "0", "0", "0", "0",
                          nombre, "0", "25", "0", "0"]).encode("cp1252") + b"\r\n"

    async def mandar(self, nombre="fiambreria letra M1.txt", datos=None, chat=10, user=20):
        ficha = f"archivo{len(self.archivos)}"
        self.archivos[ficha] = self.linea() if datos is None else datos
        await self.bot.procesar({"message": {
            "chat": {"id": chat, "type": "private"}, "from": {"id": user},
            "document": {"file_id": ficha, "file_name": nombre, "file_size": len(self.archivos[ficha])}}})

    async def revisar(self, user=20):
        for _ in range(3):
            pendiente = self.bot.plus.get(user)
            if pendiente and pendiente["espera"]:
                await asyncio.gather(pendiente["espera"], return_exceptions=True)
            await self._terminar()

    def cargas(self):
        return [p for p in self.pedidos() if p["accion"] == "cargar_plus"]

    def carpetas(self):
        return list((self.carpeta / "ordenes").glob("plu-*"))

    async def test_files_sent_together_are_reviewed_once_and_loaded(self):
        await self.apretar("plu")
        await self.mandar()
        await self.mandar("fiambreria letra M2.txt", self.linea("57", "6500", "00021", "SALCHICHON"))
        await self.mandar("fiambreria letra M1.txt", self.linea("35", "7960", "00140", "QUESO"))
        await self.revisar()
        self.assertEqual([p["accion"] for p in self.pedidos()], ["consultar_plus"])
        self.assertEqual([Path(a).name for a in self.pedidos()[0]["archivos"]],
                         ["fiambreria letra M1.txt", "fiambreria letra M2.txt", "fiambreria letra M1 (1).txt"])
        texto = self.mensajes[-1]["text"]
        for dato in ("3 productos", "PLU 74 · 00227 JAMÓN PAVO", "letra M1", "Precio $10.790", "SALCHICHON"):
            self.assertIn(dato, texto)
        confirmar = self.boton("Confirmar")
        await self.apretar(confirmar)
        self.assertEqual(self.mensajes[-1]["text"].count("✅"), 3)
        self.assertEqual(self.cargas()[0]["articulos"][0], {
            "codigo": "00227", "balanza": "fiambreria", "plu": "74", "precio": 10790, "ocupado_por": ""})
        await self.apretar(confirmar)
        self.assertEqual(len(self.cargas()), 1)
        self.assertEqual(self.carpetas(), [])

    async def test_occupied_plu_is_shown_before_replacing(self):
        await self.mandar(datos=self.linea(plu="169"))  # sin apretar el botón también sirve
        await self.revisar()
        self.assertIn("Hoy el PLU 169 es JAMON ($7.841): se va a REEMPLAZAR", self.mensajes[-1]["text"])
        await self.apretar(self.boton("Confirmar"))
        self.assertEqual(self.cargas()[0]["articulos"][0]["ocupado_por"], "JAMON")

    async def test_product_already_in_the_scale_is_explained(self):
        await self.mandar(datos=self.linea(plu="500", codigo="00469", nombre="JAMON"))
        await self.revisar()
        self.assertIn("ya está en el PLU 169", self.mensajes[-1]["text"])
        self.assertIn("quedarán los dos", self.mensajes[-1]["text"])
        await self.apretar(self.boton("Cancelar"))
        await self.mandar(datos=self.linea(plu="169", codigo="00469", nombre="JAMON"))
        await self.revisar()
        self.assertIn("Ya está en ese PLU a $7.841", self.mensajes[-1]["text"])
        self.assertNotIn("⚠️", self.mensajes[-1]["text"])

    async def test_later_file_cancels_the_previous_confirmation(self):
        await self.mandar()
        await self.revisar()
        vieja = self.boton("Confirmar")
        await self.mandar("fiambreria letra M2.txt", self.linea("57", "6500", "00021", "SALCHICHON"))
        await self.apretar(vieja)
        self.assertEqual(self.cargas(), [])
        await self.revisar()
        self.assertIn("2 productos", self.mensajes[-1]["text"])

    async def test_file_arriving_during_the_review_is_not_left_out(self):
        self.caso(consultar_plus="lento")
        await self.mandar()
        await asyncio.gather(self.bot.plus[20]["espera"])
        await self.mandar("fiambreria letra M2.txt", self.linea("57", "6500", "00021", "SALCHICHON"))
        await self.revisar()
        con_botones = [m for m in self.mensajes if "reply_markup" in m]
        self.assertEqual(len(con_botones), 1)
        self.assertIn("2 productos", con_botones[0]["text"])

    async def test_wrong_files_load_nothing(self):
        for nombre, datos, motivo in (
                ("campos letra M1.txt", None, "no es un archivo de PLU"),
                ("..\\fiambreria letra X.txt", None, "no es un archivo de PLU"),
                ("fiambreria letra M1.txt", b"roto\r\n", "datos que no corresponden"),
                ("fiambreria letra M1.txt", b"x" * 300000, "demasiado grande")):
            with self.subTest(nombre):
                await self.mandar(nombre, datos)
                await self.revisar()
                self.assertIn(motivo, self.mensajes[-1]["text"])
                self.assertIn("No se cargó nada", self.mensajes[-1]["text"])
                self.assertEqual(self.carpetas(), [])
        await self.mandar()
        await self.mandar("carniceria letra M1.txt")
        self.assertIn("una balanza a la vez", self.mensajes[-1]["text"])
        self.assertEqual((self.bot.plus, self.cargas()), ({}, []))

    async def test_only_the_sender_can_confirm_and_cancel_deletes_files(self):
        await self.mandar()
        await self.revisar()
        confirmar = self.boton("Confirmar")
        await self.apretar(confirmar, chat=11, user=21)
        await self.mandar(chat=99, user=99)
        await self.apretar(self.boton_de(10, "Cancelar"))
        await self.apretar(confirmar)
        self.assertEqual((self.cargas(), self.carpetas()), ([], []))

    def boton_de(self, chat, texto):
        self.mensajes.append(next(m for m in reversed(self.mensajes)
                                  if m["chat_id"] == chat and "reply_markup" in m))
        return self.boton(texto)

    async def test_failures_are_explained_and_never_repeated(self):
        for caso, texto in (("error", "❌"), ("incierto", "NO SE SABE"), ("sin_respuesta", "NO SE SABE"),
                            ("ocupado", "no se ingresó")):
            with self.subTest(caso):
                self.caso(cargar_plus=caso)
                antes = len(self.cargas())
                await self.mandar()
                await self.revisar()
                await self.apretar(self.boton("Confirmar"))
                self.assertIn(texto, self.mensajes[-1]["text"])
                self.assertNotIn("reply_markup", self.mensajes[-1])
                self.assertEqual(len(self.cargas()), antes + 1)

    async def test_product_that_cannot_be_loaded_has_no_confirm_button(self):
        self.caso(consultar_plus="no_se_puede")
        await self.mandar()
        await self.revisar()
        self.assertIn("no se puede cargar", self.mensajes[-1]["text"])
        self.assertNotIn("reply_markup", self.mensajes[-1])

    async def test_previous_program_is_explained(self):
        r = balanza._explicar_plu({"estado": "pedido_malo", "articulos": [],
                                   "mensaje": "La acción debe ser consultar o cambiar."})
        self.assertIn("Reemplázalo por el nuevo", r["mensaje"])

    def test_phone_that_changes_spaces_keeps_a_valid_name(self):
        self.assertEqual(balanza.destino_plu(self.carpeta, "fiambreria_letra_M1_(2).txt").name,
                         "fiambreria letra M1.txt")


class CicloBalanzaTests(BalanzaBase):
    productos = {"A019023": {"nombre": "JAMON COCIDO", "balanza": "00469"},
                 "A014819": {"nombre": "PAPEL"}}

    async def _ciclo(self, confirmados, sync_ok=True, subida_ok=True, argumentos=("menu.py", "--auto", "--shutdown")):
        filas = [(c, str(p), "") for c, p in confirmados.items()]

        async def subir():
            menu.upload_precios.ULTIMOS_PRECIOS_CONFIRMADOS = dict(confirmados)
            menu._resultados_operacion.append({"nombre": "Upload Precios", "ok": subida_ok, "detalle": ""})
            return subida_ok

        async def sincronizar(*_modulos):
            self.assertEqual(self.pedidos(), [])  # la balanza va siempre al final
            menu.upload_precios.ULTIMOS_PRECIOS_CONFIRMADOS = {}
            menu._resultados_operacion.append({"nombre": "Sync", "ok": sync_ok, "detalle": ""})
            return [("Sync", sync_ok)]

        resumen = {"total": len(filas), "ok": len(filas), "fallidos": [], "filas_precios": filas}
        with patch.object(menu, "run_upload", subir), patch.object(menu, "_sincronizar", sincronizar), \
             patch.object(menu, "trabajo_exclusivo", libre), \
             patch.object(menu, "_recargar_credenciales_para_ejecucion"), \
             patch.object(menu.upload_precios, "ULTIMOS_PRECIOS_CONFIRMADOS", {}), \
             patch.object(menu.upload_precios, "ULTIMO_RESULTADO_PRECIOS", resumen), \
             patch.object(menu.upload_precios, "detalles_productos_para_vista_previa",
                          side_effect=lambda _codigos: self.productos), \
             patch.object(menu.sys, "argv", list(argumentos)), \
             patch.object(menu.telegram_bot, "guardar_estado") as estado, \
             patch.object(menu.telegram_bot, "actualizar_etapa"), \
             patch.object(menu.telegram_bot, "avisar_revision_balanza", new_callable=AsyncMock) as revisar, \
             patch.object(menu.telegram_bot, "enviar", new_callable=AsyncMock) as enviar, \
             redirect_stdout(StringIO()):
            ok = await menu.ejecutar_operacion("Ciclo programado", menu.run_completo, origen="Programado")
        self.revisar = [c.args[0] for c in revisar.await_args_list]
        self.estado = estado.call_args.args[0]
        return ok, "\n".join(c.args[0] for c in enviar.await_args_list)

    async def test_confirmed_prices_reach_the_scale_after_sync(self):
        ok, mensaje = await self._ciclo({"00469": 7990, "A014819": 990})
        self.assertTrue(ok)
        self.assertIn("completado con éxito", mensaje)
        self.assertIn("✅ 00469 JAMON", mensaje)
        self.assertEqual([a["codigo"] for a in self.pedidos()[0]["articulos"]], ["00469"])
        self.assertFalse(self.pedidos()[1]["tivendo"])
        self.assertEqual(self.revisar, [])

    async def test_tivendo_code_is_translated_to_the_scale_code(self):
        ok, mensaje = await self._ciclo({"A019023": 7990, "A014819": 990, "P000631": 5000})
        self.assertTrue(ok)
        self.assertIn("A019023 | JAMON COCIDO | $7.990", mensaje)
        self.assertIn("✅ 00469 JAMON", mensaje)
        self.assertEqual([(p["accion"], [a["codigo"] for a in p["articulos"]]) for p in self.pedidos()],
                         [("consultar", ["00469"]), ("cambiar", ["00469"])])
        self.assertNotIn("No pude saber", mensaje)

    async def test_code_missing_in_the_catalog_is_told(self):
        for precios in ({"A019023": 7990, "A999999": 990}, {"A999999": 990}):
            with self.subTest(precios):
                (self.carpeta / "pedidos.jsonl").unlink(missing_ok=True)
                ok, mensaje = await self._ciclo(precios)
                self.assertTrue(ok)
                self.assertIn("No pude saber si son de balanza (no están en el listado de artículos): A999999.",
                              mensaje)

    async def test_other_branch_is_silent_when_nothing_is_from_the_scales(self):
        self.sucursal = "CANTERA"
        _, mensaje = await self._ciclo({"A014819": 990, "A999999": 990})
        self.assertNotIn("alanza", mensaje)

    async def test_scale_problem_keeps_pc_on_without_blaming_the_upload(self):
        for caso, pendiente in (("error", True), ("incierto", False), ("sin_respuesta", False),
                                ("sin_pantalla", True), ("ocupado", True)):
            with self.subTest(caso):
                (self.carpeta / "pedidos.jsonl").unlink(missing_ok=True)
                self.caso(cambiar=caso)
                ok, mensaje = await self._ciclo({"00469": 7990})
                self.assertFalse(ok)  # modo_automatico no apaga
                self.assertEqual(self.estado, "Falta la balanza")
                self.assertIn("los precios se subieron y sincronizaron", mensaje)
                self.assertIn("El PC no se apagará", mensaje)
                self.assertNotIn("otra etapa del ciclo falló", mensaje)
                self.assertEqual(len([p for p in self.pedidos() if p["accion"] == "cambiar"]), 1)
                self.assertEqual(self.revisar, [[{"codigo": "00469", "precio": 7990}]] if pendiente else [])

    async def test_big_change_waits_for_a_person(self):
        ok, mensaje = await self._ciclo({"00469": 15000})
        self.assertFalse(ok)
        self.assertEqual([p["accion"] for p in self.pedidos()], ["consultar"])
        self.assertIn("sin cambiar, $7.841 → $15.000", mensaje)
        self.assertEqual(self.revisar, [[{"codigo": "00469", "precio": 15000}]])

    async def test_failed_consultation_is_reported(self):
        self.caso(consultar="error")
        ok, mensaje = await self._ciclo({"00469": 7990})
        self.assertFalse(ok)
        self.assertIn("No encontré los productos", mensaje)

    async def test_nothing_for_the_scales_is_silent(self):
        ok, mensaje = await self._ciclo({"00999": 990, "A014819": 990})
        self.assertTrue(ok)
        self.assertNotIn("alanza", mensaje)

    async def test_other_branch_or_pc_without_program_is_told_but_not_a_failure(self):
        self.sucursal = "CANTERA"
        ok, mensaje = await self._ciclo({"00469": 7990})
        self.assertTrue(ok)
        self.assertIn("No se tocaron", mensaje)
        self.assertEqual(self.pedidos(), [])

    async def test_sync_failure_still_reports_failure(self):
        ok, mensaje = await self._ciclo({"00469": 7990}, sync_ok=False)
        self.assertFalse(ok)
        self.assertEqual(self.estado, "Falló")
        self.assertIn("✅ 00469 JAMON", mensaje)

    async def test_cancelling_during_the_change_is_uncertain(self):
        self.caso(cambiar="lento")
        tarea = asyncio.create_task(self._ciclo({"00469": 7990}))
        for _ in range(200):
            if any(p["accion"] == "cambiar" for p in self.pedidos()):
                break
            await asyncio.sleep(0.05)
        tarea.cancel()
        ok, mensaje = await tarea
        self.assertFalse(ok)
        self.assertIn("NO SE SABE", mensaje)
        await self.esperar_respuesta()  # el programa falso sigue: termina antes de borrar su carpeta


if __name__ == "__main__":
    unittest.main()
