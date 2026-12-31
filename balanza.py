"""Cambia precios en las balanzas llamando a «Cargar en LabelNet.exe».

El acuerdo entre los dos programas (pedido, respuesta y estados) está en ORDENES.md
del proyecto CARTELES. Aquí no se toma trabajo_exclusivo(): lo toma quien llama.
"""

import asyncio
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from collections import deque
from datetime import datetime
from pathlib import Path

import config as _cfg
from app_paths import APP_DIR, USER_DATA_DIR

PROGRAMA_POR_OMISION = r"C:\proyectos\CARTELES\cargar-labelnet\Cargar en LabelNet.exe"
NOMBRE_PROGRAMA = re.compile(r"cargar en labelnet.*\.exe", re.IGNORECASE)
SEGUNDOS_BUSCAR = 15
CARPETAS_OMITIDAS = {"windows", "program files", "program files (x86)", "programdata",
                     "appdata", "node_modules", "system volume information", "recovery"}
_encontrado: Path | None = None
# Opcional: {"programa": "D:\\otra\\ruta\\Cargar en LabelNet.exe"}
CONFIG_FILE = USER_DATA_DIR / "balanza.json"
ORDENES_DIR = USER_DATA_DIR / "ordenes_balanza"
SUCURSAL = "LIBERTADOR"
MAX_LINEAS = 20
SEGUNDOS_CONSULTAR = 120
SEGUNDOS_CAMBIAR = 600
HORAS_REVISION = 24
PAUSA_ESPERA = 0.5
MAX_BYTES_PLU = 200 * 1024
# Los nombres que pone la página de PLUS; de ahí salen la balanza y la letra.
ARCHIVO_PLU = re.compile(
    r"((fiambreria|carniceria) letra (?:M3|M2|M1|S5|S4)(?: - [^<>:\"/\\|?*]+?)?)(?: ?\(\d+\))?\.txt",
    re.IGNORECASE)
NOMBRES = {"fiambreria": "Fiambrería", "carniceria": "Carnicería"}

# Estados en que el programa asegura que no tocó nada, aunque no detalle los artículos.
_SIN_TOCAR = {"ocupado", "sin_pantalla", "pedido_malo", "no_disponible"}


# ── Disponibilidad ─────────────────────────────────────────
def _sirve(programa) -> bool:
    try:
        return programa is not None and programa.is_file() and _recibe_ordenes(programa)
    except OSError:
        return False


def _raices():
    """Carpeta de la persona, la compartida y los discos fijos de este PC."""
    raices = [Path.home(), Path(os.environ.get("PUBLIC") or r"C:\Users\Public")]
    if os.name == "nt":
        import ctypes
        for letra in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            if ctypes.windll.kernel32.GetDriveTypeW(f"{letra}:\\") == 3:  # DRIVE_FIXED
                raices.append(Path(f"{letra}:\\"))
    return raices


def _buscar_programa():
    """Busca en el PC, de lo más a mano a lo más escondido. Prefiere el que recibe órdenes."""
    limite = time.monotonic() + SEGUNDOS_BUSCAR
    cola = deque(str(raiz) for raiz in _raices())
    vistas, antiguo = set(), None
    while cola and time.monotonic() < limite:
        carpeta = cola.popleft()
        if os.path.normcase(carpeta) in vistas:
            continue
        vistas.add(os.path.normcase(carpeta))
        try:
            with os.scandir(carpeta) as elementos:
                for elemento in elementos:
                    if elemento.is_dir(follow_symlinks=False):
                        if (elemento.name.casefold() not in CARPETAS_OMITIDAS
                                and not elemento.name.startswith(("$", "."))):
                            cola.append(elemento.path)
                    elif NOMBRE_PROGRAMA.fullmatch(elemento.name):
                        programa = Path(elemento.path)
                        if _sirve(programa):
                            return programa
                        antiguo = antiguo or programa
        except OSError:
            continue  # carpeta sin permiso o que ya no está
    return antiguo


