"""
PRECIOS: Tivendo ERP → Mercadohouse, para la sucursal activa.

Exporta Ventas > Informes de Ventas > Lista de Precios y lo carga en
Configuración > Importadores > Lista de Precios, en el local de la sucursal.
El recorrido común (accesos, descargas y cargas) está en sesion_sync.py.
"""

import asyncio
import re
import time
from html.parser import HTMLParser
from pathlib import Path

import config as _cfg
from app_paths import runtime_path
from sesion_sync import ERP, Fuente, ruta_erp, sincronizar_fuentes
from utils import en_hilo, esperar_carga_ligera, guardar_descarga_validada, pausa_corta, traer_al_frente

# Dirección propia del informe: evita el menú, cuyos enlaces suelen quedar tapados.
RUTA_LISTA_PRECIOS = "/Ventas/Ventas/InformesDeVenta/InformeListaPrecio"
RUTAS_INICIO_ERP = {"", "/", "/Home", "/dashboard"}
RUTAS_SIN_ACCESO = {"/PaginaNoEncontrada", "/PaginaSinAcceso"}
ESPERA_PROPAGACION = 45  # segundos entre exportaciones si el ERP aún no refleja los precios
MAX_EXPORTACIONES = 3

BOTONES_CONFIRMAR_EXPORTACION = (
    "Descargar",
    "Guardar",
    "Aceptar",
    "Excel",
    "Exportar",
    "Generar",
    "Continuar",
)

# Los precios que Upload Precios acaba de confirmar. El menú los informa antes de
# sincronizar, para no llevar a Mercadohouse una lista que el ERP aún no actualiza.
PRECIOS_ESPERADOS: dict[str, int] = {}


# ── Lectura del Excel exportado ───────────────────────────────────────────────
class _TablaPreciosParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fila_actual = None
        self.celda_actual = None
        self.filas = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "tr":
            self.fila_actual = []
        elif tag == "td" and self.fila_actual is not None:
            self.celda_actual = []

    def handle_data(self, data):
        if self.celda_actual is not None:
            self.celda_actual.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "td" and self.celda_actual is not None:
            self.fila_actual.append("".join(self.celda_actual).strip())
            self.celda_actual = None
        elif tag == "tr" and self.fila_actual is not None:
            self.filas.append(self.fila_actual)
            self.fila_actual = None


def leer_precios_exportados(archivo: Path) -> dict[str, int]:
    """Lee las columnas código/precio del XLS HTML o XLSX de Defontana."""
    with archivo.open("rb") as handle:
        if handle.read(2) == b"PK":
            from openpyxl import load_workbook
            handle.seek(0)
            workbook = load_workbook(handle, read_only=True, data_only=True)
            try:
                filas = (fila for hoja in workbook.worksheets
                         for fila in hoja.iter_rows(values_only=True))
                precios = {}
                for fila in filas:
                    if len(fila) < 4:
                        continue
                    codigo = str(fila[1] or "").lstrip("'").strip().upper()
                    valor = fila[3]
                    precio = (str(int(valor)) if isinstance(valor, (int, float)) else
                              str(valor or "").replace(",", "").replace(".", "").strip())
                    if codigo and precio.isdigit():
                        precios[codigo] = int(precio)
                return precios
            finally:
                workbook.close()
    contenido = archivo.read_text(encoding="latin-1", errors="replace")
    parser = _TablaPreciosParser()
    parser.feed(contenido)
    precios = {}
    for fila in parser.filas:
        if len(fila) < 4:
            continue
        codigo = fila[1].replace("\xa0", "").lstrip("'").strip().upper()
        precio = fila[3].replace("\xa0", "").replace(",", "").replace(".", "").strip()
        if codigo and precio.isdigit():
            precios[codigo] = int(precio)
    return precios


def comparar_precios_exportados(
    archivo: Path,
    esperados: dict[str, int],
) -> dict[str, tuple[int, int | None]]:
    actuales = leer_precios_exportados(archivo)
    return {
        codigo: (precio, actuales.get(codigo))
        for codigo, precio in esperados.items()
        if actuales.get(codigo) != precio
    }


# ── Exportación desde el informe ──────────────────────────────────────────────
async def _click_boton_confirmacion_exportacion(page_like, log_fn) -> bool:
    """Confirma la ventana de exportación de Tivendo si pide un clic."""
    for texto in BOTONES_CONFIRMAR_EXPORTACION:
        for candidato in (
            page_like.get_by_role("button", name=texto, exact=False),
            page_like.get_by_role("link", name=texto, exact=False),
            page_like.locator(f"input[value*='{texto}']"),
        ):
            try:
                # Consultar cuántos hay es inmediato; esperar cada texto sumaba segundos.
                if await candidato.count() > 0 and await candidato.first.is_visible():
                    await candidato.first.click(force=True, timeout=3000)
                    log_fn("  Ventana de exportación confirmada")
                    return True
            except Exception:
                pass
    return False


