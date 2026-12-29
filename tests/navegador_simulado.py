"""
Prueba de la sincronización completa en un navegador real, sin red ni claves.

    python tests/navegador_simulado.py

Todas las direcciones se responden aquí con páginas de mentira que imitan lo que
complica a las reales: el portal que pierde el primer clic, el ERP que vuelve solo
a su inicio y el informe de precios dentro de un marco.
"""
import asyncio
import json
import sys
import time
import tempfile
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openpyxl import Workbook

import credenciales
import sesion_sync
import sync_articulos
import sync_packs
import sync_precios
import utils

DEMORA_EXCEL = 2.0
logins = {"defontana": 0, "mercadohouse": 0}
cargas = []

LOGIN_PORTAL = """<input type=text><input type=password>
<button onclick="fetch('/entrar',{method:'POST'}).then(()=>location.href='/dashboard')">Confirmar</button>"""
# El primer clic en cada tarjeta se pierde, como en el portal real.
PORTAL = """<header><p>MERCADO HOUSE SPA</p></header><h3>Todos</h3>
<button data-u="https://tivendoapp.defontana.com/inicio">Punto de Ventas</button>
<button data-u="https://erp.defontana.com/#/dashboard">ERP Digital</button>
<script>for (const b of document.querySelectorAll('[data-u]')) { let n = 0;
  b.onclick = () => { if (++n > 1) window.open(b.dataset.u); }; }</script>"""
POS = """<div onclick="document.getElementById('m').hidden=false">Artículos</div>
<div id=m hidden><a href="/articulos/listado_articulos">Listado de artículos</a>
<a href="/articulos/packs">Packs</a></div>"""
EXPORTAR = "<button onclick=\"location.href='/excel/%s'\">Exportar</button>"
ERP = """<div>Inventario</div><div>Ventas</div><div id=v></div><script>
const ver = () => { document.getElementById('v').innerHTML =
  location.hash.includes('InformeListaPrecio') ? '<iframe src="/informe"></iframe>' : ''; };
onhashchange = ver; ver();
if (!sessionStorage.listo) setTimeout(() => { sessionStorage.listo = 1; location.hash = '#/Home'; }, 1500);
</script>"""
INFORME = """<label><input type=radio name=r>Todas</label><label><input type=radio name=r>Una en particular</label>
<select><option>(Seleccione)</option></select><a href="#" onclick="window.open('/excel/precios')">Exportar</a>
<script>setTimeout(() => document.querySelector('select').add(
  new Option('LISTA LOS LIBERTADORES 1476', '5')), 400)</script>"""
LOGIN_MH = """<input type=text><input type=password>
<button onclick="fetch('/entrar',{method:'POST'}).then(()=>location.href='/dashboard')">ENTRAR</button>"""
MH = """<h2 onclick="document.getElementById('i').hidden=false">Importadores</h2><div id=i hidden>
<button role=tab onclick="ver('ARTÍCULOS')">LISTA DE ARTÍCULOS</button>
<button role=tab onclick="ver('PACKS')">LISTA DE PACKS</button>
<button role=tab onclick="ver('PRECIOS')">LISTA DE PRECIOS</button><div id=c></div></div><script>
let local = '';
function ver(t) { document.getElementById('c').innerHTML =
  (t === 'PRECIOS' ? '<div role=combobox onclick="document.getElementById(\\'o\\').hidden=false">Local</div>' +
   '<div id=o hidden><div role=option onclick="local=this.textContent">LIBERTADOR 1476</div></div>' : '') +
  '<input type=file><button onclick="cargar(\\'' + t + '\\')">CARGAR LISTA DE ' + t + '</button>'; }
async function cargar(t) {
  const f = document.querySelector('input[type=file]').files[0];
  await fetch('/cargar', {method: 'POST', body: JSON.stringify({t, local, nombre: f.name, bytes: f.size})});
  const d = document.createElement('div'); d.setAttribute('role', 'alert');
  d.style = 'position:fixed;top:10px;width:400px;height:50px;background:rgb(40,160,60)';
  d.textContent = 'Archivo procesado correctamente'; document.body.append(d); }
</script>"""


