import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont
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
RADARES_SMN_CSV = Path("radares_smn.csv")
FONDOS_DIR = Path("fondos")
ESTADO_FILE = Path("estado_acp.json")
SALIDA_DIR = Path("salida_gifs")

HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Referer": "https://radares.hidricosargentina.gob.ar/",
}

# Radares no-RMA (INTA) presentes en la planilla: se prueban en /cache/ sin cortar el flujo
RADARES_NO_RMA = {"ANG", "PAR", "PER"}

NOMBRES_RADARES_FALLBACK = {
    "RMA1": "Córdoba (Córdoba)",
    "RMA2": "Ezeiza (Buenos Aires)",
    "RMA3": "Las Lomitas (Formosa)",
    "RMA4": "Resistencia (Chaco)",
    "RMA5": "Bernardo de Irigoyen (Misiones)",
    "RMA6": "Mar del Plata (Buenos Aires)",
    "RMA7": "Neuquén (Neuquén)",
    "RMA8": "Mercedes (Corrientes)",
    "RMA9": "Río Grande (Tierra del Fuego)",
    "RMA10": "Bahía Blanca (Buenos Aires)",
    "RMA11": "Termas de Río Hondo (Santiago del Estero)",
    "RMA12": "Las Grutas (Río Negro)",
    "RMA13": "Ituzaingó (Corrientes)",
    "RMA14": "Bolívar (Buenos Aires)",
    "RMA15": "Patquía (La Rioja)",
    "RMA16": "Villa Reynolds (San Luis)",
    "RMA17": "Alejandro Roca (Córdoba)",
    "RMA18": "Santa Isabel (La Pampa)",
    "RMA19": "Santa Rosa (Mendoza)",
    "RMA20": "Las Lajitas (Salta)",
    "RMA21": "Tostado (Santa Fe)",
    "ANG": "Anguil (La Pampa)",
    "PAR": "Paraná (Entre Ríos)",
    "PER": "Pergamino (Buenos Aires)",
}

# Filtro de ruido (ajustable por entorno si necesitás más o menos limpieza)
FILTRAR_RUIDO = os.getenv("FILTRAR_RUIDO", "true").strip().lower() == "true"
MORFOLOGIA_RUIDO = os.getenv("MORFOLOGIA_RUIDO", "true").strip().lower() == "true"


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


def parsear_lat_lon(fila) -> tuple[float, float] | None:
    col_coords = next(
        (c for c in ("Coordenadas", "COORDENADAS", "coordenadas") if c in fila and pd.notna(fila[c])),
        None,
    )
    if col_coords is not None:
        raw = str(fila[col_coords]).strip()
        if raw:
            partes = [p.strip() for p in raw.split(",")]
            if len(partes) == 2:
                try:
                    return float(partes[0]), float(partes[1])
                except ValueError:
                    return None

    # Respaldo por si aún existe alguna columna separada
    if "LATITUD" in fila and "LONGITUD" in fila:
        try:
            return float(fila["LATITUD"]), float(fila["LONGITUD"])
        except (ValueError, TypeError):
            return None
    return None


def cargar_nombres_radares(ruta: Path = RADARES_SMN_CSV) -> dict[str, str]:
    nombres = dict(NOMBRES_RADARES_FALLBACK)
    if not ruta.exists():
        return nombres

    try:
        df = pd.read_csv(ruta)
    except Exception:
        return nombres

    col_radar = next(
        (c for c in ("Radar", "radar", "NOMBRE", "Nombre") if c in df.columns),
        None,
    )
    col_cod = next(
        (c for c in ("Código", "Codigo", "CODIGO", "codigo") if c in df.columns),
        None,
    )
    if not col_radar or not col_cod:
        return nombres

    for _, fila in df.iterrows():
        cod = normalizar_radar_sinarame(str(fila[col_cod] or ""))
        nombre = str(fila[col_radar] or "").strip()
        if cod and nombre:
            nombres[cod] = nombre
    return nombres


NOMBRES_RADARES = cargar_nombres_radares()


def cargar_aeropuertos(ruta: Path = AEROPUERTOS_CSV) -> list[dict]:
    if not ruta.exists():
        print(f"Aviso: no se encontró {ruta}; no se realizará el cruce geográfico.")
        return []

    df = pd.read_csv(ruta)
    col_codigo = "CÓDIGO" if "CÓDIGO" in df.columns else "CODIGO"
    aeropuertos = []

    for _, fila in df.iterrows():
        coords = parsear_lat_lon(fila)
        if coords is None:
            continue
        lat, lon = coords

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


def limpiar_ruido_radar(img_radar: Image.Image) -> Image.Image:
    if not FILTRAR_RUIDO:
        return img_radar.convert("RGBA")

    rgba = img_radar.convert("RGBA")
    arr = np.array(rgba, dtype=np.uint8)
    r = arr[:, :, 0]
    g = arr[:, :, 1]
    b = arr[:, :, 2]
    a = arr[:, :, 3]

    # Oculta ecos débiles / clutter de baja reflectividad (celestes y grises claros)
    es_debil = (a > 0) & (r < 65) & (g < 145) & (b > 115)
    es_gris_suave = (
        (a > 0)
        & (np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b) < 22)
        & (r > 130)
    )
    a = np.where(es_debil | es_gris_suave, 0, a)

    if MORFOLOGIA_RUIDO:
        mask = Image.fromarray(a, mode="L")
        mask_limpia = mask.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))
        a = np.array(mask_limpia, dtype=np.uint8)

    arr[:, :, 3] = a
    return Image.fromarray(arr, mode="RGBA")