async def exportar_precios_tivendo(erp_page, report_frame, carpeta_descarga, log_fn, turno=None):
    """Escucha ambas páginas antes del clic y cierra popups tras guardar el Excel."""
    turno = turno or asyncio.Lock()
    exportar = report_frame.locator(
        "a:has-text('Exportar'), button:has-text('Exportar'), input[value='Exportar']"
    ).last
    await exportar.wait_for(state="visible", timeout=15000)
    recibido = asyncio.get_running_loop().create_future()
    popups = []
    confirmaciones = []

    def al_descargar(download):
        if not recibido.done():
            recibido.set_result(download)

    async def confirmar(popup):
        try:
            await esperar_carga_ligera(popup)
            limite = time.monotonic() + 15
            while not recibido.done() and not popup.is_closed() and time.monotonic() < limite:
                for marco in popup.frames:
                    if await _click_boton_confirmacion_exportacion(marco, log_fn):
                        return
                await pausa_corta(0.3)
        except Exception as error:
            log_fn(f"  Ventana de exportación todavía no lista: {type(error).__name__}")

    def al_abrir_popup(popup):
        popups.append(popup)
        popup.on("download", al_descargar)
        confirmaciones.append(asyncio.create_task(confirmar(popup)))

    erp_page.on("download", al_descargar)
    erp_page.on("popup", al_abrir_popup)
    try:
        log_fn("Pulsando Exportar; escuchando la página y cualquier ventana nueva...")
        async with turno:
            await traer_al_frente(erp_page)
            await exportar.click(force=True, no_wait_after=True)
            # Conservar el turno hasta que la ventana nueva termine de abrirse.
            limite = time.monotonic() + 5
            while not popups and not recibido.done() and time.monotonic() < limite:
                await pausa_corta(0.05)
        try:
            download = await asyncio.wait_for(recibido, timeout=300)
        except asyncio.TimeoutError as exc:
            detalle = ("la ventana no entregó el archivo" if popups
                       else "no comenzó la descarga ni apareció una ventana")
            raise RuntimeError(f"Lista de Precios: {detalle}") from exc
        log_fn("Descarga detectada; esperando que termine y comprobando el Excel...")
        return await guardar_descarga_validada(
            download, carpeta_descarga, "lista_precios.xls", log_fn, leer_precios_exportados)
    finally:
        erp_page.remove_listener("download", al_descargar)
        erp_page.remove_listener("popup", al_abrir_popup)
        for popup in popups:
            popup.remove_listener("download", al_descargar)
        for tarea in confirmaciones:
            tarea.cancel()
        await asyncio.gather(*confirmaciones, return_exceptions=True)
        async with turno:
            await asyncio.gather(*(popup.close() for popup in popups if not popup.is_closed()),
                                 return_exceptions=True)
        if not recibido.done():
            recibido.cancel()


# ── Informe Lista de Precios del ERP ──────────────────────────────────────────
async def _buscar_formulario(page, limite=30):
    """Marco con el formulario; vuelve a abrir el informe si el ERP regresa a su inicio."""
    fin = time.monotonic() + limite
    while time.monotonic() < fin:
        if ruta_erp(page) in RUTAS_SIN_ACCESO:
            raise PermissionError("El usuario de Tivendo no tiene acceso al informe Lista de Precios del ERP")
        if ruta_erp(page) in RUTAS_INICIO_ERP:
            await _ir_a_informe(page)
            await pausa_corta(0.5)
            continue
        for marco in page.frames:
            try:
                if (await marco.locator("input[type='radio']:visible").count() > 0
                        and await marco.locator("select").count() > 0):
                    return marco
            except Exception:
                pass  # El ERP puede reemplazar el marco mientras lo carga.
        await pausa_corta(0.3)
    raise RuntimeError("El ERP no terminó de mostrar el formulario de Lista de Precios")


async def _ir_a_informe(page):
    await page.goto(f"https://erp.defontana.com/#{RUTA_LISTA_PRECIOS}",
                    wait_until="domcontentloaded", timeout=30000)


async def abrir_informe_precios(page, log_fn):
    log_fn("Abriendo el informe Lista de Precios por su dirección...")
    await _ir_a_informe(page)
    try:
        return await _buscar_formulario(page)
    except RuntimeError:
        log_fn("El informe quedó incompleto; recargando...")
        await page.reload(wait_until="domcontentloaded", timeout=30000)
        return await _buscar_formulario(page)


