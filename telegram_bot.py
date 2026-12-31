"""Control remoto y avisos de MHSync mediante un chat privado de Telegram."""

import asyncio
import json
import os
import secrets
import shutil
import socket
import subprocess
import time
import urllib.request
import urllib.parse
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

import balanza
from app_paths import USER_DATA_DIR
from trabajo_lock import configuracion_telegram_exclusiva


CONFIG_FILE = USER_DATA_DIR / "telegram_bot.json"
VINCULACION_FILE = USER_DATA_DIR / "telegram_vinculacion.json"
STATE_FILE = USER_DATA_DIR / "telegram_estado.json"
CONTROL_FILE = USER_DATA_DIR / "telegram_control.json"
STOP_FILE = USER_DATA_DIR / "telegram_detener.json"
LOG_FILE = USER_DATA_DIR / "telegram_bot.log"
ARCHIVOS_DIR = USER_DATA_DIR / "telegram_precios"
MAX_EXCEL_BYTES = 20 * 1024 * 1024
SEGUNDOS_CONFIRMAR_BALANZA = 600
SEGUNDOS_JUNTAR_PLU = 3  # Telegram entrega por separado los archivos enviados juntos
COMMANDS = {
    "articulos": ("Sync Artículos", "articulos"),
    "packs": ("Sync Packs", "packs"),
    "precios": ("Sync Precios", "precios"),
    "todo": ("Sync Todo", "todo"),
    "art_precios": ("Sync Artículos + Precios", "art_precios"),
    "packs_precios": ("Sync Packs + Precios", "packs_precios"),
}


def _guardar_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporal = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporal.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporal.replace(path)


def cargar_config():
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if (data.get("token") and isinstance(data.get("chat_id"), int)
                and (data.get("modo") == "avisos" or isinstance(data.get("user_id"), int))):
            return data
    except (OSError, ValueError, TypeError):
        pass
    return None


def destinatarios(config):
    """Devuelve los chats autorizados, incluidos los de instalaciones antiguas."""
    ids = ([usuario["chat_id"] for usuario in config["usuarios"]]
           if config.get("usuarios") else config.get("chat_ids") or [config["chat_id"]])
    return list(dict.fromkeys(ids))


def usuarios_autorizados(config):
    return config.get("usuarios") or [{"chat_id": config["chat_id"],
                                       "user_id": config["user_id"],
                                       "nombre": config.get("nombre_usuario", "Cuenta principal")}]


def _modificar_config(cambio, alternativa=None):
    """Actualiza la configuración sin pisar cambios hechos por otro proceso."""
    for _ in range(20):
        with configuracion_telegram_exclusiva() as libre:
            if libre:
                actual = cargar_config() or alternativa
                if not actual:
                    return None
                resultado = cambio(actual)
                if resultado is not False:
                    _guardar_json(CONFIG_FILE, actual)
                return actual if resultado is not False else None
        time.sleep(0.05)
    raise OSError("No se pudo bloquear la configuración de Telegram")


def eliminar_cuenta(user_id):
    """Elimina una cuenta; conserva siempre al menos una con acceso."""
    def cambio(config):
        if config.get("modo") == "avisos":
            return False
        usuarios = usuarios_autorizados(config)
        restantes = [u for u in usuarios if u["user_id"] != user_id]
        if len(restantes) == len(usuarios) or not restantes:
            return False
        config["usuarios"] = restantes
        config["chat_ids"] = [u["chat_id"] for u in restantes]
        config["chat_id"] = restantes[0]["chat_id"]
        config["user_id"] = restantes[0]["user_id"]
        config["nombre_usuario"] = restantes[0].get("nombre", "")
        return True

    return _modificar_config(cambio) is not None


def crear_invitacion():
    codigo = secrets.token_hex(4).upper()
    _guardar_json(VINCULACION_FILE, {"codigo": codigo,
                                      "vence": datetime.now().timestamp() + 600})
    return codigo


def mostrar_qr_invitacion(bot_username, codigo):
    """Muestra un enlace de invitación escaneable sin incluir el token del bot."""
    import re
    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", bot_username or ""):
        return False
    enlace = f"https://t.me/{bot_username}?start=vincular_{codigo}"
    print(f"  Enlace para abrir el bot: {enlace}")
    try:
        import qrcode
        qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L,
                           box_size=1, border=2)
        qr.add_data(enlace)
        qr.make(fit=True)
        print("  Escanea este QR con la cámara del celular y pulsa Iniciar:")
        matriz = qr.get_matrix()
        colores = {
            (False, False): "\x1b[97;107m▀",
            (True, True): "\x1b[30;40m▀",
            (True, False): "\x1b[30;107m▀",
            (False, True): "\x1b[97;40m▀",
        }
        for indice in range(0, len(matriz), 2):
            arriba = matriz[indice]
            abajo = matriz[indice + 1] if indice + 1 < len(matriz) else [False] * len(arriba)
            print("  " + "".join(colores[superior, inferior]
                                 for superior, inferior in zip(arriba, abajo)) + "\x1b[0m")
    except ImportError:
        print("  El QR no está disponible en esta instalación; usa el enlace.")
    return True


def copiar_comando_vinculacion(codigo):
    """Deja el comando listo para pegar sin usar Ctrl+C dentro de la consola."""
    if os.name != "nt":
        return False
    try:
        resultado = subprocess.run(
            ["clip.exe"], input=f"/vincular {codigo}", text=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return resultado.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def guardar_estado(estado, **datos):
    if estado == "En curso":
        datos.setdefault("pid", os.getpid())
    _guardar_json(STATE_FILE, {"estado": estado, "fecha": datetime.now().isoformat(timespec="seconds"), **datos})


def actualizar_etapa(fuente, etapa):
    """Actualiza el avance consultable sin enviar mensajes adicionales."""
    actual = cargar_estado()
    if actual.get("estado") != "En curso" or actual.get("pid") != os.getpid():
        return
    actual["fuente"] = fuente
    actual["etapa"] = etapa
    actual["etapa_desde"] = datetime.now().strftime("%H:%M:%S")
    try:
        _guardar_json(STATE_FILE, actual)
    except OSError:
        pass  # El seguimiento no debe impedir la tarea principal.


def cargar_estado():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"estado": "Sin ejecuciones registradas"}