def ruta_programa() -> Path:
    """Dónde está el programa. Puede demorar si hay que buscarlo: llamar fuera del bucle."""
    global _encontrado
    try:
        ruta = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig")).get("programa")
        if isinstance(ruta, str) and ruta.strip():
            return Path(ruta.strip())
    except (OSError, ValueError, AttributeError):
        pass
    habitual = Path(PROGRAMA_POR_OMISION)
    for programa in (habitual, APP_DIR / habitual.name, _encontrado):
        if _sirve(programa):
            return programa
    _encontrado = _buscar_programa()
    return _encontrado or habitual


def _recibe_ordenes(programa: Path) -> bool:
    """Las versiones antiguas ignoran --orden y solo abrirían su ventana."""
    contenido = programa.read_bytes()
    return "--orden".encode("utf-16-le") in contenido or b"--orden" in contenido


def motivo_no_disponible() -> str:
    """Texto para la persona si aquí no se pueden cambiar balanzas; vacío si se puede."""
    activa = _cfg.sucursal_activa()
    if activa["key"] != SUCURSAL:
        return (f"Las balanzas son de {_cfg.SUCURSALES[SUCURSAL]['nombre']} y la sucursal "
                f"activa es {activa['nombre']}. No se tocaron.")
    programa = ruta_programa()
    try:
        if not programa.is_file():
            return (f"Busqué en este PC y no encontré «{programa.name}». Cópialo, por ejemplo, "
                    "al Escritorio. Las balanzas no se tocaron.")
        if not _recibe_ordenes(programa):
            return (f"«{programa}» es una versión antigua. Reemplázalo por la nueva. "
                    "Las balanzas no se tocaron.")
    except OSError:
        return f"No se pudo leer «{programa.name}». Las balanzas no se tocaron."
    return ""


# ── Llamada al programa ────────────────────────────────────
def _entorno():
    # Un .exe de PyInstaller deja variables propias que no deben pasar a otro programa.
    entorno = {k: v for k, v in os.environ.items() if not k.upper().startswith("_PYI_")}
    entorno.pop("_MEIPASS2", None)
    return entorno


