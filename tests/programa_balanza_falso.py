"""Imita «Cargar en LabelNet.exe» según ORDENES.md. No abre ventanas ni toca balanzas.

Lee «caso.json» de su carpeta: {"consultar": caso, "cambiar": caso, "productos": [...]}.
Deja una copia de cada pedido en «pedidos.jsonl».
"""
import json
import sys
import time
from pathlib import Path

carpeta = Path(__file__).parent
opciones = dict(zip(sys.argv[1::2], sys.argv[2::2]))
pedido = json.loads(Path(opciones["--orden"]).read_text(encoding="utf-8"))
with (carpeta / "pedidos.jsonl").open("a", encoding="utf-8") as registro:
    registro.write(json.dumps(pedido) + "\n")
config = json.loads((carpeta / "caso.json").read_text(encoding="utf-8"))
caso = config.get(pedido["accion"], "listo")
productos = config["productos"]


def responder(estado, articulos=(), mensaje="", salida=0):
    destino = Path(opciones["--respuesta"])
    destino.with_suffix(".tmp").write_text(json.dumps({
        "version": 1, "ok": estado == "listo", "estado": estado, "mensaje": mensaje,
        "articulos": list(articulos), "pasos": []}, ensure_ascii=False), encoding="utf-8")
    destino.with_suffix(".tmp").replace(destino)
    sys.exit(salida)


def fila(producto, precio):
    antes, sistema = producto["precio_balanza"], producto.get("precio_tivendo", producto["precio_balanza"])
    avisos = []
    if sum(p["codigo"] == producto["codigo"] for p in productos) > 1:
        avisos.append(("En 2 lugares: marca cuáles", "varios_lugares"))
    if antes == precio:
        avisos.append(("Ya tiene ese precio", "ya_tiene"))
    if not pedido["tivendo"] and sistema != precio:
        avisos.append(("Queda distinto a Tivendo", "distinto_tivendo"))
    if abs(precio - antes) > antes * 0.3:
        avisos.append(("Cambia mucho", "cambia_mucho"))
    if producto.get("sin_confirmar"):
        avisos = [a for a in avisos if a[1] != "ya_tiene"]
        avisos.append(("El último cambio no se confirmó en la balanza", "sin_confirmar"))
    return {"codigo": producto["codigo"], "nombre": producto["nombre"], "balanza": producto["balanza"],
            "plu": producto["plu"], "precio_balanza": antes, "precio_tivendo": sistema,
            "precio_nuevo": precio, "se_puede": True,
            "avisos": [a[0] for a in avisos], "avisos_codigo": [a[1] for a in avisos]}


if caso == "sin_respuesta":
    sys.exit(1)
if caso == "lento":
    time.sleep(1.2)
if caso == "ocupado":
    responder("ocupado", mensaje="El programa ya está trabajando. No se cambió nada.", salida=3)
if caso == "pedido_malo":
    responder("pedido_malo", mensaje="No pude leer el pedido.", salida=2)

if pedido["accion"].endswith("_plus"):
    filas = []
    for ruta in pedido["archivos"]:
        partes = Path(ruta).name.split()
        for linea in Path(ruta).read_bytes().decode("cp1252").split("\r\n")[:-1]:
            c = linea.split("\t")
            if len(c) != 17:
                responder("pedido_malo", mensaje=f"«{Path(ruta).name}» tiene datos que no corresponden.", salida=2)
            propio = next((p for p in productos if p["balanza"] == partes[0] and p["codigo"] == c[5]), None)
            mismo = propio if propio and propio["plu"] == c[0] else None
            ocupa = next((p for p in productos if p["balanza"] == partes[0] and p["plu"] == c[0]
                          and p["codigo"] != c[5]), None)
            hecha = {"codigo": c[5], "nombre": c[12], "balanza": partes[0], "plu": c[0],
                     "letra": partes[2].removesuffix(".txt"), "precio_nuevo": int(c[1]),
                     "precio_tivendo": int(c[1]), "ocupado_por": ocupa["nombre"] if ocupa else "",
                     "precio_balanza": (ocupa or mismo or {"precio_balanza": 0})["precio_balanza"], "se_puede": caso != "no_se_puede",
                     "avisos": ["El PLU está ocupado"] if ocupa else [],
                     "avisos_codigo": ["plu_ocupado"] if ocupa else []}
            if propio and not mismo:
                hecha["avisos"].append(f"Ese código ya está en el PLU {propio['plu']}")
                hecha["avisos_codigo"].append("codigo_en_otro_plu")
            if pedido["accion"] == "cargar_plus":
                hecha.update(resultado={"error": "sin_enviar", "incierto": "incierto"}.get(caso, "ok"),
                             detalle="" if caso == "listo" else "LabelNet no respondió.")
            filas.append(hecha)
    bien = pedido["accion"] == "consultar_plus" or caso not in ("error", "incierto")
    responder("listo" if bien else "error", filas, salida=0 if bien else 1)

filas = []
if pedido["accion"] == "consultar":
    if caso == "error":
        responder("error", mensaje="No encontré los productos guardados.", salida=1)
    for articulo in pedido["articulos"]:
        halladas = [fila(p, articulo["precio"]) for p in productos if p["codigo"] == articulo["codigo"]]
        filas += halladas or [{
            "codigo": articulo["codigo"], "nombre": "", "balanza": "", "plu": "", "precio_balanza": 0,
            "precio_tivendo": 0, "precio_nuevo": articulo["precio"], "se_puede": False,
            "avisos": ["No está en las balanzas"], "avisos_codigo": ["no_es_de_balanza"]}]
    responder("listo", filas)

for numero, articulo in enumerate(pedido["articulos"]):
    producto = next(p for p in productos if (p["codigo"], p["balanza"], p["plu"]) ==
                    (articulo["codigo"], articulo["balanza"], articulo["plu"]))
    hecha = fila(producto, articulo["precio"])
    hecha.update(tivendo="ok" if pedido["tivendo"] else "no_pedido", resultado="ok", detalle="")
    if caso == "sin_pantalla":
        hecha.update(tivendo="no_pedido", resultado="sin_enviar",
                     detalle="Windows está bloqueado o sin sesión abierta.")
    elif caso == "error" or (caso == "parcial" and numero):
        hecha.update(resultado="sin_enviar", detalle="LabelNet no respondió.")
    elif caso == "incierto":
        hecha.update(resultado="incierto", detalle="La balanza no confirmó.")
    elif caso == "tivendo_falla":
        hecha.update(tivendo="fallo", resultado="sin_enviar", detalle="Tivendo no respondió.")
    elif not pedido["aceptar_avisos"] and "cambia_mucho" in hecha["avisos_codigo"]:
        hecha.update(resultado="rechazado", detalle="Cambia más de 30 % y nadie lo confirmó.")
    filas.append(hecha)
bien = sum(f["resultado"] == "ok" for f in filas)
responder("sin_pantalla" if caso == "sin_pantalla" else "listo" if bien == len(filas)
          else "parcial" if bien else "error", filas,
          salida=4 if caso == "sin_pantalla" else 0 if bien == len(filas) else 1)
