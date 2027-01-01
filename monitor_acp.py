import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from PIL import Image
from shapely.geometry import Point, Polygon

# 1. Fuentes de ACP (SMN) y caché de imágenes (SINARAME en hora ART)
FEED_URLS = [
    "https://ssl.smn.gob.ar/feeds/CAP/avisocortoplazo/rss_acpCAP.xml",
    "https://ssl.smn.gob.ar/feeds/avisocorto_GeoRSS.xml",
]
SINARAME_CACHE_BASE = "https://radares.hidricosargentina.gob.ar/cache"
TZ_SINARAME = ZoneInfo("America/Argentina/Buenos_Aires")

# 2. Archivos de entrada, fondos, memoria y salida
AEROPUERTOS_CSV = Path("radares_aeropuerto.csv")
FONDOS_DIR = Path("fondos")
ESTADO_FILE = Path("estado_acp.json")
SALIDA_DIR = Path("salida_gifs")

HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Referer": "https://radares.hidricosargentina.gob.ar/",
}

# Radares no-RMA (INTA) presentes en la planilla: se prueban en /cache/ sin cortar el flujo
RADARES_NO_RMA = {"ANG", "PAR", "PER"}


def cargar_estado() -> dict:
    if not ESTADO_FILE.exists():
        return {}
    try:
        return json.loads(ESTADO_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def guardar_estado(estado: dict) -> None:
    ESTADO_FILE.write_text(
        json.dumps(estado, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def normalizar_radar_sinarame(codigo: str) -> str | None:
    limpio = codigo.strip().upper()
    if not limpio or "NO CUBIERTO" in limpio:
        return None
    if limpio.endswith("_240"):
        limpio = limpio[:-4]
    return limpio


def cargar_aeropuertos(ruta: Path = AEROPUERTOS_CSV) -> list[dict]:
    if not ruta.exists():
        print(f"Aviso: no se encontró {ruta}; no se realizará el cruce geográfico.")
        return []

    df = pd.read_csv(ruta)
    col_codigo = "CÓDIGO" if "CÓDIGO" in df.columns else "CODIGO"
    aeropuertos = []

    for _, fila in df.iterrows():
        try:
            lat = float(fila["LATITUD"])
            lon = float(fila["LONGITUD"])
        except (KeyError, ValueError, TypeError):
            continue

        radares = []
        for cod in str(fila.get(col_codigo, "")).split(","):
            rad = normalizar_radar_sinarame(cod)
            if rad and rad not in radares:
                radares.append(rad)

        aeropuertos.append({
            "oaci": str(fila.get("OACI", "")).strip(),
            "ad": str(fila.get("AD", "")).strip(),
            "lat": lat,
            "lon": lon,
            "radares": radares,
        })

    return aeropuertos


def extraer_poligonos_acp(xml_texto: str) -> list[dict]:
    avisos = []
    try:
        raiz = ET.fromstring(xml_texto)
    except ET.ParseError:
        return avisos

    for idx, item in enumerate(raiz.findall(".//item")):
        titulo = (item.findtext("title") or "").strip()
        enlace = (item.findtext("link") or "").strip()
        acp_id = (item.findtext("guid") or enlace or titulo or f"acp_{idx}").strip()
        contenido = ET.tostring(item, encoding="unicode", method="xml")

        pares = re.findall(r"(-?\d+\.\d+)[,\s]+(-?\d+\.\d+)", contenido)
        vertices = []
        for a, b in pares:
            lat, lon = float(a), float(b)
            if -60 <= lat <= -20 and -76 <= lon <= -52:
                vertices.append((lon, lat))

        if len(vertices) >= 3:
            try:
                poligono = Polygon(vertices)
                if not poligono.is_valid:
                    poligono = poligono.buffer(0)
                if not poligono.is_empty:
                    avisos.append({
                        "id": acp_id,
                        "titulo": titulo,
                        "poligono": poligono,
                    })
            except Exception:
                continue

    return avisos


def componer_con_fondo(radar: str, img_radar: Image.Image) -> Image.Image:
    radar_rgba = img_radar.convert("RGBA")
    fondo_path = FONDOS_DIR / f"{radar}.png"
    if not fondo_path.exists():
        fondo_path = FONDOS_DIR / "default.png"
    if not fondo_path.exists():
        return radar_rgba

    fondo = Image.open(fondo_path).convert("RGBA")
    if fondo.size != radar_rgba.size:
        fondo = fondo.resize(radar_rgba.size, Image.Resampling.BILINEAR)
    return Image.alpha_composite(fondo, radar_rgba)


def generar_gif_sinarame(radar: str, destino: Path, cantidad_cuadros: int = 6) -> tuple[bool, str]:
    ahora_art = datetime.now(TZ_SINARAME).replace(second=0, microsecond=0)
    ahora_art = ahora_art.replace(minute=(ahora_art.minute // 10) * 10)

    cuadros = []
    for paso in range(18):  # Hasta 3 horas hacia atrás en cortes de 10 minutos (ART)
        ts = (ahora_art - timedelta(minutes=10 * paso)).strftime("%Y%m%d%H%M%S")
        url = f"{SINARAME_CACHE_BASE}/{radar}/{ts}.png"
        try:
            resp = requests.get(url, headers=HEADERS, timeout=10)
            if resp.status_code == 200 and resp.headers.get("content-type", "").startswith("image"):
                img_raw = Image.open(BytesIO(resp.content))
                if img_raw.size[0] > 50 and img_raw.size[1] > 50:
                    img = componer_con_fondo(radar, img_raw)
                    cuadros.append((ts, img))
        except requests.RequestException:
            continue

        if len(cuadros) == cantidad_cuadros:
            break

    if len(cuadros) < 2:
        nota = " (radar no-RMA, sin cobertura confirmada en SINARAME)" if radar in RADARES_NO_RMA else ""
        return False, f"sin cuadros suficientes{nota}"

    cuadros.sort(key=lambda x: x[0])
    imagenes = [c[1] for c in cuadros]
    imagenes[0].save(
        destino,
        save_all=True,
        append_images=imagenes[1:],
        duration=600,
        loop=0,
    )
    return True, f"{cuadros[0][0]} ART -> {cuadros[-1][0]} ART ({len(cuadros)} cuadros)"


def enviar_gif_telegram(archivo_gif: Path, caption: str) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("Aviso: faltan TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID; no se envía a Telegram.")
        return False

    url = f"https://api.telegram.org/bot{token}/sendAnimation"
    try:
        with archivo_gif.open("rb") as f:
            resp = requests.post(
                url,
                data={"chat_id": chat_id, "caption": caption[:1024]},
                files={"animation": f},
                timeout=30,
            )
        if resp.status_code == 200:
            print(f" - Telegram OK: {archivo_gif.name}")
            return True
        print(f" - Error Telegram ({resp.status_code}): {resp.text}")
        return False
    except requests.RequestException as exc:
        print(f" - Error de red enviando a Telegram: {exc}")
        return False


def main() -> None:
    SALIDA_DIR.mkdir(exist_ok=True)
    corrida_utc = datetime.now(timezone.utc).strftime("%Y%m%d_%H%MZ")

    # Modo de prueba manual para verificar GIF + Telegram sin depender de ACP activos
    if os.getenv("FORCE_TEST", "").strip().lower() == "true":
        radar_prueba = os.getenv("TEST_RADAR", "RMA2").strip().upper()
        archivo_gif = SALIDA_DIR / f"TEST_{radar_prueba}_{corrida_utc}.gif"
        ok, detalle = generar_gif_sinarame(radar_prueba, archivo_gif)
        print(f"[TEST] {radar_prueba}: {'OK' if ok else 'OMITIDO'} ({detalle})")
        if ok:
            caption = f"PRUEBA SINARAME\nRadar: {radar_prueba}\n{detalle}"
            enviar_gif_telegram(archivo_gif, caption)
        return

    aeropuertos = cargar_aeropuertos()
    estado = cargar_estado()

    avisos = []
    for url in FEED_URLS:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=15)
            if resp.status_code == 200:
                avisos.extend(extraer_poligonos_acp(resp.text))
        except requests.RequestException as exc:
            print(f"Error leyendo feed ACP {url}: {exc}")

    print(f"Avisos ACP con polígono: {len(avisos)}")

    resumen_corrida = []

    for aviso in avisos:
        acp_id = aviso["id"]
        if acp_id in estado:
            continue

        afectados = [
            ad for ad in aeropuertos
            if aviso["poligono"].covers(Point(ad["lon"], ad["lat"]))
        ]
        if not afectados:
            continue

        radares_objetivo = []
        for ad in afectados:
            for rad in ad["radares"]:
                if rad not in radares_objetivo:
                    radares_objetivo.append(rad)

        ads_texto = ", ".join(f"{a['oaci']} ({a['ad']})" for a in afectados)
        print(f"[ACP] {aviso['titulo'] or acp_id} | Aeropuertos: {ads_texto}")

        gifs_creados = []
        for rad in radares_objetivo:
            archivo_gif = SALIDA_DIR / f"{rad}_{corrida_utc}.gif"
            ok, detalle = generar_gif_sinarame(rad, archivo_gif)
            print(f" - {rad}: {'OK' if ok else 'OMITIDO'} ({detalle})")
            if ok:
                caption = (
                    f"ACP: {aviso['titulo'] or acp_id}\n"
                    f"Aeropuertos: {ads_texto}\n"
                    f"Radar: {rad}\n"
                    f"{detalle}"
                )
                enviado = enviar_gif_telegram(archivo_gif, caption)
                gifs_creados.append({
                    "radar": rad,
                    "archivo": str(archivo_gif),
                    "rango_art": detalle,
                    "telegram_enviado": enviado,
                })

        estado[acp_id] = {
            "detectado_utc": datetime.now(timezone.utc).isoformat(),
            "aeropuertos": [a["oaci"] for a in afectados],
            "radares": radares_objetivo,
            "gifs": gifs_creados,
        }
        resumen_corrida.append({
            "acp_id": acp_id,
            "titulo": aviso["titulo"],
            "aeropuertos": ads_texto,
            "gifs": gifs_creados,
        })

    guardar_estado(estado)
    (SALIDA_DIR / "ultimo_resumen.json").write_text(
        json.dumps(resumen_corrida, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()