def _abrir(orden: Path, respuesta: Path):
    programa = ruta_programa()
    return subprocess.Popen(
        [str(programa), "--orden", str(orden), "--respuesta", str(respuesta)],
        cwd=str(programa.parent), env=_entorno(), stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _borrar_ordenes_viejas():
    limite = time.time() - 86400
    for archivo in ORDENES_DIR.glob("*.json"):
        try:
            if archivo.stat().st_mtime < limite:
                archivo.unlink()
        except OSError:
            pass
    for carpeta in ORDENES_DIR.glob("plu-*"):
        try:
            if carpeta.stat().st_mtime < limite:
                shutil.rmtree(carpeta)
        except OSError:
            pass


def _lista(valor):
    if isinstance(valor, str):
        valor = [valor]
    return [str(v) for v in valor if v] if isinstance(valor, list) else []


def _entero(valor, omision=0):
    try:
        return int(valor)
    except (TypeError, ValueError):
        return omision


def _fila(cruda):
    fila = dict(cruda)
    fila["codigo"] = str(fila.get("codigo") or "")
    fila["nombre"] = str(fila.get("nombre") or "")
    fila["balanza"] = str(fila.get("balanza") or "")
    fila["plu"] = str(fila.get("plu") or "")
    for campo, omision in (("precio_balanza", 0), ("precio_tivendo", -1), ("precio_nuevo", 0)):
        fila[campo] = _entero(fila.get(campo), omision)
    fila["se_puede"] = fila.get("se_puede") is True
    fila["avisos"] = _lista(fila.get("avisos"))
    fila["avisos_codigo"] = _lista(fila.get("avisos_codigo"))
    return fila


def clave(fila):
    return fila["codigo"], fila["balanza"], fila["plu"]


async def _ordenar(accion, segundos, **pedido):
    """Hace un pedido y devuelve su respuesta. Nunca lanza errores del programa."""
    motivo = await asyncio.to_thread(motivo_no_disponible)
    if motivo:
        return {"estado": "no_disponible", "mensaje": motivo, "articulos": []}
    identificador = f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(4)}"
    orden = ORDENES_DIR / f"{identificador}-pedido.json"
    respuesta = ORDENES_DIR / f"{identificador}-respuesta.json"
    try:
        ORDENES_DIR.mkdir(parents=True, exist_ok=True)
        _borrar_ordenes_viejas()
        orden.write_text(json.dumps({"version": 1, "accion": accion, **pedido}, ensure_ascii=False),
                         encoding="utf-8")
        proceso = _abrir(orden, respuesta)
    except OSError as error:
        orden.unlink(missing_ok=True)
        return {"estado": "no_disponible", "articulos": [],
                "mensaje": f"No se pudo abrir el programa de balanzas ({type(error).__name__})."}
    limite = time.monotonic() + segundos
    while proceso.poll() is None:
        if time.monotonic() > limite:
            # No se cierra: podría estar a mitad de un envío.
            return {"estado": "sin_respuesta", "articulos": [],
                    "mensaje": "El programa de balanzas demoró demasiado y puede seguir trabajando."}
        await asyncio.sleep(PAUSA_ESPERA)
    try:
        datos = json.loads(respuesta.read_text(encoding="utf-8-sig"))
        if not isinstance(datos, dict) or datos.get("version") != 1:
            raise ValueError("respuesta desconocida")
        resultado = {"estado": str(datos.get("estado") or "error"),
                     "mensaje": str(datos.get("mensaje") or ""),
                     "articulos": [_fila(f) for f in datos.get("articulos") or [] if isinstance(f, dict)]}
    except (OSError, ValueError, TypeError):
        return {"estado": "sin_respuesta", "articulos": [],
                "mensaje": "El programa de balanzas se cerró sin responder."}
    orden.unlink(missing_ok=True)
    respuesta.unlink(missing_ok=True)
    return resultado


async def consultar(articulos, tivendo):
    """Busca los artículos en las balanzas. Solo lee."""
    pedido = [{"codigo": a["codigo"], "precio": a["precio"]} for a in articulos]
    resultado = await _ordenar("consultar", SEGUNDOS_CONSULTAR + 2 * len(pedido),
                               tivendo=tivendo, articulos=pedido)
    if resultado["estado"] != "listo" and not resultado["mensaje"]:
        resultado["mensaje"] = "El programa de balanzas no pudo consultar."
    return resultado


async def cambiar(filas, tivendo, aceptar_avisos):
    """Cambia las filas elegidas. Devuelve un resultado por cada fila pedida, siempre."""
    pedido = [{"codigo": f["codigo"], "precio": f["precio_nuevo"], "balanza": f["balanza"],
               "plu": f["plu"], "antes": f["precio_balanza"]} for f in filas]
    resultado = await _ordenar("cambiar", SEGUNDOS_CAMBIAR + 10 * len(pedido), tivendo=tivendo,
                               aceptar_avisos=aceptar_avisos, articulos=pedido)
    return _completar(resultado, filas, tivendo)


def _completar(resultado, filas, tivendo):
    """Deja un resultado por fila pedida, aunque el programa no lo haya detallado."""
    recibidas = {clave(f): f for f in resultado["articulos"]}
    completas = []
    for fila in filas:
        recibida = dict(recibidas.get(clave(fila)) or {})
        if recibida.get("resultado") not in ("ok", "sin_enviar", "incierto", "rechazado"):
            # Sin dato claro se supone lo peor: que quizá se envió.
            recibida["resultado"] = ("sin_enviar" if resultado["estado"] in _SIN_TOCAR else "incierto")
        if recibida.get("tivendo") not in ("ok", "ya_estaba", "fallo", "no_pedido"):
            recibida["tivendo"] = ("no_pedido" if not tivendo or resultado["estado"] in _SIN_TOCAR
                                   else "sin_dato")
        if tivendo and recibida["tivendo"] == "no_pedido" and recibida["resultado"] in ("sin_enviar", "rechazado"):
            recibida["tivendo"] = "no_tocado"
        completas.append({**fila, "resultado": recibida["resultado"], "tivendo": recibida["tivendo"],
                          "detalle": str(recibida.get("detalle") or resultado["mensaje"] or "")})
    resultado["articulos"] = completas
    return resultado