async def seleccionar_lista(marco, lista, log_fn):
    """Marca «Una en particular» y elige la lista de precios de la sucursal."""
    resultado = await marco.evaluate(
        """() => {
            const radios = document.querySelectorAll('input[type="radio"]');
            for (const r of radios) {
                const txt = (r.parentElement?.innerText || r.labels?.[0]?.innerText || '');
                if (txt.toLowerCase().includes('una en particular')) { r.click(); return true; }
            }
            if (radios.length >= 2) { radios[1].click(); return true; }
            return false;
        }"""
    )
    if not resultado:
        raise RuntimeError("No se encontró la opción para elegir una lista de precios en particular")
    selector = marco.locator("select").first
    await selector.wait_for(state="visible", timeout=10000)
    palabras = lista.split()
    clave = palabras[1] if len(palabras) > 1 else lista
    try:
        # La lista puede poblarse después de que aparezca el selector.
        await selector.locator("option").filter(
            has_text=re.compile(re.escape(clave), re.IGNORECASE)
        ).first.wait_for(state="attached", timeout=15000)
    except Exception:
        pass  # Abajo se informan las opciones que sí aparecieron.
    opciones = await marco.evaluate(
        "() => Array.from(document.querySelectorAll('select option'))"
        ".map(o => ({v: o.value, t: o.text.trim()}))"
    )
    elegida = (next((o for o in opciones if lista.upper() in o["t"].upper()), None)
               or next((o for o in opciones if clave.upper() in o["t"].upper()), None))
    if not elegida:
        raise RuntimeError(f"No se encontró '{lista}'. Opciones: {[o['t'] for o in opciones]}")
    await selector.select_option(value=elegida["v"])
    await pausa_corta(0.2)
    log_fn(f"✓ Lista seleccionada: {elegida['t']}")


class Precios(Fuente):
    nombre = "Precios"
    modulo = ERP
    archivo_respaldo = "lista_precios.xls"
    pestana_mh = "LISTA DE PRECIOS"
    botones_mh = ("CARGAR LISTA DE PRECIOS",)

    def preparar(self):
        # Se fija al comenzar: si alguien cambia la sucursal a mitad de camino, la
        # lista descargada y el local donde se carga siguen siendo de la misma.
        self.sucursal = _cfg.sucursal_activa()
        super().preparar()

    def describir(self):
        return (
            f"🏬 Sucursal activa : {self.sucursal['nombre']}",
            f"   Lista Tivendo   : {self.sucursal['tivendo_lista_erp']}",
            f"   Local Mercadohouse : {self.sucursal['mh_local']}",
        )

    async def descargar(self, page, carpeta, turno, al_pulsar):
        with self.medidor.etapa("Abrir Lista de Precios"):
            marco = await abrir_informe_precios(page, self.log)
        with self.medidor.etapa("Seleccionar lista de la sucursal"):
            await seleccionar_lista(marco, self.sucursal["tivendo_lista_erp"], self.log)
        esperados = dict(PRECIOS_ESPERADOS)
        intentos = MAX_EXPORTACIONES if esperados else 1
        for intento in range(1, intentos + 1):
            with self.medidor.etapa("Exportar precios de Tivendo"):
                self.log(f"Exportando la lista de precios (intento {intento}/{intentos})")
                nombre, ruta = await exportar_precios_tivendo(page, marco, carpeta, self.log, turno)
            if not esperados:
                return nombre, ruta
            diferencias = await en_hilo(comparar_precios_exportados, Path(ruta), esperados)
            if not diferencias:
                self.log(f"✓ ERP confirmado: {len(esperados)} precio(s) coinciden "
                         "con el cambio recién aplicado")
                return nombre, ruta
            self.log(f"ERP aún no refleja {len(diferencias)} de {len(esperados)} precio(s).")
            for codigo, (esperado, actual) in list(diferencias.items())[:10]:
                self.log(f"  {codigo}: esperado {esperado}, exportado {actual}")
            if intento < intentos:
                self.medidor.informar_etapa("Esperar que el ERP refleje los precios")
                self.log(f"Esperando {ESPERA_PROPAGACION}s y volviendo a exportar la lista...")
                await asyncio.sleep(ESPERA_PROPAGACION)
        raise RuntimeError(
            "El ERP no actualizó los precios a tiempo; "
            "se canceló la carga a Mercadohouse para no subir valores antiguos.")

    async def preparar_carga(self, page):
        local = self.sucursal["mh_local"]
        self.log(f"Seleccionando local {local}...")
        selector = page.get_by_role("combobox")
        await selector.wait_for(state="visible", timeout=15000)
        await selector.click()
        await pausa_corta(0.2)
        await page.get_by_role("option", name=local).click()
        await pausa_corta(0.2)
        self.log("✓ Local seleccionado")


FUENTE = Precios(runtime_path("log_sync.txt"))


if __name__ == "__main__":
    asyncio.run(sincronizar_fuentes(FUENTE))