def excel(nombre):
    if nombre == "precios":
        fila = "<tr><td></td><td>'A001</td><td>(1 - 1,000)</td><td>2,500</td></tr>"
        return ("<html><table>" + fila * 3 + "</table></html>").encode()
    libro = Workbook()
    libro.active.append(["Código", "Descripción"])
    libro.active.append(["A001", nombre])
    salida = BytesIO()
    libro.save(salida)
    return salida.getvalue()


async def responder(route):
    url = urlsplit(route.request.url)
    if url.path == "/entrar":
        logins["defontana" if "defontana" in url.hostname else "mercadohouse"] += 1
        return await route.fulfill(body="ok")
    if url.path == "/cargar":
        cargas.append(json.loads(route.request.post_data))
        return await route.fulfill(body="ok")
    if url.path.startswith("/excel/"):
        nombre = url.path.rsplit("/", 1)[1]
        await asyncio.sleep(DEMORA_EXCEL)
        extension = "xls" if nombre == "precios" else "xlsx"
        return await route.fulfill(body=excel(nombre), headers={
            "Content-Type": "application/octet-stream",
            "Content-Disposition": f'attachment; filename="{nombre}.{extension}"'})
    paginas = {
        ("portal.defontana.com", "/login"): LOGIN_PORTAL,
        ("portal.defontana.com", "/dashboard"): PORTAL,
        ("tivendoapp.defontana.com", "/inicio"): POS,
        ("tivendoapp.defontana.com", "/articulos/listado_articulos"): POS + EXPORTAR % "articulos",
        ("tivendoapp.defontana.com", "/articulos/packs"): POS + EXPORTAR % "packs",
        ("erp.defontana.com", "/"): ERP,
        ("erp.defontana.com", "/informe"): INFORME,
        ("mercadohouse.cl", "/login"): LOGIN_MH,
        ("mercadohouse.cl", "/dashboard"): "<p>Hola</p>",
        ("mercadohouse.cl", "/dashboard/configuracion"): MH,
    }
    html = paginas.get((url.hostname, url.path))
    if html is None:
        return await route.abort()
    await route.fulfill(body=f"<!doctype html><meta charset=utf-8><body>{html}",
                        content_type="text/html; charset=utf-8")


async def pagina_aislada(*args, **kwargs):
    browser, context, page = await utils.crear_pagina_trabajo(*args, **kwargs)
    await context.route("**/*", responder)
    return browser, context, page


async def main():
    sucursal = {"key": "LIBERTADOR", **sync_precios._cfg.SUCURSALES["LIBERTADOR"]}
    accesos = dict(TIVENDO_EMAIL="prueba@example.com", TIVENDO_PASSWORD="prueba",
                   MH_EMAIL="prueba@example.com", MH_PASSWORD="prueba")
    async def sin_guardar(*_args):
        pass
    fuentes = [modulo.FUENTE for modulo in (sync_articulos, sync_packs, sync_precios)]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        for fuente in fuentes:
            fuente.log_file = Path(tmp) / fuente.log_file.name
            fuente.log = utils.crear_logger(fuente.log_file)
        with patch.object(sesion_sync, "crear_pagina_trabajo", pagina_aislada), \
             patch.object(sesion_sync, "DESCARGA_DIR", Path(tmp) / "downloads"), \
             patch.object(utils, "DIAG_DIR", Path(tmp)), \
             patch.object(utils, "guardar_sesion_contexto", sin_guardar), \
             patch.object(sync_precios._cfg, "sucursal_activa", lambda: sucursal), \
             patch.multiple(credenciales, **accesos):
            inicio = time.monotonic()
            await sesion_sync.sincronizar_fuentes(*fuentes)
            segundos = time.monotonic() - inicio
        sobrantes = list((Path(tmp) / "downloads").iterdir())
    assert logins == {"defontana": 1, "mercadohouse": 1}, logins
    assert [c["t"] for c in cargas] == ["ARTÍCULOS", "PACKS", "PRECIOS"], cargas
    assert cargas[2]["local"] == "LIBERTADOR 1476", cargas
    assert all(c["bytes"] > 100 for c in cargas), cargas
    assert not sobrantes, sobrantes
    print(f"\nCORRECTO: 3 fuentes, 1 acceso por sistema, {segundos:.1f}s")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    asyncio.run(main())