# ── PLU nuevos, con los archivos de la página de PLUS ──────
def carpeta_plu() -> Path:
    carpeta = ORDENES_DIR / f"plu-{secrets.token_hex(4)}"
    carpeta.mkdir(parents=True)
    return carpeta


def destino_plu(carpeta: Path, nombre: str) -> Path:
    """Ruta con el nombre original; si se repite, agrega «(1)». ValueError si no es de PLU."""
    # Algunos teléfonos cambian los espacios por «_».
    partes = ARCHIVO_PLU.fullmatch(Path(nombre).name.replace("_", " "))
    if not partes:
        raise ValueError(f"«{Path(nombre).name[:80]}» no es un archivo de PLU. Debe llamarse como "
                         "«fiambreria letra M1.txt», tal como lo descargas.")
    destino, numero = carpeta / f"{partes[1]}.txt", 0
    while destino.exists():
        numero += 1
        destino = carpeta / f"{partes[1]} ({numero}).txt"
    return destino


def _explicar_plu(resultado):
    # Un programa anterior solo conoce «consultar» y «cambiar».
    if resultado["estado"] == "pedido_malo" and "consultar o cambiar" in resultado["mensaje"]:
        resultado["mensaje"] = ("El «Cargar en LabelNet» de este PC todavía no ingresa PLU por Telegram. "
                                "Reemplázalo por el nuevo.")
    return resultado


async def consultar_plus(archivos):
    """Lee los archivos y busca esos PLU en la balanza. No carga nada."""
    resultado = _explicar_plu(await _ordenar(
        "consultar_plus", SEGUNDOS_CONSULTAR, archivos=[str(a) for a in archivos]))
    if resultado["estado"] != "listo" and not resultado["mensaje"]:
        resultado["mensaje"] = "El programa de balanzas no pudo leer los archivos."
    return resultado


async def cargar_plus(archivos, filas):
    """Ingresa los PLU que una persona vio y confirmó. Devuelve un resultado por fila."""
    articulos = [{"codigo": f["codigo"], "balanza": f["balanza"], "plu": f["plu"],
                  "precio": f["precio_nuevo"], "ocupado_por": str(f.get("ocupado_por") or "")}
                 for f in filas]
    resultado = _explicar_plu(await _ordenar(
        "cargar_plus", SEGUNDOS_CAMBIAR + 10 * len(filas), aceptar_avisos=True,
        archivos=[str(a) for a in archivos], articulos=articulos))
    return _completar(resultado, filas, tivendo=False)


def lineas_plu(fila):
    lineas = [f"PLU {fila['plu']} · {fila['codigo']} {fila['nombre']}",
              f"{NOMBRES.get(fila['balanza'], fila['balanza'])} · letra {fila.get('letra') or '-'}",
              f"Precio {pesos(fila['precio_nuevo'])} · Tivendo {_precio_tivendo(fila['precio_tivendo'])}"]
    if fila.get("ocupado_por"):
        lineas.append(f"⚠️ Hoy el PLU {fila['plu']} es {fila['ocupado_por']} "
                      f"({pesos(fila['precio_balanza'])}): se va a REEMPLAZAR.")
    elif fila["precio_balanza"] > 0:
        lineas.append(f"Ya está en ese PLU a {pesos(fila['precio_balanza'])}: se actualiza.")
    lineas += [f"⚠️ {aviso}" for aviso in avisos_visibles(
        fila, ("plu_ocupado",) if fila.get("ocupado_por") else ())]
    if "codigo_en_otro_plu" in fila["avisos_codigo"]:
        lineas.append("⚠️ El PLU antiguo NO se borra: quedarán los dos en la balanza.")
    return lineas


