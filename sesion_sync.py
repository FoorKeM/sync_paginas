"""
Base común de las sincronizaciones Tivendo → Mercadohouse.

Antes cada módulo abría su navegador e iniciaba sesión en los dos sistemas por
su cuenta, uno detrás de otro. Aquí se hace una sola vez para todas las fuentes:

  - Un inicio de sesión en Defontana. Punto de Ventas (artículos y packs) y ERP
    (precios) descargan a la vez, cada uno en su pestaña.
  - Un inicio de sesión en Mercadohouse, en otro navegador, mientras se descarga.
  - Las cargas van de a una y en el orden pedido: los artículos tienen que existir
    en Mercadohouse antes que sus packs y sus precios.

Cada fuente (sync_articulos, sync_packs, sync_precios) solo describe lo suyo:
de dónde baja su Excel y en qué pestaña de Mercadohouse se carga.
"""

import asyncio
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from app_paths import DESCARGA_DIR, USER_DATA_DIR, configure_playwright_browsers
configure_playwright_browsers()
from playwright.async_api import async_playwright

import catalogo
import credenciales
from utils import (
    ErrorAccesoDefontana,
    ErrorCredenciales,
    ErrorEtapaFuente,
    MedidorEtapas,
    abrir_modulo_defontana,
    abrir_seccion_pos,
    asegurar_empresa_mercadohouse,
    asegurar_punto_ventas_abierto,
    crear_logger,
    crear_pagina_trabajo,
    en_hilo,
    esperar_confirmacion_carga_mercadohouse,
    exportar_excel_pos,
    guardar_diagnostico,
    ir_a_importadores_mercadohouse,
    login_mercadohouse,
    login_tivendo,
    pausa_corta,
    rotar_log,
    subir_archivo_mercadohouse,
)

PORTAL_DASHBOARD_URL = "https://portal.defontana.com/dashboard"
ERP_DASHBOARD_URL = "https://erp.defontana.com/#/dashboard"
CONTROLES_ERP = ("Inventario", "Ventas", "Clientes y Productos", "Listado de Documentos")

POS = "pos"
ERP = "erp"


def ruta_erp(page):
    """Pantalla abierta en el ERP («/Home», «/Ventas/…») o None si no es el ERP."""
    destino = urlsplit(page.url)
    if destino.hostname != "erp.defontana.com":
        return None
    return destino.fragment.split("?", 1)[0]


class Fuente:
    """Una planilla que se descarga de Tivendo y se carga en Mercadohouse."""

    nombre = ""            # «Artículos»: aparece en registros, errores y Telegram
    modulo = POS           # Dónde se descarga: POS o ERP
    archivo_respaldo = ""  # Nombre si Defontana no propone uno
    pestana_mh = ""        # Pestaña de Configuración > Importadores
    botones_mh = ()        # Botones de carga, en orden de preferencia

    def __init__(self, log_file):
        self.log_file = log_file
        self.log = crear_logger(log_file)
        self.medidor = MedidorEtapas(self.log, self.nombre)

    def describir(self):
        """Líneas propias para el encabezado del registro."""
        return ()

    def preparar(self):
        rotar_log(self.log_file)
        self.medidor = MedidorEtapas(self.log, self.nombre)
        self.log("=" * 55)
        self.log(f"INICIO SINCRONIZACIÓN DE {self.nombre.upper()} TIVENDO → MERCADOHOUSE")
        for linea in self.describir():
            self.log(linea)
        self.log("=" * 55)

    async def descargar(self, page, carpeta, turno, al_pulsar):
        """Deja el Excel validado en `carpeta` y devuelve (nombre, ruta)."""
        raise NotImplementedError

    def recordar(self, ruta):
        """Guarda lo que otros pasos necesitan del Excel, que se borra al terminar."""

    async def preparar_carga(self, page):
        """Opciones previas de la pestaña de carga, como el local de los precios."""

    async def cargar(self, page, nombre, ruta):
        await ir_a_importadores_mercadohouse(page, self.pestana_mh, self.log)
        await self.preparar_carga(page)
        with self.medidor.etapa(f"Subir {self.nombre.lower()} a Mercadohouse"):
            await subir_archivo_mercadohouse(page, ruta, nombre, self.botones_mh, self.log)
            await esperar_confirmacion_carga_mercadohouse(page, self.log)


class FuentePOS(Fuente):
    """Fuente que sale de un listado de Punto de Ventas con botón Exportar."""

    seccion = ""
    catalogo = ""  # Parte del catálogo local que sale de este listado

    def recordar(self, ruta):
        catalogo.guardar(USER_DATA_DIR, self.catalogo, ruta)

    async def descargar(self, page, carpeta, turno, al_pulsar):
        with self.medidor.etapa(f"Abrir {self.seccion}"):
            async with turno:
                await abrir_seccion_pos(page, self.seccion, self.log)
        with self.medidor.etapa(f"Exportar {self.nombre.lower()} de Tivendo"):
            return await exportar_excel_pos(
                page, carpeta, self.archivo_respaldo, self.log,
                turno=turno, al_pulsar=al_pulsar,
            )


