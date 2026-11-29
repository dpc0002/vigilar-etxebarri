#!/usr/bin/env python3
"""
Vigila la web de Viviendas de Vizcaya y avisa por Telegram cuando cambia algo
relevante en la promoción de Etxebarri (Uribarri 90):
  - aparece un formulario, campos o palabras típicas de inscripción en su ficha,
  - la ficha se mueve, redirige o desaparece,
  - aparecen o desaparecen enlaces a Etxebarri/Uribarri en los listados o la portada.

Variables de entorno: TELEGRAM_TOKEN, TELEGRAM_CHAT_ID
Opcional: PRUEBA=1 envía solo un mensaje de prueba.
"""

import datetime as dt
import json
import os
import time
from pathlib import Path
from urllib.parse import urldefrag, urljoin

import requests
from bs4 import BeautifulSoup

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
ARCHIVO_ESTADO = Path(__file__).with_name("estado.json")

PAGINAS = {
    "Ficha de Etxebarri": {
        "url": "https://viviendas.eus/promociones/proximas-promociones/etxebarri-uribarri90/",
        "buscar_formulario": True,
    },
    "Listado de promociones a la venta": {
        "url": "https://viviendas.eus/promociones/promociones-a-la-venta/",
        "buscar_formulario": False,
    },
    "Listado de próximas promociones": {
        "url": "https://viviendas.eus/promociones/proximas-promociones/",
        "buscar_formulario": False,
    },
    "Portada": {
        "url": "https://viviendas.eus/",
        "buscar_formulario": False,
    },
}

# Textos que aparecen en las fichas con formulario abierto (sacados de la ficha de
# Igorre - Garbe) y que hoy NO están en la ficha de Etxebarri. Ojo: "formulario" y
# "política de privacidad" ya salen en el pie de página, por eso no se usan.
PALABRAS_FORMULARIO = [
    "lista de interesados", "inscribirse", "inscríbete", "apúntate", "apuntate",
    "finalidad de la compra", "en qué tipo de vivienda", "código postal",
    "he leído, comprendo y acepto", "nombre", "apellido", "teléfono", "enviar",
    "observaciones", "disponibilidad y planos", "dossier informativo",
    "memoria de calidades", "primera vivienda habitual",
]
# Etiquetas de estado de la obra (hoy la ficha dice "En construcción").
FRASES_ESTADO = [
    "en construcción", "próximamente", "finalizada", "totalmente finalizada",
    "en venta", "últimas viviendas", "vendida",
]
PALABRAS_PROMOCION = ["etxebarri", "uribarri"]

FALLOS_ANTES_DE_AVISAR = 8  # unas 2 horas si se revisa cada 15 minutos
DIAS_ENTRE_LATIDOS = 7      # mensaje semanal de "sigo vigilando"

CABECERAS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept-Language": "es-ES,es;q=0.9,eu;q=0.8",
}


def telegram(texto):
    r = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        data={"chat_id": CHAT_ID, "text": texto[:4000], "disable_web_page_preview": "true"},
        timeout=30,
    )
    r.raise_for_status()


def descargar(url):
    for _ in range(3):
        try:
            return requests.get(url, headers=CABECERAS, timeout=30)
        except requests.RequestException:
            time.sleep(10)
    return None


def analizar(url):
    r = descargar(url)
    if r is None:
        return None
    sopa = BeautifulSoup(r.text, "html.parser")
    for etiqueta in sopa(["script", "style", "noscript"]):
        etiqueta.decompose()

    enlaces = set()
    for a in sopa.find_all("a", href=True):
        destino = urldefrag(urljoin(r.url, a["href"]))[0].split("?")[0].lower()
        if any(p in destino for p in PALABRAS_PROMOCION):
            enlaces.add(destino)

    campos = [c for c in sopa.find_all(["input", "textarea", "select"])
              if (c.get("type") or "").lower() != "hidden"]

    texto = sopa.get_text(" ", strip=True).lower()
    for c in sopa.find_all(["input", "textarea", "select", "button"]):
        for atributo in ("placeholder", "name", "value", "aria-label"):
            if c.get(atributo):
                texto += " " + str(c.get(atributo)).lower()

    return {
        "estado_http": r.status_code,
        "url_final": urldefrag(r.url)[0],
        "formularios": len(sopa.find_all("form")),
        "campos": len(campos),
        "iframes": len(sopa.find_all("iframe")),
        "palabras": sorted(p for p in PALABRAS_FORMULARIO if p in texto),
        "estado_obra": sorted(p for p in FRASES_ESTADO if p in texto),
        "enlaces_etxebarri": sorted(enlaces),
    }