def linea_plu_resultado(fila):
    texto = f"PLU {fila['plu']} · {fila['codigo']} {fila['nombre']}: "
    detalle = f" {fila['detalle']}" if fila["detalle"] else ""
    if fila["resultado"] == "ok":
        return f"✅ {texto}quedó en la balanza a {pesos(fila['precio_nuevo'])}."
    if fila["resultado"] == "incierto":
        return (f"⚠️ {texto}NO SE SABE si quedó en la balanza. Imprime una etiqueta para "
                f"comprobarlo; no lo repitas sin revisar.{detalle}")
    return f"❌ {texto}no se ingresó.{detalle}"


# ── Lo que escribe la persona ──────────────────────────────
def leer_lineas(texto):
    """Convierte «00469 7840» (una línea por producto) en artículos. ValueError si algo no sirve."""
    vistos = {}
    for linea in (l.strip() for l in texto.splitlines()):
        if not linea:
            continue
        partes = re.fullmatch(r"(\d{1,5})[\s:;=-]+\$?\s*(\d{1,3}(?:\.\d{3})+|\d+)", linea)
        if not partes or not int(partes[1]):
            raise ValueError(f"No entendí «{linea[:60]}». Escribe código y precio, por ejemplo: 00469 7840")
        codigo, precio = partes[1].zfill(5), int(partes[2].replace(".", ""))
        if not 10 <= precio <= 999999:
            raise ValueError(f"El precio de {codigo} no sirve: {partes[2]}")
        if vistos.get(codigo, precio) != precio:
            raise ValueError(f"El código {codigo} está dos veces con precios distintos.")
        vistos[codigo] = precio
    if not vistos:
        raise ValueError("Escribe al menos un código y su precio, por ejemplo: 00469 7840")
    if len(vistos) > MAX_LINEAS:
        raise ValueError(f"Son demasiados productos. Envía hasta {MAX_LINEAS} por vez.")
    return [{"codigo": c, "precio": p} for c, p in vistos.items()]


def solo_codigos_de_balanza(precios, productos=None):
    """De {código: precio} deja los que podrían ser de balanza (hasta 5 números).

    `productos` traduce los códigos de Tivendo: «A017925» es «00248» en la balanza.
    """
    elegidos, cortos = {}, set()
    for codigo, precio in precios.items():
        codigo = str(codigo).strip()
        codigo = (productos or {}).get(codigo.upper(), {}).get("balanza") or codigo
        if re.fullmatch(r"\d{1,5}", codigo) and int(codigo) and 10 <= precio <= 999999:
            completo = codigo.zfill(5)
            # «469» podría ser otro producto que «00469»: se marca para que lo mire una persona.
            if codigo == completo:
                cortos.discard(completo)
            elif completo in elegidos:
                continue
            else:
                cortos.add(completo)
            elegidos[completo] = precio
    return [{"codigo": c, "precio": p, **({"corto": True} if c in cortos else {})}
            for c, p in elegidos.items()]


# ── Textos ─────────────────────────────────────────────────
def pesos(valor):
    return "$" + f"{valor:,}".replace(",", ".")


def lugar(fila):
    return f"{NOMBRES.get(fila['balanza'], fila['balanza'])}, PLU {fila['plu']}"


def _precio_tivendo(valor):
    return pesos(valor) if valor > 0 else "no está" if valor == 0 else "no respondió"


def avisos_visibles(fila, omitir=()):
    if len(fila["avisos"]) != len(fila["avisos_codigo"]):
        return fila["avisos"]
    return [t for t, c in zip(fila["avisos"], fila["avisos_codigo"]) if c not in omitir]


def lineas_fila(fila, omitir_avisos=()):
    return [f"{fila['codigo']} {fila['nombre'] or 'Sin nombre'}",
            lugar(fila),
            f"Balanza {pesos(fila['precio_balanza'])} · Tivendo {_precio_tivendo(fila['precio_tivendo'])}",
            f"Nuevo: {pesos(fila['precio_nuevo'])}",
            *(f"⚠️ {aviso}" for aviso in avisos_visibles(fila, omitir_avisos))]