def cargar_control():
    try:
        return json.loads(CONTROL_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def registrar_proceso(version=None):
    run_id = uuid.uuid4().hex
    _guardar_json(CONTROL_FILE, {"pid": os.getpid(), "run_id": run_id,
                                "version": version})
    return run_id


def solicitar_detencion(run_id):
    _guardar_json(STOP_FILE, {"run_id": run_id})


def detencion_solicitada(run_id):
    try:
        return json.loads(STOP_FILE.read_text(encoding="utf-8")).get("run_id") == run_id
    except (OSError, ValueError):
        return False


def limpiar_control(run_id):
    if cargar_control().get("run_id") == run_id:
        CONTROL_FILE.unlink(missing_ok=True)
    if detencion_solicitada(run_id):
        STOP_FILE.unlink(missing_ok=True)


def _api_sync(token, metodo, payload, timeout=35):
    url = f"https://api.telegram.org/bot{token}/{metodo}"
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.load(response)
    except Exception:
        # urllib incluye el token en la URL de algunos errores: no propagarlo.
        raise RuntimeError("No se pudo conectar con Telegram; revisa internet y el token") from None
    if not result.get("ok"):
        raise RuntimeError("Telegram rechazó la solicitud; revisa la configuración del bot")
    return result.get("result")


async def api(token, metodo, payload=None, timeout=35):
    return await asyncio.to_thread(_api_sync, token, metodo, payload or {}, timeout)


async def configurar_acceso_menu(token):
    """Deja /menu a mano junto al cuadro de escritura del chat."""
    await api(token, "setMyCommands", {"commands": [
        {"command": "menu", "description": "Abrir opciones de MHSync"},
    ]})
    await api(token, "setChatMenuButton", {"menu_button": {"type": "commands"}})


def teclado():
    return {"inline_keyboard": [
        [{"text": "1. Subir precios (Excel)", "callback_data": "excel_upload"}],
        [{"text": "Artículos", "callback_data": "articulos"},
         {"text": "Packs", "callback_data": "packs"}],
        [{"text": "Precios", "callback_data": "precios"},
         {"text": "Sync todo", "callback_data": "todo"}],
        [{"text": "Artículos + Precios", "callback_data": "art_precios"},
         {"text": "Packs + Precios", "callback_data": "packs_precios"}],
        [{"text": "8. Completo manual (Excel)", "callback_data": "excel_completo"}],
        [{"text": "9. Programar precios (Excel)", "callback_data": "excel_programar"}],
        [{"text": "10. Ajustar stock negativo", "callback_data": "stock_negativo"}],
        [{"text": "Cambiar precio balanza", "callback_data": "balanza"}],
        [{"text": "Ingresar PLU nuevo", "callback_data": "plu"}],
        [{"text": "Ver estado", "callback_data": "estado"}],
        [{"text": "Configuración", "callback_data": "configuracion"}],
    ]}


def teclado_configuracion():
    return {"inline_keyboard": [
        [{"text": "Cambiar sucursal", "callback_data": "sucursales"}],
        [{"text": "Editar acceso Tivendo", "callback_data": "cred_tivendo"}],
        [{"text": "Editar acceso Mercadohouse", "callback_data": "cred_mercadohouse"}],
        [{"text": "Volver", "callback_data": "menu"}],
    ]}


def teclado_sucursales():
    import config as sucursales
    activa = sucursales.sucursal_activa()["key"]
    filas = [[{"text": f"{'✅ ' if key == activa else ''}{data['nombre']}",
               "callback_data": f"sucursal:{key}"}]
             for key, data in sucursales.SUCURSALES.items()]
    filas.append([{"text": "Volver a Configuración", "callback_data": "configuracion"}])
    return {"inline_keyboard": filas}


def teclado_confirmar_excel(identificador):
    return {"inline_keyboard": [
        [{"text": "Confirmar", "callback_data": f"excel_confirmar:{identificador}"},
         {"text": "Cancelar", "callback_data": f"excel_cancelar:{identificador}"}],
    ]}


def texto_menu():
    import config as sucursales
    return (f"Sucursal: {sucursales.sucursal_activa()['nombre']}\n"
            "Elige qué quieres hacer con MHSync:")


def _balanza_del_archivo(ruta):
    return balanza.ARCHIVO_PLU.fullmatch(Path(ruta).name)[2].casefold()


def partir_mensaje(lineas, max_caracteres=3900):
    """Conserva todas las filas de una lista larga dentro del límite de Telegram."""
    mensajes = []
    actual = []
    largo = 0
    for linea in lineas:
        while len(linea) > max_caracteres:
            if actual:
                mensajes.append("\n".join(actual))
                actual, largo = [], 0
            mensajes.append(linea[:max_caracteres])
            linea = linea[max_caracteres:]
        if largo + len(linea) + 1 > max_caracteres and actual:
            mensajes.append("\n".join(actual))
            actual, largo = [], 0
        actual.append(linea)
        largo += len(linea) + 1
    if actual:
        mensajes.append("\n".join(actual))
    return mensajes


def _boton_revisar_balanza(articulos):
    identificador = balanza.guardar_revision(articulos)
    return {"inline_keyboard": [[{"text": "Revisar balanza",
                                  "callback_data": f"balanza_revisar:{identificador}"}]]}


async def avisar_revision_balanza(articulos):
    """Ofrece confirmar por Telegram los precios que no se cambiaron solos en la balanza."""
    config = cargar_config()
    if not config or not articulos:
        return False
    cantidad = "1 código" if len(articulos) == 1 else f"{len(articulos)} códigos"
    texto = f"Falta revisar la balanza ({cantidad})."
    if config.get("modo") == "avisos":  # el bot está en otro PC: aquí nadie recibiría el botón
        return await enviar(texto + " Hazlo con el programa de balanzas de este PC.", config)
    return await enviar(f"PC: {socket.gethostname()}\n{texto} Puedes hacerlo desde aquí "
                        f"durante {balanza.HORAS_REVISION} horas.",
                        config, botones=_boton_revisar_balanza(articulos))


async def enviar(texto, config=None, botones=False):
    config = config or cargar_config()
    if not config:
        return False
    prefijo = f"PC: {socket.gethostname()}\n" if not botones else ""
    enviado = False
    error = None
    for chat_id in destinatarios(config):
        payload = {"chat_id": chat_id, "text": (prefijo + texto)[:4096]}
        if botones:
            payload["reply_markup"] = (botones if isinstance(botones, dict)
                                       else teclado_configuracion() if botones == "configuracion"
                                       else teclado_sucursales() if botones == "sucursales"
                                       else teclado())
        for intento in range(3):
            try:
                await api(config["token"], "sendMessage", payload)
                enviado = True
                break
            except RuntimeError as exc:
                error = exc
                if intento < 2:
                    await asyncio.sleep(2)
    if not enviado and error:
        raise error
    return enviado


def _descargar_archivo_telegram(token, ruta_remota, destino):
    """Descarga con límite de tamaño, sin exponer el token en errores o rutas."""
    url = f"https://api.telegram.org/file/bot{token}/{urllib.parse.quote(ruta_remota, safe='/')}"
    try:
        with urllib.request.urlopen(url, timeout=90) as respuesta, destino.open("wb") as salida:
            total = 0
            while bloque := respuesta.read(1024 * 1024):
                total += len(bloque)
                if total > MAX_EXCEL_BYTES:
                    raise ValueError("El Excel supera los 20 MB permitidos por Telegram")
                salida.write(bloque)
    except ValueError:
        destino.unlink(missing_ok=True)
        raise
    except Exception:
        destino.unlink(missing_ok=True)
        raise RuntimeError("No se pudo descargar el Excel desde Telegram") from None


async def recibir_excel(config, documento):
    """Recibe solo un .xlsx del chat vinculado y devuelve ruta local validada."""
    nombre = Path(documento.get("file_name") or "").name
    if not nombre.lower().endswith(".xlsx"):
        raise ValueError("Envía el archivo de precios como documento .xlsx")
    if int(documento.get("file_size") or 0) > MAX_EXCEL_BYTES:
        raise ValueError("El Excel supera los 20 MB permitidos por Telegram")
    info = await api(config["token"], "getFile", {"file_id": documento["file_id"]})
    ruta_remota = (info or {}).get("file_path")
    if not ruta_remota:
        raise ValueError("Telegram no entregó el archivo; vuelve a enviarlo")
    ARCHIVOS_DIR.mkdir(parents=True, exist_ok=True)
    destino = ARCHIVOS_DIR / f"precios_{uuid.uuid4().hex}.xlsx"
    try:
        await asyncio.to_thread(_descargar_archivo_telegram, config["token"], ruta_remota, destino)
        with zipfile.ZipFile(destino) as contenido:
            if sum(item.file_size for item in contenido.infolist()) > 100 * 1024 * 1024:
                raise ValueError("El Excel descomprimido es demasiado grande")
        import upload_precios
        total, filas = upload_precios.resumen_excel_precios(destino)
        if total < 1:
            raise ValueError("El Excel no contiene precios")
        errores = upload_precios.validar_encabezado_precios(filas)
        errores += upload_precios.validar_estructura_precios(filas)
        if errores:
            raise ValueError(f"Excel inválido: {errores[0]}")
        return destino, total, filas
    except Exception:
        destino.unlink(missing_ok=True)
        raise


async def configurar(leer_token):
    print("\n  CONFIGURAR TELEGRAM")
    print("  Crea tu bot con @BotFather y copia su token.")
    try:
        token = leer_token("  Token del bot (no se mostrará): ").strip()
    except KeyboardInterrupt:
        print("\n  Vinculación cancelada.")
        return False
    if not token:
        print("  Cancelado.")
        return False
    try:
        info = await api(token, "getMe", timeout=10)
    except asyncio.CancelledError:
        tarea = asyncio.current_task()
        if tarea:
            tarea.uncancel()
        print("\n  Vinculación cancelada.")
        return False
    except RuntimeError as exc:
        print(f"  {exc}")
        return False
    codigo = secrets.token_hex(3).upper()
    print(f"  Bot comprobado: @{info.get('username', 'sin_nombre')}")
    print(f"  En Telegram, abre ese bot y envíale: /vincular {codigo}")
    if copiar_comando_vinculacion(codigo):
        print("  El comando ya está copiado. Pégalo en Telegram con Ctrl+V.")
    mostrar_qr_invitacion(info.get("username", ""), codigo)
    print("  Esperando el mensaje durante dos minutos...")
    limite = asyncio.get_running_loop().time() + 120
    offset = None
    while asyncio.get_running_loop().time() < limite:
        try:
            params = {"timeout": 3, "allowed_updates": ["message"]}
            if offset is not None:
                params["offset"] = offset
            updates = await api(token, "getUpdates", params, timeout=6)
        except asyncio.CancelledError:
            tarea = asyncio.current_task()
            if tarea:
                tarea.uncancel()
            print("\n  Vinculación cancelada.")
            return False
        except RuntimeError as exc:
            print(f"  {exc}")
            return False
        for update in updates:
            offset = update["update_id"] + 1
            message = update.get("message") or {}
            chat = message.get("chat") or {}
            sender = message.get("from") or {}
            if message.get("text", "").strip().upper() not in (
                    f"/VINCULAR {codigo}", f"/START VINCULAR_{codigo}"):
                continue
            if chat.get("type") != "private" or not isinstance(sender.get("id"), int):
                continue
            nombre = sender.get("first_name") or "usuario"
            print(f"  Solicitud recibida de {nombre} (ID {sender['id']}).")
            try:
                confirmado = input("  ¿Vincular este chat? (s/n): ").strip().lower() == "s"
            except KeyboardInterrupt:
                confirmado = False
            if not confirmado:
                print("  Cancelado.")
                return False
            config = {"token": token, "chat_id": chat["id"], "user_id": sender["id"],
                      "nombre_usuario": nombre,
                      "offset": offset, "bot_username": info.get("username", "")}
            _guardar_json(CONFIG_FILE, config)
            await enviar("MHSync vinculado.\n" + texto_menu(), config, botones=True)
            print("  Bot vinculado. El token queda guardado solo en este equipo.")
            return True
    print("  Se agotó el tiempo. Vuelve a configurar cuando quieras.")
    return False


async def configurar_solo_avisos(leer_token, leer_id):
    """Vincula un PC adicional para enviar avisos sin consumir órdenes del bot."""
    print("\n  ESTE PC SOLO ENVIARÁ AVISOS")
    print("  En el PC que controla el bot, consulta el ID del chat en Telegram.")
    token = leer_token("  Token del mismo bot (no se mostrará): ").strip()
    if not token:
        print("  Cancelado.")
        return False
    chat_texto = leer_id("  ID de cada chat autorizado (separados por coma): ").strip()
    partes = [parte.strip() for parte in chat_texto.split(",")]
    if not partes or not all(parte.isdecimal() for parte in partes):
        print("  Cada ID del chat debe ser un número.")
        return False
    chat_ids = list(dict.fromkeys(int(parte) for parte in partes))
    try:
        await api(token, "getMe")
        for chat_id in chat_ids:
            chat = await api(token, "getChat", {"chat_id": chat_id})
            if chat.get("type") != "private":
                print("  Cada ID debe corresponder a un chat privado con el bot.")
                return False
        config = {"token": token, "chat_id": chat_ids[0],
                  "chat_ids": chat_ids, "modo": "avisos"}
        for chat_id in chat_ids:
            await enviar("✅ MHSync conectado para enviar avisos desde este PC.",
                         {"token": token, "chat_id": chat_id})
    except RuntimeError as exc:
        print(f"  {exc}")
        return False
    _guardar_json(CONFIG_FILE, config)
    print("  Listo. Este PC avisará al programar y al terminar; no recibirá órdenes del bot.")
    return True


class Bot:
    def __init__(self, config, ejecutar, debe_detener=None,
                 actualizar_credenciales=None, cambiar_sucursal=None, ejecutar_excel=None,
                 programar_excel=None, ejecutar_stock=None,
                 consultar_balanza=None, cambiar_balanza=None,
                 consultar_plus=None, cargar_plus=None):
        self.config = config
        self.ejecutar = ejecutar
        self.offset = config.get("offset")
        self.trabajo = None
        self.detener = asyncio.Event()
        self.debe_detener = debe_detener or (lambda: False)
        self.actualizar_credenciales = actualizar_credenciales
        self.cambiar_sucursal = cambiar_sucursal
        self.ejecutar_excel = ejecutar_excel
        self.programar_excel = programar_excel
        self.ejecutar_stock = ejecutar_stock
        self.edicion = None
        self.excel_pendiente = None
        self.stock_pendiente = None
        self.consultar_balanza = consultar_balanza
        self.cambiar_balanza = cambiar_balanza
        self.balanzas = {}  # user_id -> pedido de balanza que espera a esa persona
        self.consultar_plus = consultar_plus
        self.cargar_plus = cargar_plus
        self.plus = {}  # user_id -> archivos de PLU que está enviando esa persona

    def parar(self):
        self.detener.set()
        if self.stock_pendiente and not self.stock_pendiente["future"].done():
            self.stock_pendiente["future"].set_result(False)

    async def _respuesta(self, texto, botones=False):
        await enviar(texto, self.config, botones)

    async def _respuesta_a(self, chat_id, texto, botones=None):
        payload = {"chat_id": chat_id, "text": texto[:4096]}
        if botones:
            payload["reply_markup"] = botones
        await api(self.config["token"], "sendMessage", payload)

    async def _confirmar_stock(self, items, omitidos, chat_id, user_id):
        identificador = secrets.token_hex(4)
        futuro = asyncio.get_running_loop().create_future()
        pendiente = {"id": identificador, "chat_id": chat_id,
                     "user_id": user_id, "future": futuro}
        self.stock_pendiente = pendiente
        try:
            import config as sucursales
            articulo = "artículo" if len(items) == 1 else "artículos"
            lineas = [f"Sucursal: {sucursales.sucursal_activa()['nombre']}",
                      f"Se ajustarán {len(items)} {articulo} con stock negativo."]
            if omitidos:
                omitido = "artículo fue omitido" if len(omitidos) == 1 else "artículos fueron omitidos"
                lineas.append(f"{len(omitidos)} {omitido} y no se ajustarán. Revisa el registro del PC.")
            lineas.append("¿Confirmas el ajuste?")
            await self._respuesta_a(chat_id, "\n".join(lineas), botones={"inline_keyboard": [
                [{"text": "Confirmar ajuste", "callback_data": f"stock_aplicar:{identificador}"},
                 {"text": "Cancelar", "callback_data": f"stock_cancelar:{identificador}"}]
            ]})
            return bool(await asyncio.wait_for(futuro, timeout=600))
        except asyncio.TimeoutError:
            await self._respuesta_a(chat_id, "Tiempo de confirmación agotado. No se modificó el stock.")
            return False
        finally:
            if self.stock_pendiente is pendiente:
                self.stock_pendiente = None

    async def _iniciar_stock(self, chat_id, user_id):
        if not self.ejecutar_stock:
            await self._respuesta_a(chat_id, "El ajuste de stock no está disponible en este PC.")
            return
        if self.trabajo and not self.trabajo.done():
            await self._respuesta_a(chat_id, "Ya hay una tarea en curso. Usa Estado para consultarla.")
            return
        await self._respuesta_a(chat_id, "Revisando stock negativo. Te diré cuántos artículos se ajustarían antes de confirmar.")
        async def ejecutar():
            async def confirmar(items, omitidos):
                return await self._confirmar_stock(items, omitidos, chat_id, user_id)
            return await self.ejecutar_stock(confirmar)
        self.trabajo = asyncio.create_task(ejecutar())
        def terminado(tarea):
            try:
                tarea.result()
            except asyncio.CancelledError:
                asyncio.create_task(self._respuesta_a(chat_id, "El ajuste se interrumpió. Revisa el estado en el PC."))
            except Exception:
                asyncio.create_task(self._respuesta_a(chat_id, "El ajuste falló. Revisa el diagnóstico en el PC."))
        self.trabajo.add_done_callback(terminado)

    # ── Precios de balanza ─────────────────────────────────
    async def _responder_lineas(self, chat_id, lineas, botones=None):
        """Envía todas las líneas; los botones van en el último mensaje."""
        partes = partir_mensaje(lineas)
        for numero, parte in enumerate(partes, 1):
            for intento in range(3):
                try:
                    await self._respuesta_a(chat_id, parte, botones if numero == len(partes) else None)
                    break
                except RuntimeError:
                    if intento == 2:
                        raise
                    await asyncio.sleep(2)

    async def _balanza_libre(self, chat_id):
        motivo = ("Cambiar precios de balanza no está disponible en este bot."
                  if not self.consultar_balanza or not self.cambiar_balanza
                  else await asyncio.to_thread(balanza.motivo_no_disponible))
        if not motivo and self.trabajo and not self.trabajo.done():
            motivo = "Ya hay una tarea en curso. Espera a que termine."
        if motivo:
            await self._respuesta_a(chat_id, motivo)
        return not motivo

    def _esperar_balanza(self, chat_id, user_id, etapa, **datos):
        pendiente = {"id": secrets.token_hex(4), "chat_id": chat_id, "etapa": etapa,
                     "vence": time.time() + SEGUNDOS_CONFIRMAR_BALANZA, **datos}
        self.balanzas[user_id] = pendiente
        return pendiente

    def _trabajar_balanza(self, chat_id, trabajo):
        self.trabajo = asyncio.create_task(trabajo)

        def terminado(tarea):
            if tarea.cancelled() or tarea.exception():
                asyncio.create_task(self._respuesta_a(
                    chat_id, "❌ El trabajo con la balanza se interrumpió. "
                             "Revisa el PC y una etiqueta antes de repetir."))

        self.trabajo.add_done_callback(terminado)

    async def _balanza_consultar(self, chat_id, user_id, articulos, tivendo,
                                 revision=False, confirmadas=None):
        """Busca los productos y pregunta. `confirmadas`: filas que ya se aceptaron y se reintentan."""
        consulta = await self.consultar_balanza(articulos, tivendo)
        if consulta["estado"] != "listo":
            botones = None
            if revision:
                botones = _boton_revisar_balanza(articulos)
            elif confirmadas:
                pendiente = self._esperar_balanza(chat_id, user_id, "reintentar", filas=confirmadas)
                botones = self._boton_reintentar(pendiente)
            await self._responder_lineas(chat_id, [f"❌ {consulta['mensaje']}"], botones)
            return
        filas = consulta["articulos"]
        if confirmadas:
            aceptadas = {balanza.clave(f): f for f in confirmadas}
            filas = [f for f in filas if balanza.clave(f) in aceptadas]
            normales = {"distinto_tivendo", "ya_tiene", "sin_confirmar", "varios_lugares"}
            if len(filas) == len(aceptadas) and all(
                    f["se_puede"]
                    and f["precio_balanza"] == aceptadas[balanza.clave(f)]["precio_balanza"]
                    and f["precio_nuevo"] == aceptadas[balanza.clave(f)]["precio_nuevo"]
                    and set(f["avisos_codigo"]) - normales
                    <= set(aceptadas[balanza.clave(f)]["avisos_codigo"])
                    for f in filas):
                await self._balanza_cambiar(chat_id, user_id, filas, tivendo)
                return
        grupos = {}
        for fila in filas:
            if fila["se_puede"] and fila["balanza"]:
                grupos.setdefault(balanza.clave(fila) if confirmadas else fila["codigo"], []).append(fila)
        no_se_puede = [f"• {f['codigo']} {f['nombre']}: {'. '.join(f['avisos']) or 'no se puede cambiar'}"
                       for f in filas if not (f["se_puede"] and f["balanza"])]
        if not grupos:
            await self._responder_lineas(chat_id, ["No hay nada que cambiar en las balanzas.", *no_se_puede])
            return
        await self._balanza_preguntar(chat_id, user_id, {
            "tivendo": tivendo, "no_se_puede": no_se_puede,
            "filas": [g[0] for g in grupos.values() if len(g) == 1],
            "dudas": [g for g in grupos.values() if len(g) > 1]})

    async def _balanza_preguntar(self, chat_id, user_id, datos):
        """Primero aclara los códigos que están en varios lugares; después pide confirmar."""
        if datos["dudas"]:
            pendiente = self._esperar_balanza(chat_id, user_id, "elegir", **datos)
            grupo = datos["dudas"][0]
            lineas = [f"{grupo[0]['codigo']} está en {len(grupo)} lugares. ¿Cuál cambio?"]
            for fila in grupo:
                lineas += ["", *balanza.lineas_fila(fila, ("varios_lugares",))]
            base = f"balanza_elegir:{pendiente['id']}:"
            botones = [[{"text": balanza.lugar(f), "callback_data": f"{base}{n}"}]
                       for n, f in enumerate(grupo)]
            botones.append([{"text": "Ambos" if len(grupo) == 2 else "Todos",
                             "callback_data": f"{base}todos"}])
        else:
            pendiente = self._esperar_balanza(chat_id, user_id, "confirmar", **datos)
            lineas = ["Revisa antes de confirmar:"]
            for fila in datos["filas"]:
                lineas += ["", *balanza.lineas_fila(fila, ("varios_lugares",))]
            if datos["no_se_puede"]:
                lineas += ["", "No se cambiarán:", *datos["no_se_puede"]]
            lineas += ["", ("Se cambiará en Tivendo y en la balanza."
                            if datos["tivendo"] else "Se cambiará solo en la balanza.")
                       + " Nadie debe usar el PC mientras trabaja."]
            botones = [[{"text": "Confirmar", "callback_data": f"balanza_confirmar:{pendiente['id']}"}]]
        botones[-1].append({"text": "Cancelar", "callback_data": f"balanza_cancelar:{pendiente['id']}"})
        await self._responder_lineas(chat_id, lineas, {"inline_keyboard": botones})

    @staticmethod
    def _boton_reintentar(pendiente):
        return {"inline_keyboard": [[{"text": "Reintentar balanza",
                                      "callback_data": f"balanza_reintentar:{pendiente['id']}"}]]}

    async def _balanza_cambiar(self, chat_id, user_id, filas, tivendo):
        resultado = await self.cambiar_balanza(filas, tivendo)
        hechas = resultado["articulos"]
        lineas = [balanza.linea_resultado(f) for f in hechas]
        if any(f["tivendo"] == "ok" for f in hechas):
            lineas.append("Para llevarlo a Mercadohouse, usa «Precios».")
        # Solo la balanza, y solo si es seguro que no recibió nada.
        reintentar = [f for f in hechas if f["resultado"] in ("sin_enviar", "rechazado")
                      and (not tivendo or f["tivendo"] in ("ok", "ya_estaba"))]
        botones = None
        if reintentar:
            botones = self._boton_reintentar(
                self._esperar_balanza(chat_id, user_id, "reintentar", filas=reintentar))
        await self._responder_lineas(chat_id, lineas, botones)

    async def _procesar_balanza(self, clave, chat_id, user_id):
        accion, _, resto = clave.partition(":")
        if accion == "balanza":
            self.balanzas.pop(user_id, None)
            if await self._balanza_libre(chat_id):
                self._esperar_balanza(chat_id, user_id, "texto")
                await self._respuesta_a(chat_id, "Escribe código y precio, un producto por línea. "
                                                 "Por ejemplo:\n00469 7840\n\nPara salir: /cancelar")
            return
        if accion == "balanza_revisar":
            if not await self._balanza_libre(chat_id):
                return
            articulos = balanza.tomar_revision(resto)
            if not articulos:
                await self._respuesta_a(chat_id, "Esa revisión ya se usó o venció.")
                return
            self.balanzas.pop(user_id, None)
            self._trabajar_balanza(chat_id, self._balanza_consultar(
                chat_id, user_id, articulos, tivendo=False, revision=True))
            return
        identificador, _, eleccion = resto.partition(":")
        pendiente = self.balanzas.get(user_id)
        etapa = {"balanza_elegir": "elegir", "balanza_confirmar": "confirmar",
                 "balanza_reintentar": "reintentar"}.get(accion)
        if (not pendiente or pendiente["id"] != identificador or pendiente["chat_id"] != chat_id
                or (accion != "balanza_cancelar" and pendiente["etapa"] != etapa)):
            await self._respuesta_a(chat_id, "Esta confirmación no está activa para tu cuenta.")
            return
        if accion == "balanza_cancelar":
            self.balanzas.pop(user_id)
            await self._respuesta_a(chat_id, "Cancelado. No se cambió ningún precio.")
            return
        if pendiente["vence"] < time.time():
            self.balanzas.pop(user_id)
            await self._respuesta_a(chat_id, "La confirmación venció. No se cambió nada; pídelo de nuevo.")
            return
        if accion == "balanza_elegir":
            grupo = pendiente["dudas"][0]
            if eleccion != "todos" and not (eleccion.isdecimal() and int(eleccion) < len(grupo)):
                return
            elegidas = grupo if eleccion == "todos" else [grupo[int(eleccion)]]
            await self._balanza_preguntar(chat_id, user_id, {
                "tivendo": pendiente["tivendo"], "no_se_puede": pendiente["no_se_puede"],
                "filas": pendiente["filas"] + elegidas, "dudas": pendiente["dudas"][1:]})
            return
        if not await self._balanza_libre(chat_id):
            return
        self.balanzas.pop(user_id)
        filas = pendiente["filas"]
        if accion == "balanza_reintentar":
            articulos = list({f["codigo"]: {"codigo": f["codigo"], "precio": f["precio_nuevo"]}
                              for f in filas}.values())
            await self._respuesta_a(chat_id, "Reintentando solo la balanza. Te avisaré al terminar.")
            self._trabajar_balanza(chat_id, self._balanza_consultar(
                chat_id, user_id, articulos, tivendo=False, confirmadas=filas))
            return
        await self._respuesta_a(chat_id, "Confirmado. Demora un par de minutos; te avisaré al terminar.")
        self._trabajar_balanza(chat_id, self._balanza_cambiar(
            chat_id, user_id, filas, pendiente["tivendo"]))

    async def _balanza_texto(self, texto, chat_id, user_id):
        pendiente = self.balanzas[user_id]
        if pendiente["vence"] < time.time():
            self.balanzas.pop(user_id)
            await self._respuesta_a(chat_id, "Pasó mucho tiempo. Elige de nuevo «Cambiar precio balanza» en /menu.")
            return
        try:
            articulos = balanza.leer_lineas(texto)
        except ValueError as error:
            await self._respuesta_a(chat_id, f"❌ {error}")
            return
        if not await self._balanza_libre(chat_id):
            return
        self.balanzas.pop(user_id)
        self._trabajar_balanza(chat_id, self._balanza_consultar(
            chat_id, user_id, articulos, tivendo=True))

    # ── PLU nuevos ─────────────────────────────────────────
    def _olvidar_plu(self, user_id):
        pendiente = self.plus.pop(user_id, None)
        if pendiente:
            if pendiente["espera"]:
                pendiente["espera"].cancel()
            shutil.rmtree(pendiente["carpeta"], ignore_errors=True)

    async def _plu_libre(self, chat_id):
        if not self.consultar_plus or not self.cargar_plus:
            await self._respuesta_a(chat_id, "Ingresar PLU no está disponible en este bot.")
            return False
        return await self._balanza_libre(chat_id)

    async def _recibir_plu(self, documento, chat_id, user_id):
        """Guarda un archivo de PLU; cuando dejan de llegar, los revisa todos juntos."""
        pendiente = self.plus.get(user_id)
        if pendiente and (pendiente["chat_id"] != chat_id or pendiente["vence"] < time.time()):
            self._olvidar_plu(user_id)
            pendiente = None
        # Mientras se revisan los primeros, el trabajo en curso es de esta misma persona.
        if not (pendiente and pendiente["trabajo"] and pendiente["trabajo"] is self.trabajo):
            if not await self._plu_libre(chat_id):
                self._olvidar_plu(user_id)
                return
        if not pendiente:
            pendiente = self.plus[user_id] = {
                "chat_id": chat_id, "carpeta": balanza.carpeta_plu(), "archivos": [],
                "espera": None, "trabajo": None, "vuelta": 0, "filas": None, "id": "",
                "vence": time.time() + SEGUNDOS_CONFIRMAR_BALANZA}
        pendiente["id"], pendiente["filas"] = "", None  # lo ya mostrado deja de valer
        pendiente["vuelta"] += 1
        if pendiente["espera"]:
            pendiente["espera"].cancel()
        try:
            destino = balanza.destino_plu(pendiente["carpeta"], documento.get("file_name") or "")
            if int(documento.get("file_size") or 0) > balanza.MAX_BYTES_PLU:
                raise ValueError(f"«{destino.name}» es demasiado grande para ser un archivo de PLU.")
            if pendiente["archivos"] and _balanza_del_archivo(destino) != _balanza_del_archivo(pendiente["archivos"][0]):
                raise ValueError("Hay archivos de Fiambrería y de Carnicería. Manda una balanza a la vez.")
            info = await api(self.config["token"], "getFile", {"file_id": documento["file_id"]})
            if not (info or {}).get("file_path"):
                raise ValueError("Telegram no entregó el archivo.")
            await asyncio.to_thread(_descargar_archivo_telegram, self.config["token"],
                                    info["file_path"], destino)
        except (ValueError, RuntimeError, OSError) as error:
            self._olvidar_plu(user_id)
            motivo = str(error) if not isinstance(error, OSError) else "No pude guardar el archivo."
            await self._respuesta_a(chat_id, f"❌ {motivo} No se cargó nada; manda de nuevo todos los archivos.")
            return
        pendiente["archivos"].append(destino)
        pendiente["espera"] = asyncio.create_task(self._plu_revisar(pendiente, user_id))

    async def _plu_revisar(self, pendiente, user_id):
        await asyncio.sleep(SEGUNDOS_JUNTAR_PLU)
        if pendiente["trabajo"] and not pendiente["trabajo"].done():
            await asyncio.wait([pendiente["trabajo"]])
        pendiente["espera"] = None  # desde aquí ya no se cancela
        if self.plus.get(user_id) is not pendiente:
            return
        if not await self._plu_libre(pendiente["chat_id"]):
            self._olvidar_plu(user_id)
            return
        self._trabajar_balanza(pendiente["chat_id"], self._plu_consultar(pendiente, user_id))
        pendiente["trabajo"] = self.trabajo

    async def _plu_consultar(self, pendiente, user_id):
        vuelta, chat_id = pendiente["vuelta"], pendiente["chat_id"]
        consulta = await self.consultar_plus(list(pendiente["archivos"]))
        if self.plus.get(user_id) is not pendiente or pendiente["vuelta"] != vuelta:
            return  # canceló o llegaron más archivos: se revisan todos de nuevo
        filas = consulta["articulos"]
        if consulta["estado"] != "listo" or not filas:
            self._olvidar_plu(user_id)
            await self._responder_lineas(chat_id, [
                f"❌ {consulta['mensaje'] or 'Los archivos no traen productos.'} No se cargó nada."])
            return
        cantidad = "1 producto" if len(filas) == 1 else f"{len(filas)} productos"
        lineas = [f"{cantidad} para ingresar. Revisa antes de confirmar:"]
        for fila in filas:
            lineas += ["", *balanza.lineas_plu(fila)]
        if not all(f["se_puede"] for f in filas):
            self._olvidar_plu(user_id)
            await self._responder_lineas(chat_id, lineas + [
                "", "❌ Así no se puede cargar. Corrígelo en la página y manda los archivos de nuevo."])
            return
        pendiente.update(id=secrets.token_hex(4), filas=filas,
                         vence=time.time() + SEGUNDOS_CONFIRMAR_BALANZA)
        lineas += ["", "Se enviará a la balanza. Tivendo no cambia. Nadie debe usar el PC mientras trabaja."]
        await self._responder_lineas(chat_id, lineas, {"inline_keyboard": [[
            {"text": "Confirmar", "callback_data": f"plu_confirmar:{pendiente['id']}"},
            {"text": "Cancelar", "callback_data": f"plu_cancelar:{pendiente['id']}"}]]})

    async def _procesar_plu(self, clave, chat_id, user_id):
        accion, _, identificador = clave.partition(":")
        if accion == "plu":
            self._olvidar_plu(user_id)
            if await self._plu_libre(chat_id):
                await self._respuesta_a(chat_id, "Manda los archivos de PLU tal como los descargas, por ejemplo "
                                                 "«fiambreria letra M1.txt». Pueden ser varios de la misma balanza.")
            return
        pendiente = self.plus.get(user_id)
        if (not pendiente or not identificador or pendiente["id"] != identificador
                or pendiente["chat_id"] != chat_id):
            await self._respuesta_a(chat_id, "Esta confirmación no está activa para tu cuenta.")
            return
        if accion == "plu_cancelar" or pendiente["vence"] < time.time():
            self._olvidar_plu(user_id)
            await self._respuesta_a(chat_id, "Cancelado. No se ingresó ningún PLU." if accion == "plu_cancelar"
                                    else "La confirmación venció. Manda los archivos de nuevo.")
            return
        if not await self._plu_libre(chat_id):
            return
        self.plus.pop(user_id)
        await self._respuesta_a(chat_id, "Confirmado. Demora unos minutos; te avisaré al terminar.")
        self._trabajar_balanza(chat_id, self._plu_cargar(pendiente))

    async def _plu_cargar(self, pendiente):
        resultado = await self.cargar_plus(pendiente["archivos"], pendiente["filas"])
        if resultado["estado"] != "sin_respuesta":  # si sigue trabajando, aún usa los archivos
            shutil.rmtree(pendiente["carpeta"], ignore_errors=True)
        await self._responder_lineas(pendiente["chat_id"], [
            balanza.linea_plu_resultado(f) for f in resultado["articulos"]])

    async def _iniciar(self, clave):
        if self.trabajo and not self.trabajo.done():
            await self._respuesta("Ya hay una tarea en curso. Usa Estado para consultarla.")
            return
        nombre, comando = COMMANDS[clave]
        await self._respuesta(f"Orden recibida: {nombre}. Te avisaré al terminar.")
        self.trabajo = asyncio.create_task(self.ejecutar(comando, nombre))

        def terminado(tarea):
            try:
                tarea.result()
            except asyncio.CancelledError:
                guardar_estado("Cancelado", tarea=nombre, detalle="La ejecución remota se interrumpió")
            except Exception as exc:
                guardar_estado("Falló", tarea=nombre, detalle=type(exc).__name__)
                asyncio.create_task(self._respuesta(f"❌ {nombre}: falló. Revisa el PC o el registro."))

        self.trabajo.add_done_callback(terminado)

    def _cancelar_excel(self):
        if self.excel_pendiente and self.excel_pendiente.get("ruta"):
            Path(self.excel_pendiente["ruta"]).unlink(missing_ok=True)
        self.excel_pendiente = None

    async def _recibir_excel(self, documento):
        if not self.excel_pendiente or self.excel_pendiente["etapa"] != "documento":
            await self._respuesta("Primero elige Subir precios, Completo manual o Programar precios en /menu.")
            return
        try:
            ruta, total, filas = await recibir_excel(self.config, documento)
        except Exception as error:
            mensaje = str(error) if isinstance(error, (ValueError, RuntimeError)) else "No se pudo leer el Excel. Vuelve a enviarlo."
            await self._respuesta(f"❌ {mensaje}")
            return
        import upload_precios
        codigos = {str(fila[0]).strip().upper() for fila in filas[1:] if fila and fila[0]}
        detalles = upload_precios.detalles_productos_para_vista_previa(codigos)
        import config as sucursales
        sucursal = sucursales.sucursal_activa()
        modo = self.excel_pendiente["modo"]
        self.excel_pendiente.update({"ruta": ruta, "total": total,
                                    "etapa": "hora" if modo == "programar" else "confirmar",
                                    "id": secrets.token_hex(4), "sucursal": sucursal["key"]})
        accion = ("subir precios a Tivendo" if modo == "upload" else
                  "programar el ciclo completo 1→2→4→3" if modo == "programar" else
                  "ejecutar el ciclo completo 1→2→4→3")
        lineas = [f"Archivo: {Path(documento.get('file_name') or '').name}",
                  f"Sucursal: {sucursal['nombre']}",
                  f"Precios: {total}", f"Acción: {accion}", "", "Vista previa:"]
        for indice, fila in enumerate(filas[1:11], 1):
            codigo = str(fila[0]).strip()
            nombre = detalles.get(codigo.upper(), {}).get("nombre") or "Nombre no disponible"
            precio = upload_precios.formatear_precio_clp(fila[3])
            lineas.append(f"{indice:02d}. {codigo} | {nombre[:70]} | {precio}")
        if total > 10:
            lineas.append(f"... y {total - 10} precio(s) más en el Excel.")
        if modo == "programar":
            lineas.append("¿A qué hora de hoy? Escribe HH:MM (por ejemplo 21:40) o /cancelar.")
            await self._respuesta("\n".join(lineas))
        else:
            lineas.append("Confirma para empezar ahora o cancela.")
            await self._respuesta("\n".join(lineas),
                                 botones=teclado_confirmar_excel(self.excel_pendiente["id"]))

    async def _procesar_programacion(self, texto):
        pendiente = self.excel_pendiente
        if pendiente["etapa"] == "hora":
            import re
            if not re.fullmatch(r"\d{1,2}:\d{2}", texto):
                await self._respuesta("Escribe una hora válida HH:MM para hoy, por ejemplo 21:40.")
                return
            horas, minutos = map(int, texto.split(":"))
            if horas > 23 or minutos > 59:
                await self._respuesta("Esa hora no existe. Escribe HH:MM.")
                return
            ahora = datetime.now()
            elegido = ahora.replace(hour=horas, minute=minutos, second=0, microsecond=0)
            if elegido <= ahora:
                await self._respuesta("Esa hora ya pasó hoy. Elige una hora futura.")
                return
            pendiente["hora"] = f"{horas:02d}:{minutos:02d}"
            pendiente["etapa"] = "apagado"
            await self._respuesta("¿Apagar el PC al terminar si todo sale bien? Responde sí o no.")
            return
        respuesta = texto.casefold()
        if respuesta not in ("si", "sí", "s", "no", "n"):
            await self._respuesta("Responde sí o no: ¿apagar el PC al terminar sin errores?")
            return
        pendiente["apagar"] = respuesta in ("si", "sí", "s")
        pendiente["etapa"] = "confirmar"
        import config as sucursales
        await self._respuesta(
            f"Confirma el cambio de {pendiente['total']} precios para hoy a las {pendiente['hora']} "
            f"en {sucursales.sucursal_activa()['nombre']}. "
            f"Al terminar: {'apagar el PC si no hay errores' if pendiente['apagar'] else 'dejar el PC encendido'}. "
            "La programación anterior de este PC será reemplazada.",
            botones=teclado_confirmar_excel(pendiente["id"]),
        )

    async def _confirmar_excel(self, identificador):
        pendiente = self.excel_pendiente
        if not pendiente or pendiente.get("id") != identificador or pendiente["etapa"] != "confirmar":
            await self._respuesta("Esta confirmación ya no está activa. Elige de nuevo en /menu.")
            return
        if self.trabajo and not self.trabajo.done():
            await self._respuesta("Ya hay una tarea en curso. Espera a que termine.")
            return
        if pendiente["modo"] == "programar" and not self.programar_excel:
            await self._respuesta("Programar desde Telegram no está disponible en este PC.")
            return
        if pendiente["modo"] != "programar" and not self.ejecutar_excel:
            await self._respuesta("La subida de Excel no está disponible en este bot.")
            return
        import config as sucursales
        if sucursales.sucursal_activa()["key"] != pendiente["sucursal"]:
            self._cancelar_excel()
            await self._respuesta("La sucursal cambió después de revisar el Excel. Elige de nuevo la opción y envíalo otra vez.")
            return
        modo, ruta = pendiente["modo"], pendiente["ruta"]
        if modo == "programar":
            try:
                ok, detalle = await self.programar_excel(ruta, pendiente["hora"], pendiente["apagar"])
            except Exception:
                ok, detalle = False, "No pude crear la programación. Revisa el PC y vuelve a confirmar."
            if ok:
                self.excel_pendiente = None  # el Excel queda guardado hasta la ejecución
                if detalle != "Programado correctamente.":
                    await self._respuesta(f"✅ {detalle}")
            else:
                await self._respuesta(f"❌ {detalle}")
            return
        self.excel_pendiente = None
        await self._respuesta("Orden recibida. Iniciando con el Excel enviado; te avisaré al terminar.")
        self.trabajo = asyncio.create_task(self.ejecutar_excel(modo, ruta))

        def terminado(tarea):
            try:
                resultado = tarea.result()
                if resultado:
                    Path(ruta).unlink(missing_ok=True)
            except asyncio.CancelledError:
                asyncio.create_task(self._respuesta("❌ La operación con el Excel fue cancelada."))
            except Exception:
                asyncio.create_task(self._respuesta("❌ La operación con el Excel falló. Revisa el registro del PC."))

        self.trabajo.add_done_callback(terminado)

    async def _procesar_credencial(self, message):
        texto = (message.get("text") or "").strip()
        if self.edicion["etapa"] == "correo":
            if texto.lower() == "/igual":
                import credenciales
                prefijo = "TIVENDO" if self.edicion["servicio"] == "Tivendo" else "MH"
                texto = credenciales.cargar_credenciales()[prefijo + "_EMAIL"]
            if not texto or "@" not in texto or any(c.isspace() for c in texto) or len(texto) > 254:
                await self._respuesta("Escribe un correo válido o usa /cancelar.")
                return
            self.edicion["correo"] = texto
            self.edicion["etapa"] = "clave"
            await self._respuesta("Escribe la nueva contraseña. Telegram recibirá el mensaje; intentaré borrarlo antes de comprobar el acceso. Usa /cancelar para salir.")
            return

        # Telegram recibe la clave como mensaje. Si no se puede borrar, no se guarda.
        try:
            await api(self.config["token"], "deleteMessage", {
                "chat_id": message["chat"]["id"], "message_id": message["message_id"]})
        except (KeyError, RuntimeError):
            self.edicion = None
            await self._respuesta("No pude borrar la contraseña del chat. No la guardé; elimínala manualmente y vuelve a intentarlo.")
            return
        if not texto:
            await self._respuesta("La contraseña está vacía. Escribe otra o usa /cancelar.")
            return
        servicio, correo = self.edicion["servicio"], self.edicion["correo"]
        self.edicion = None
        await self._respuesta(f"Comprobando acceso a {servicio}...")
        try:
            ok, detalle = await self.actualizar_credenciales(servicio, correo, texto)
        except Exception:
            ok, detalle = False, "No se pudo comprobar el acceso. Las credenciales anteriores siguen guardadas."
        await self._respuesta(("✅ " if ok else "❌ ") + detalle, botones="configuracion")

    async def procesar(self, update):
        actual = cargar_config()
        if actual and actual["token"] == self.config["token"]:
            self.config.clear()
            self.config.update(actual)
        message = update.get("message") or {}
        callback = update.get("callback_query") or {}
        origen = callback.get("message") or message
        chat = origen.get("chat") or {}
        sender = callback.get("from") or message.get("from") or {}
        autorizados = usuarios_autorizados(self.config)
        autorizado = any(chat.get("id") == usuario["chat_id"]
                         and sender.get("id") == usuario["user_id"]
                         for usuario in autorizados)
        if not autorizado:
            if not callback and chat.get("type") == "private":
                await self._vincular_invitado(message, chat, sender)
            return  # Ninguna otra cuenta puede ejecutar Sync.
        if callback:
            await api(self.config["token"], "answerCallbackQuery", {"callback_query_id": callback["id"]})
        texto = (callback.get("data") or message.get("text") or "").strip()
        clave = texto.lower().split("@")[0]
        if clave.startswith("/"):
            clave = clave[1:]
        if clave.startswith(("stock_aplicar:", "stock_cancelar:")):
            pendiente = self.stock_pendiente
            identificador = clave.partition(":")[2]
            if (not pendiente or pendiente["id"] != identificador
                    or pendiente["chat_id"] != chat.get("id")
                    or pendiente["user_id"] != sender.get("id")
                    or pendiente["future"].done()):
                await self._respuesta_a(chat["id"], "Esta confirmación no está activa para tu cuenta.")
            else:
                aceptar = clave.startswith("stock_aplicar:")
                pendiente["future"].set_result(aceptar)
                await self._respuesta_a(chat["id"],
                                        "Ajuste confirmado. Te avisaré al terminar." if aceptar
                                        else "Ajuste cancelado. No se modificó el stock.")
            return
        if (clave in ("cancelar", "menu") and self.stock_pendiente
                and self.stock_pendiente["chat_id"] == chat.get("id")
                and self.stock_pendiente["user_id"] == sender.get("id")
                and not self.stock_pendiente["future"].done()):
            self.stock_pendiente["future"].set_result(False)
        if callback and clave.partition(":")[0] in (
                "balanza", "balanza_revisar", "balanza_elegir", "balanza_confirmar",
                "balanza_cancelar", "balanza_reintentar"):
            if clave == "balanza":
                self._olvidar_plu(sender["id"])
                self.edicion = None
                self._cancelar_excel()
            await self._procesar_balanza(clave, chat["id"], sender["id"])
            return
        if callback and clave.partition(":")[0] in ("plu", "plu_confirmar", "plu_cancelar"):
            if clave == "plu":
                self.edicion = None
                self._cancelar_excel()
                self.balanzas.pop(sender["id"], None)
            await self._procesar_plu(clave, chat["id"], sender["id"])
            return
        if clave in ("cancelar", "menu") or (callback and clave != "estado"):
            self._olvidar_plu(sender.get("id"))
        if ((clave in ("cancelar", "menu") or (callback and clave != "estado"))
                and self.balanzas.get(sender.get("id"), {}).get("etapa") != "reintentar"):
            self.balanzas.pop(sender.get("id"), None)  # eligió otra cosa
        elif (not callback and message.get("text")
                and self.balanzas.get(sender.get("id"), {}).get("etapa") == "texto"):
            await self._balanza_texto(texto, chat["id"], sender["id"])
            return
        if message.get("document"):
            if self.edicion:
                await self._respuesta("Termina o cancela la edición de credenciales antes de enviar un Excel.")
            elif str(message["document"].get("file_name") or "").lower().endswith(".txt"):
                await self._recibir_plu(message["document"], chat["id"], sender["id"])
            else:
                await self._recibir_excel(message["document"])
            return
        if (self.excel_pendiente and self.excel_pendiente.get("modo") == "programar"
                and self.excel_pendiente.get("etapa") in ("hora", "apagado")
                and not callback and clave not in ("cancelar", "menu")):
            await self._procesar_programacion(texto)
            return
        if self.excel_pendiente and not callback and clave not in ("cancelar", "menu"):
            await self._respuesta("Envía el Excel como documento .xlsx o usa /cancelar.")
            return
        if self.edicion and not callback and clave not in ("cancelar", "menu"):
            await self._procesar_credencial(message)
            return
        if clave in ("cancelar", "menu"):
            self.edicion = None
            self._cancelar_excel()
        elif callback and clave in COMMANDS:
            self.edicion = None
            self._cancelar_excel()
        if clave in ("start", "menu", "ayuda"):
            await self._respuesta(texto_menu(), botones=True)
        elif clave == "cancelar":
            await self._respuesta("Cancelado.", botones=True)
        elif clave in ("excel_upload", "excel_completo", "excel_programar"):
            if clave == "excel_programar" and not self.programar_excel:
                await self._respuesta("Programar desde Telegram no está disponible en este PC.")
            elif clave != "excel_programar" and not self.ejecutar_excel:
                await self._respuesta("La subida de Excel no está disponible en este bot.")
            elif self.trabajo and not self.trabajo.done():
                await self._respuesta("Hay una tarea en curso. Espera a que termine.")
            else:
                self.edicion = None
                self._cancelar_excel()
                modo = ("upload" if clave == "excel_upload" else
                        "programar" if clave == "excel_programar" else "completo")
                self.excel_pendiente = {"modo": modo, "etapa": "documento"}
                await self._respuesta("Envía ahora el Excel de precios como documento .xlsx (máximo 20 MB). Lo revisaré antes de continuar.")
        elif clave == "stock_negativo":
            self.edicion = None
            self._cancelar_excel()
            await self._iniciar_stock(chat["id"], sender["id"])
        elif clave.startswith("excel_confirmar:"):
            await self._confirmar_excel(clave.partition(":")[2])
        elif clave.startswith("excel_cancelar:"):
            if self.excel_pendiente and self.excel_pendiente.get("id") == clave.partition(":")[2]:
                self._cancelar_excel()
                await self._respuesta("Excel descartado. No se inició ninguna sincronización.", botones=True)
            else:
                await self._respuesta("Esta confirmación ya no está activa.")
        elif clave == "configuracion":
            self.edicion = None
            await self._respuesta("Configuración de MHSync:", botones="configuracion")
        elif clave == "sucursales":
            import config as sucursales
            await self._respuesta(f"Sucursal actual: {sucursales.sucursal_activa()['nombre']}. Elige una:",
                                 botones="sucursales")
        elif clave.startswith("sucursal:"):
            if not self.cambiar_sucursal:
                await self._respuesta("El cambio de sucursal no está disponible en este bot.")
            elif self.trabajo and not self.trabajo.done():
                await self._respuesta("Espera a que termine la sincronización antes de cambiar de sucursal.")
            else:
                try:
                    ok, detalle = await self.cambiar_sucursal(clave.partition(":")[2].upper())
                except Exception:
                    ok, detalle = False, "No se pudo cambiar la sucursal en este PC."
                await self._respuesta(("✅ " if ok else "❌ ") + detalle, botones="sucursales")
        elif clave in ("cred_tivendo", "cred_mercadohouse"):
            if not self.actualizar_credenciales:
                await self._respuesta("La edición de credenciales no está disponible en este bot.")
            elif self.trabajo and not self.trabajo.done():
                await self._respuesta("Espera a que termine la sincronización antes de editar accesos.")
            else:
                servicio = "Tivendo" if clave == "cred_tivendo" else "Mercadohouse"
                self.edicion = {"servicio": servicio, "etapa": "correo"}
                await self._respuesta(f"Nuevo correo de {servicio}, o /igual para conservar el actual. Después te pediré la contraseña. Usa /cancelar para salir.")
        elif clave == "estado":
            estado = cargar_estado()
            lineas = [f"Estado: {estado.get('estado')}", f"Tarea: {estado.get('tarea', '-')}"]
            if estado.get("estado") == "En curso" and estado.get("etapa"):
                lineas.append(f"Paso actual: {estado.get('fuente', '-')} — {estado['etapa']}")
                lineas.append(f"Desde: {estado.get('etapa_desde', '-')}")
            else:
                lineas.append(f"Hora: {estado.get('fecha', '-')}")
                if estado.get("detalle"):
                    lineas.append(estado["detalle"])
            await self._respuesta("\n".join(lineas), botones=True)
        elif clave in COMMANDS:
            await self._iniciar(clave)

    async def _vincular_invitado(self, message, chat, sender):
        texto = message.get("text", "").strip().upper()
        if texto.startswith("/START VINCULAR_"):
            texto = "/VINCULAR " + texto[len("/START VINCULAR_"):]
        if not texto.startswith("/VINCULAR "):
            return
        try:
            invitacion = json.loads(VINCULACION_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if (texto != f"/VINCULAR {invitacion.get('codigo')}"
                or datetime.now().timestamp() > invitacion.get("vence", 0)
                or not isinstance(sender.get("id"), int)):
            return
        def cambio(config):
            usuarios = list(usuarios_autorizados(config))
            if any(u["user_id"] == sender["id"] for u in usuarios):
                return False
            usuarios.append({"chat_id": chat["id"], "user_id": sender["id"],
                             "nombre": sender.get("first_name") or "Cuenta sin nombre"})
            config["usuarios"] = usuarios
            config["chat_ids"] = [usuario["chat_id"] for usuario in usuarios]
            return True

        actual = _modificar_config(cambio, self.config)
        if not actual:
            return
        if actual is not self.config:
            self.config.clear()
            self.config.update(actual)
        VINCULACION_FILE.unlink(missing_ok=True)
        await enviar("✅ Cuenta vinculada. Ya puede usar las opciones de MHSync.",
                     self.config, botones=True)

    async def servir(self):
        print("  Bot de Telegram activo.")
        try:
            await configurar_acceso_menu(self.config["token"])
        except RuntimeError:
            print("  No se pudo configurar el botón de menú; se reintentará en el próximo inicio.")
        try:
            await self._respuesta("MHSync está conectado.\n" + texto_menu(), botones=True)
        except RuntimeError:
            print("  Telegram no está disponible todavía; se reintentará la conexión.")
        try:
            while not self.detener.is_set() and not self.debe_detener():
                try:
                    params = {"timeout": 3, "allowed_updates": ["message", "callback_query"]}
                    if self.offset is not None:
                        params["offset"] = self.offset
                    updates = await api(self.config["token"], "getUpdates", params, timeout=8)
                    for update in updates:
                        if self.detener.is_set() or self.debe_detener():
                            break
                        self.offset = update["update_id"] + 1
                        def guardar_offset(config):
                            config["offset"] = self.offset
                            return True

                        actual = _modificar_config(guardar_offset, self.config)
                        if actual and actual is not self.config:
                            self.config.clear()
                            self.config.update(actual)
                        await self.procesar(update)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    print(f"  Telegram: {type(exc).__name__}; reintentando conexión...")
                    try:
                        await asyncio.wait_for(self.detener.wait(), timeout=5)
                    except asyncio.TimeoutError:
                        pass
        finally:
            if self.trabajo and not self.trabajo.done():
                print("  Esperando que termine la sincronización antes de cerrar el bot...")
                await asyncio.gather(self.trabajo, return_exceptions=True)
            print("  Bot de Telegram detenido.")