class SesionDefontana:
    """Navegador con un solo acceso a Defontana; cada módulo se abre una vez."""

    def __init__(self, playwright, carpeta, log, medidor):
        self.playwright, self.carpeta = playwright, carpeta
        self.log, self.medidor = log, medidor
        self.browser = self.context = self.page = None
        self.modulos = {}
        # El navegador puede perder un clic hecho en una pestaña mientras otra se
        # abre o se cierra (medido en el Buscador de Códigos): se hacen por turno.
        self.turno = asyncio.Lock()

    async def abrir(self):
        correo, clave = credenciales.TIVENDO_EMAIL, credenciales.TIVENDO_PASSWORD
        self.browser, self.context, self.page = await crear_pagina_trabajo(
            self.playwright, carpeta_descarga=str(self.carpeta))
        with self.medidor.etapa("Login Tivendo"):
            await login_tivendo(self.page, correo, clave, self.log)
        with self.medidor.etapa("Verificar empresa"):
            await asegurar_empresa_mercadohouse(self.page, self.log, correo, clave)

    async def _portal(self):
        """Pestaña del portal; se abre otra si un módulo quedó en la misma."""
        if self.page.is_closed() or self.page in self.modulos.values():
            self.page = await self.context.new_page()
            await self.page.goto(PORTAL_DASHBOARD_URL, wait_until="domcontentloaded", timeout=30000)
        return self.page

    async def modulo(self, cual):
        if cual in self.modulos:
            return self.modulos[cual]
        nombre = "Punto de Ventas" if cual == POS else "ERP Digital"
        with self.medidor.etapa(f"Abrir {nombre}"):
            async with self.turno:
                portal = await self._portal()
                if cual == POS:
                    page = await asegurar_punto_ventas_abierto(self.context, portal, self.log)
                else:
                    page = await abrir_modulo_defontana(
                        self.context, portal, nombre, "erp.defontana.com",
                        CONTROLES_ERP, self.log, url_directa=ERP_DASHBOARD_URL)
                self.modulos[cual] = page
            if cual == ERP:
                await self._esperar_inicio_erp(page)
        return page

    async def _esperar_inicio_erp(self, page, limite=8):
        """Al terminar de cargar, el ERP va solo a #/Home y descarta lo que se haya abierto."""
        fin = time.monotonic() + limite
        while time.monotonic() < fin and ruta_erp(page) != "/Home":
            await pausa_corta(0.2)

    async def cerrar(self):
        if self.browser:
            await self.browser.close()


class SesionMercadohouse:
    """Navegador aparte, para que sus pestañas no interfieran con las descargas."""

    def __init__(self, playwright, log, medidor):
        self.playwright, self.log, self.medidor = playwright, log, medidor
        self.browser = self.page = None

    async def abrir(self):
        self.browser, _, self.page = await crear_pagina_trabajo(self.playwright)
        with self.medidor.etapa("Login Mercadohouse"):
            await login_mercadohouse(
                self.page, credenciales.MH_EMAIL, credenciales.MH_PASSWORD, self.log)

    async def cerrar(self):
        if self.browser:
            await self.browser.close()


def _error_principal(error):
    """Saca del grupo el error que decide qué hacer: primero los de acceso."""
    if not isinstance(error, BaseExceptionGroup):
        return error
    errores = [_error_principal(e) for e in error.exceptions]
    for tipo in (ErrorCredenciales, ErrorAccesoDefontana):
        for candidato in errores:
            if isinstance(candidato, tipo):
                return candidato
    return errores[0]