def comparar(cfg, antes, ahora):
    cambios, urgente = [], False
    if ahora["estado_http"] != antes["estado_http"]:
        cambios.append(f"El código de respuesta pasó de {antes['estado_http']} a "
                       f"{ahora['estado_http']} (la página puede haberse movido o eliminado).")
        urgente = urgente or cfg["buscar_formulario"]
    if ahora["url_final"] != antes["url_final"]:
        cambios.append(f"Ahora redirige a: {ahora['url_final']}")
        urgente = True

    nuevos = set(ahora["enlaces_etxebarri"]) - set(antes["enlaces_etxebarri"])
    quitados = set(antes["enlaces_etxebarri"]) - set(ahora["enlaces_etxebarri"])
    for e in sorted(nuevos):
        cambios.append(f"Nuevo enlace a Etxebarri: {e}")
        if "promociones-a-la-venta" in e:
            urgente = True
    for e in sorted(quitados):
        cambios.append(f"Ha desaparecido el enlace: {e}")

    if cfg["buscar_formulario"]:
        for clave, nombre in (("formularios", "formularios"),
                              ("campos", "campos para rellenar"),
                              ("iframes", "bloques incrustados")):
            if ahora[clave] > antes[clave]:
                cambios.append(f"Más {nombre}: de {antes[clave]} a {ahora[clave]}.")
                urgente = True
        nuevas = set(ahora["palabras"]) - set(antes["palabras"])
        if nuevas:
            cambios.append("Nuevos textos de formulario: " + ", ".join(sorted(nuevas)))
            urgente = True
        antes_estado = antes.get("estado_obra", ahora["estado_obra"])
        if ahora["estado_obra"] != antes_estado:
            cambios.append(f"Cambia el estado de la obra: {', '.join(antes_estado) or '(nada)'} "
                           f"→ {', '.join(ahora['estado_obra']) or '(nada)'}")
    return cambios, urgente


def main():
    if os.environ.get("PRUEBA") == "1":
        telegram("👋 Mensaje de prueba: el bot de Etxebarri funciona correctamente.")
        return

    estado = (json.loads(ARCHIVO_ESTADO.read_text(encoding="utf-8"))
              if ARCHIVO_ESTADO.exists() else {})
    previas = estado.get("paginas", {})
    fallos = estado.get("fallos", {})
    nuevas = dict(previas)
    bloques, urgente, mensajes_fallo = [], False, []

    for nombre, cfg in PAGINAS.items():
        datos = analizar(cfg["url"])
        if datos is None:
            fallos[nombre] = fallos.get(nombre, 0) + 1
            if fallos[nombre] == FALLOS_ANTES_DE_AVISAR:
                mensajes_fallo.append(f"⚠️ No consigo acceder a «{nombre}» desde hace un rato:\n"
                                      f"{cfg['url']}\nPuede ser una caída puntual de la web.")
            continue
        fallos.pop(nombre, None)
        nuevas[nombre] = datos
        if nombre in previas:
            cambios, es_urgente = comparar(cfg, previas[nombre], datos)
            if cambios:
                urgente = urgente or es_urgente
                bloques.append(f"▶ {nombre}\n{cfg['url']}\n" + "\n".join(f"• {c}" for c in cambios))

    ahora = dt.datetime.now(dt.timezone.utc)

    if not previas and nuevas:
        resumen = "\n".join(f"• {n}: {d['formularios']} formularios, {d['campos']} campos, "
                            f"{len(d['enlaces_etxebarri'])} enlaces a Etxebarri"
                            for n, d in nuevas.items())
        telegram("✅ Monitor activado. Te avisaré si cambia algo en la promoción de Etxebarri.\n\n"
                 "Estado inicial:\n" + resumen)
        estado["ultimo_latido"] = ahora.isoformat()
    elif bloques:
        titulo = ("🚨🚨 ¡POSIBLE APERTURA DEL FORMULARIO DE ETXEBARRI! Entra ya en la web 🚨🚨"
                  if urgente else "ℹ️ Cambios en la web de Viviendas de Vizcaya (Etxebarri)")
        telegram(titulo + "\n\n" + "\n\n".join(bloques))
        estado["ultimo_latido"] = ahora.isoformat()
    else:
        ultimo = estado.get("ultimo_latido")
        if previas and (not ultimo or ahora - dt.datetime.fromisoformat(ultimo)
                        > dt.timedelta(days=DIAS_ENTRE_LATIDOS)):
            telegram("🟢 Sigo vigilando la promoción de Etxebarri. Sin novedades por ahora.")
            estado["ultimo_latido"] = ahora.isoformat()

    for m in mensajes_fallo:
        telegram(m)

    estado["paginas"] = nuevas
    estado["fallos"] = fallos
    ARCHIVO_ESTADO.write_text(json.dumps(estado, ensure_ascii=False, indent=2, sort_keys=True),
                              encoding="utf-8")


if __name__ == "__main__":
    main()