def linea_resultado(fila):
    texto = f"{fila['codigo']} {fila['nombre']} ({lugar(fila)}): "
    resultado, tivendo = fila["resultado"], fila["tivendo"]
    detalle = f" {fila['detalle']}" if fila["detalle"] else ""
    if resultado == "ok":
        linea = f"✅ {texto}{pesos(fila['precio_nuevo'])} en la balanza"
        return linea + (" y en Tivendo." if tivendo in ("ok", "ya_estaba") else ".")
    if resultado == "incierto":
        linea = (f"⚠️ {texto}NO SE SABE si la balanza recibió {pesos(fila['precio_nuevo'])}. "
                 "Imprime una etiqueta para comprobarlo; no lo repitas sin revisar.")
        if tivendo == "sin_dato":
            linea += " Revisa también el precio en Tivendo."
        return linea + detalle
    linea = f"❌ {texto}la balanza no se cambió."
    if tivendo in ("ok", "ya_estaba"):
        linea += " Tivendo sí quedó con el precio nuevo."
    elif tivendo in ("fallo", "no_tocado"):
        linea += " Tivendo tampoco."
    return linea + detalle


# ── Precios ya subidos con Excel ───────────────────────────
def _decidir(filas):
    """Separa por código: qué se cambia solo, qué ya está y qué debe mirar una persona."""
    por_codigo = {}
    for fila in filas:
        if fila["balanza"]:  # sin balanza: no es un producto de estas balanzas
            por_codigo.setdefault(fila["codigo"], []).append(fila)
    cambiar_solo, ya_estaban, revisar = [], [], []
    for grupo in por_codigo.values():
        if all(f["se_puede"] and f["precio_balanza"] == f["precio_nuevo"]
               and "sin_confirmar" not in f["avisos_codigo"]
               and "falta_precio" not in f["avisos_codigo"] for f in grupo):
            ya_estaban += grupo
            continue
        fila = grupo[0]
        # distinto_tivendo es normal recién subido; sin_confirmar obliga a enviarlo igual.
        serios = set(fila["avisos_codigo"]) - {"distinto_tivendo", "sin_confirmar"}
        salto = (abs(fila["precio_nuevo"] - fila["precio_balanza"]) > 0.3 * fila["precio_balanza"])
        desconocido = len(fila["avisos"]) != len(fila["avisos_codigo"])
        if len(grupo) == 1 and fila["se_puede"] and not serios and not salto and not desconocido:
            cambiar_solo.append(fila)
        else:
            revisar += grupo
    return cambiar_solo, ya_estaban, revisar