def cargar_fuente(tamano: int = 15) -> ImageFont.ImageFont:
    candidatos = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ]
    for ruta in candidatos:
        if Path(ruta).exists():
            try:
                return ImageFont.truetype(ruta, tamano)
            except OSError:
                continue
    return ImageFont.load_default()


def agregar_encabezado(img: Image.Image, texto: str) -> Image.Image:
    base = img.convert("RGBA")
    ancho, alto = base.size
    alto_barra = 36

    # Se expande el lienzo hacia arriba para que la barra NO tape el radar
    lienzo = Image.new("RGBA", (ancho, alto + alto_barra), (15, 23, 42, 255))
    lienzo.paste(base, (0, alto_barra))

    draw = ImageDraw.Draw(lienzo)
    font = cargar_fuente(15)
    draw.text((10, 9), texto, fill=(255, 255, 255, 255), font=font)
    return lienzo


def componer_con_fondo(radar: str, img_radar: Image.Image, etiqueta_art: str) -> Image.Image:
    radar_limpio = limpiar_ruido_radar(img_radar)
    fondo_path = FONDOS_DIR / f"{radar}.png"
    if not fondo_path.exists():
        fondo_path = FONDOS_DIR / "default.png"

    if fondo_path.exists():
        fondo = Image.open(fondo_path).convert("RGBA")
        if fondo.size != radar_limpio.size:
            fondo = fondo.resize(radar_limpio.size, Image.Resampling.LANCZOS)
        compuesta = Image.alpha_composite(fondo, radar_limpio)
    else:
        compuesta = radar_limpio

    nombre_radar = NOMBRES_RADARES.get(radar, "")
    titulo_radar = f"{radar} - {nombre_radar}" if nombre_radar else radar
    return agregar_encabezado(compuesta, f"{titulo_radar} | {etiqueta_art} ART")


def formatear_ts_art(ts: str) -> str:
    try:
        dt = datetime.strptime(ts, "%Y%m%d%H%M%S")
        return dt.strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return ts


def generar_gif_sinarame(radar: str, destino: Path, cantidad_cuadros: int = 6) -> tuple[bool, str]:
    ahora_art = datetime.now(TZ_SINARAME).replace(second=0, microsecond=0)
    ahora_art = ahora_art.replace(minute=(ahora_art.minute // 10) * 10)

    cuadros = []
    for paso in range(18):  # Hasta 3 horas hacia atrás en cortes de 10 minutos (ART)
        dt_cuadro = ahora_art - timedelta(minutes=10 * paso)
        ts = dt_cuadro.strftime("%Y%m%d%H%M%S")
        url = f"{SINARAME_CACHE_BASE}/{radar}/{ts}.png"
        try:
            resp = requests.get(url, headers=HEADERS, timeout=10)
            if resp.status_code == 200 and resp.headers.get("content-type", "").startswith("image"):
                img_raw = Image.open(BytesIO(resp.content))
                if img_raw.size[0] > 50 and img_raw.size[1] > 50:
                    img = componer_con_fondo(radar, img_raw, formatear_ts_art(ts))
                    cuadros.append((ts, img))
        except requests.RequestException:
            continue

        if len(cuadros) == cantidad_cuadros:
            break

    if len(cuadros) < 2:
        nota = " (radar no-RMA, sin cobertura confirmada en SINARAME)" if radar in RADARES_NO_RMA else ""
        return False, f"sin cuadros suficientes{nota}"

    cuadros.sort(key=lambda x: x[0])
    imagenes = [c[1].convert("P", palette=Image.Palette.ADAPTIVE, colors=256) for c in cuadros]
    imagenes[0].save(
        destino,
        save_all=True,
        append_images=imagenes[1:],
        duration=600,
        loop=0,
        disposal=2,
    )
    return True, f"{formatear_ts_art(cuadros[0][0])} ART -> {formatear_ts_art(cuadros[-1][0])} ART ({len(cuadros)} cuadros)"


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
        radar_prueba = os.getenv("TEST_RADAR", "RMA7").strip().upper()
        archivo_gif = SALIDA_DIR / f"TEST_{radar_prueba}_{corrida_utc}.gif"
        ok, detalle = generar_gif_sinarame(radar_prueba, archivo_gif)
        print(f"[TEST] {radar_prueba}: {'OK' if ok else 'OMITIDO'} ({detalle})")
        if ok:
            nombre = NOMBRES_RADARES.get(radar_prueba, "")
            etiqueta = f"{radar_prueba} - {nombre}" if nombre else radar_prueba
            caption = f"PRUEBA SINARAME\nRadar: {etiqueta}\n{detalle}"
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
                nombre = NOMBRES_RADARES.get(rad, "")
                etiqueta = f"{rad} - {nombre}" if nombre else rad
                caption = (
                    f"ACP: {aviso['titulo'] or acp_id}\n"
                    f"Aeropuertos: {ads_texto}\n"
                    f"Radar: {etiqueta}\n"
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