class Sincronizador:
    """Descarga y carga varias fuentes con una sola sesión en cada sistema.

    `completadas` y `errores` se actualizan a medida que avanza, para que un
    reintento repita solo lo que falta. Si falla un inicio de sesión no hay nada
    que rescatar y `ejecutar` lanza el error.
    """

    def __init__(self, fuentes):
        self.fuentes = list(fuentes)
        self.completadas = []
        self.errores = {}
        self.medidor = MedidorEtapas(self._registrar, "Accesos")

    def _registrar(self, mensaje):
        """Los pasos compartidos se muestran una vez y quedan en cada registro."""
        primera, *otras = self.fuentes
        primera.log(mensaje)
        for fuente in otras:
            fuente.log.solo_archivo(mensaje)

    async def ejecutar(self):
        for fuente in self.fuentes:
            fuente.preparar()
        inicio = time.monotonic()
        DESCARGA_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="sync-", dir=DESCARGA_DIR,
                                         ignore_cleanup_errors=True) as carpeta:
            async with async_playwright() as playwright:
                defontana = SesionDefontana(playwright, Path(carpeta), self._registrar, self.medidor)
                mercadohouse = SesionMercadohouse(playwright, self._registrar, self.medidor)
                try:
                    async with asyncio.TaskGroup() as grupo:
                        recibidos = {f: asyncio.get_running_loop().create_future() for f in self.fuentes}
                        grupo.create_task(self._descargar(defontana, recibidos, Path(carpeta)))
                        grupo.create_task(self._cargar(mercadohouse, recibidos))
                except BaseExceptionGroup as error:
                    raise _error_principal(error) from error
                finally:
                    await asyncio.gather(defontana.cerrar(), mercadohouse.cerrar(),
                                         return_exceptions=True)
                    self.medidor.resumen()
                    self._registrar(f"Tiempo total: {time.monotonic() - inicio:.1f}s")

    async def _abrir(self, sesion, proceso):
        try:
            await sesion.abrir()
        except (ErrorCredenciales, ErrorAccesoDefontana):
            raise
        except Exception as error:
            etapa = self.medidor.ultima_etapa or "Abrir navegador"
            self._registrar(f"❌ ERROR en «{etapa}»: {error}")
            if sesion.page:
                await self._diagnostico(sesion.page, error, proceso, self._registrar, self.medidor)
            raise ErrorEtapaFuente("Accesos", etapa, error) from error

    async def _descargar(self, defontana, recibidos, carpeta):
        await self._abrir(defontana, "login_defontana")
        por_modulo = {POS: [], ERP: []}
        for fuente in self.fuentes:
            por_modulo[fuente.modulo].append(fuente)
        # Se abre primero Punto de Ventas y se pide su primer Excel. Mientras el
        # servidor lo genera se abre el ERP, y así ningún módulo espera al otro.
        erp_puede_abrir = asyncio.Event()
        if not por_modulo[POS]:
            erp_puede_abrir.set()

        async def bajar(cual):
            try:
                if cual == ERP:
                    await erp_puede_abrir.wait()
                await self._descargar_modulo(
                    defontana, cual, por_modulo[cual], recibidos, carpeta, erp_puede_abrir.set)
            finally:
                erp_puede_abrir.set()

        async with asyncio.TaskGroup() as grupo:
            for cual, fuentes in por_modulo.items():
                if fuentes:
                    grupo.create_task(bajar(cual))

    async def _descargar_modulo(self, defontana, cual, fuentes, recibidos, carpeta, al_pulsar):
        descargadas = []
        for fuente in fuentes:
            page = defontana.page
            try:
                page = await defontana.modulo(cual)
                destino = carpeta / f"{cual}-{fuentes.index(fuente)}"
                descarga = await fuente.descargar(page, destino, defontana.turno, al_pulsar)
                recibidos[fuente].set_result(descarga)
                descargadas.append((fuente, descarga[1]))
            except (ErrorCredenciales, ErrorAccesoDefontana):
                raise
            except Exception as error:
                await self._anotar_error(fuente, error, page)
                recibidos[fuente].set_result(None)
        # Al final, para no demorar las descargas; mientras tanto se está cargando.
        for fuente, ruta in descargadas:
            try:
                await en_hilo(fuente.recordar, ruta)
            except Exception as error:
                fuente.log(f"No se pudo guardar el catálogo local: {type(error).__name__}")

    async def _cargar(self, mercadohouse, recibidos):
        await self._abrir(mercadohouse, "login_mercadohouse")
        for fuente in self.fuentes:
            descarga = await recibidos[fuente]
            if descarga is None:
                continue
            try:
                await fuente.cargar(mercadohouse.page, *descarga)
            except Exception as error:
                await self._anotar_error(fuente, error, mercadohouse.page)
                continue
            self.completadas.append(fuente)
            fuente.log(f"✅ SINCRONIZACIÓN DE {fuente.nombre.upper()} COMPLETADA")
            fuente.medidor.resumen()

    async def _anotar_error(self, fuente, error, page):
        etapa = fuente.medidor.ultima_etapa or self.medidor.ultima_etapa or "Inicio"
        completo = ErrorEtapaFuente(fuente.nombre, etapa, error)
        completo.__cause__ = error
        self.errores[fuente] = completo
        fuente.log(f"❌ ERROR: {completo}")
        await self._diagnostico(page, error, f"sync_{fuente.nombre}", fuente.log, fuente.medidor)
        fuente.medidor.resumen()

    @staticmethod
    async def _diagnostico(page, error, proceso, log, medidor):
        try:
            await guardar_diagnostico(page, error, log, proceso, medidor)
        except Exception as exc:
            log(f"No se pudo guardar el diagnóstico: {type(exc).__name__}")


async def sincronizar_fuentes(*fuentes):
    """Sincroniza las fuentes una vez; lanza el primer error si alguna falla."""
    sincronizador = Sincronizador(fuentes)
    await sincronizador.ejecutar()
    for error in sincronizador.errores.values():
        raise error