async def cambiar_subidos(articulos, avance=lambda _texto: None, resumen=None):
    """Lleva a las balanzas precios que ya están en Tivendo. Lo dudoso no se cambia.

    `resumen` se va completando para que quien llama sepa qué alcanzó a pasar si se cancela.
    """
    resumen = {} if resumen is None else resumen
    resumen.update({"ok": False, "ya_estaban": [], "hechos": [], "revisar": [],
                    "pendientes": [], "mensaje": ""})
    avance("Buscando los productos")
    consulta = await consultar(articulos, tivendo=False)
    if consulta["estado"] != "listo":
        resumen["mensaje"] = consulta["mensaje"]
        resumen["pendientes"] = list(articulos)
        return resumen
    seguros, resumen["ya_estaban"], resumen["revisar"] = _decidir(consulta["articulos"])
    pedidos = {a["codigo"]: a["precio"] for a in articulos}
    cortos = {a["codigo"] for a in articulos if a.get("corto")}
    distintos = [f for f in seguros
                 if f["codigo"] in cortos or pedidos.get(f["codigo"]) != f["precio_nuevo"]]
    for fila in distintos:
        fila["avisos"] = fila["avisos"] + ["El código del Excel no venía completo"
                                           if fila["codigo"] in cortos else "El precio no calza con el pedido"]
        fila["avisos_codigo"] = fila["avisos_codigo"] + ["otro"]
    resumen["revisar"] += distintos
    seguros = [f for f in seguros if f not in distintos]
    if seguros:
        avance(f"Cambiando {len(seguros)} precio(s)")
        # Mientras no haya respuesta, el resultado de estos es incierto.
        resumen["hechos"] = [{**f, "resultado": "incierto", "tivendo": "no_pedido",
                              "detalle": "Se interrumpió la espera."} for f in seguros]
        resumen["hechos"] = (await cambiar(seguros, tivendo=False, aceptar_avisos=False))["articulos"]
    codigos = [f["codigo"] for f in resumen["revisar"]]
    codigos += [f["codigo"] for f in resumen["hechos"] if f["resultado"] in ("sin_enviar", "rechazado")]
    resumen["pendientes"] = [{"codigo": c, "precio": pedidos[c]} for c in dict.fromkeys(codigos) if c in pedidos]
    resumen["ok"] = (not resumen["revisar"]
                     and all(f["resultado"] == "ok" for f in resumen["hechos"]))
    return resumen


def lineas_subidos(resumen):
    """Detalle para Telegram; vacío si ningún precio era de balanza."""
    if resumen.get("nota"):  # aquí no hay balanzas que cambiar
        return [f"ℹ️ {resumen['nota']}"]
    if "hechos" not in resumen:
        return []
    if resumen["mensaje"]:
        return [f"❌ Balanzas: {resumen['mensaje']} No se cambió ningún precio en ellas."]
    lineas = [linea_resultado(f) for f in resumen["hechos"]]
    if resumen["ya_estaban"]:
        lineas.append(f"Ya tenían el precio: {len(resumen['ya_estaban'])}.")
    for fila in resumen["revisar"]:
        avisos = ". ".join(avisos_visibles(fila, ("distinto_tivendo",))) or "Hay que revisarlo"
        lineas.append(f"⚠️ {fila['codigo']} {fila['nombre']} ({lugar(fila)}): sin cambiar, "
                      f"{pesos(fila['precio_balanza'])} → {pesos(fila['precio_nuevo'])}. {avisos}.")
    if resumen.get("sin_datos"):
        lineas.append("⚠️ No pude saber si son de balanza (no están en el listado de artículos): "
                      + ", ".join(resumen["sin_datos"][:10])
                      + (f" y {len(resumen['sin_datos']) - 10} más" if len(resumen["sin_datos"]) > 10 else "")
                      + ".")
    return ["Balanzas:", *lineas] if lineas else []


# ── Pendientes para confirmar por Telegram ─────────────────
def _archivo_revision(identificador):
    return ORDENES_DIR / f"revision-{identificador}.dat"


def guardar_revision(articulos):
    """El ciclo programado es otro proceso: deja en disco lo que el bot debe preguntar."""
    ORDENES_DIR.mkdir(parents=True, exist_ok=True)
    for archivo in ORDENES_DIR.glob("revision-*.dat"):
        try:
            if archivo.stat().st_mtime < time.time() - HORAS_REVISION * 3600:
                archivo.unlink()
        except OSError:
            pass
    identificador = secrets.token_hex(4)
    _archivo_revision(identificador).write_text(json.dumps(
        {"vence": time.time() + HORAS_REVISION * 3600, "articulos": articulos}), encoding="utf-8")
    return identificador


def tomar_revision(identificador):
    """Entrega los artículos una sola vez; None si ya se usó o venció."""
    if not re.fullmatch(r"[0-9a-f]{8}", identificador):
        return None
    archivo = _archivo_revision(identificador)
    try:
        datos = json.loads(archivo.read_text(encoding="utf-8"))
        archivo.unlink()
        return datos["articulos"] if datos["vence"] > time.time() else None
    except (OSError, ValueError, KeyError, TypeError):
        return None
