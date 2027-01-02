import html
import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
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

# 2. Archivos de entrada, fondos, memoria, salida y GitHub Pages
AEROPUERTOS_CSV = Path("radares_aeropuerto.csv")
RADARES_SMN_CSV = Path("radares_smn.csv")
FONDOS_DIR = Path("fondos")
ESTADO_FILE = Path("estado_acp.json")
SALIDA_DIR = Path("salida_gifs")
DOCS_DIR = Path("docs")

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

# Filtro de ruido y retención (ajustables por entorno)
FILTRAR_RUIDO = os.getenv("FILTRAR_RUIDO", "true").strip().lower() == "true"
MORFOLOGIA_RUIDO = os.getenv("MORFOLOGIA_RUIDO", "true").strip().lower() == "true"
RETENCION_ESTADO_HORAS = int(os.getenv("RETENCION_ESTADO_HORAS", "48"))
HORAS_RETENCION_DOCS = int(os.getenv("HORAS_RETENCION_DOCS", "24"))
MAX_ITEMS_DOCS = int(os.getenv("MAX_ITEMS_DOCS", "12"))


def limpiar_texto_acp(texto: str) -> str:
    limpio = html.unescape(texto or "").strip()
    if any(marca in limpio for marca in ("Ã", "Â", "\ufffd")):
        for enc in ("latin-1", "cp1252"):
            try:
                reparado = limpio.encode(enc).decode("utf-8")
                if reparado:
                    limpio = reparado
                    break
            except UnicodeError:
                continue
    return " ".join(limpio.split())


def formatear_hora_art(valor: str | None) -> str | None:
    if not valor:
        return None
    raw = limpiar_texto_acp(valor)
    if not raw:
        return None

    dt = None
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return raw

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(TZ_SINARAME).strftime("%d/%m/%Y %H:%M ART")


def extraer_validez_texto(texto: str) -> str | None:
    if not texto:
        return None
    plano = limpiar_texto_acp(re.sub(r"<[^>]+>", " ", texto))
    patron = re.search(
        r"(?:validez|vigencia|v[aá]lido\s+hasta|expira)[^\n:]*[:\-]?\s*([^\n.;]+)",
        plano,
        flags=re.IGNORECASE,
    )
    if patron:
        return patron.group(1).strip()
    return None


def cargar_estado() -> dict:
    if not ESTADO_FILE.exists():
        return {}
    try:
        data = json.loads(ESTADO_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def depurar_estado(estado: dict, horas_max: int = RETENCION_ESTADO_HORAS) -> dict:
    if horas_max <= 0:
        return estado
    limite = datetime.now(timezone.utc) - timedelta(hours=horas_max)
    filtrado = {}
    for k, v in estado.items():
        if not isinstance(v, dict):
            continue
        iso = v.get("detectado_utc")
        if not iso:
            filtrado[k] = v
            continue
        try:
            dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if dt >= limite:
                filtrado[k] = v
        except ValueError:
            filtrado[k] = v
    return filtrado


def guardar_estado(estado: dict) -> None:
    ESTADO_FILE.write_text(
        json.dumps(estado, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def publicar_en_docs(archivo_gif: Path, item: dict, max_items: int = MAX_ITEMS_DOCS) -> None:
    DOCS_DIR.mkdir(exist_ok=True)
    destino = DOCS_DIR / archivo_gif.name
    if archivo_gif.resolve() != destino.resolve():
        destino.write_bytes(archivo_gif.read_bytes())

    index_path = DOCS_DIR / "index.json"
    data = {"actualizado_art": "", "items": []}
    if index_path.exists():
        try:
            data = json.loads(index_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass

    ahora_utc = datetime.now(timezone.utc)
    limite_utc = ahora_utc - timedelta(hours=HORAS_RETENCION_DOCS)

    item_completo = {
        **item,
        "publicado_utc": ahora_utc.isoformat(),
    }

    items = [x for x in data.get("items", []) if x.get("archivo") != archivo_gif.name]
    items.insert(0, item_completo)

    vigentes = []
    vencidos = []
    for entry in items:
        pub_iso = entry.get("publicado_utc")
        es_vigente = True
        if pub_iso:
            try:
                dt_pub = datetime.fromisoformat(pub_iso.replace("Z", "+00:00"))
                if dt_pub.tzinfo is None:
                    dt_pub = dt_pub.replace(tzinfo=timezone.utc)
                if dt_pub < limite_utc:
                    es_vigente = False
            except ValueError:
                es_vigente = True
        if es_vigente:
            vigentes.append(entry)
        else:
            vencidos.append(entry)

    for extra in vigentes[max_items:]:
        vencidos.append(extra)
    vigentes = vigentes[:max_items]

    archivos_vigentes = {x.get("archivo") for x in vigentes}
    for viejo in vencidos:
        nombre_viejo = viejo.get("archivo", "")
        if nombre_viejo and nombre_viejo not in archivos_vigentes:
            ruta_vieja = DOCS_DIR / nombre_viejo
            if ruta_vieja.exists() and ruta_vieja.suffix.lower() == ".gif":
                ruta_vieja.unlink(missing_ok=True)

    # Borra cualquier .gif huérfano en docs/ con más de 24 h en disco
    for ruta_gif in DOCS_DIR.glob("*.gif"):
        edad = ahora_utc.timestamp() - ruta_gif.stat().st_mtime
        if ruta_gif.name not in archivos_vigentes and edad >= HORAS_RETENCION_DOCS * 3600:
            ruta_gif.unlink(missing_ok=True)

    data["items"] = vigentes
    data["actualizado_art"] = datetime.now(TZ_SINARAME).strftime("%d/%m/%Y %H:%M ART")
    index_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f" - Publicado en docs/: {archivo_gif.name} (vigentes: {len(vigentes)})")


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


def _buscar_texto_tag(item: ET.Element, nombres_locales: tuple[str, ...]) -> str:
    for elem in item.iter():
        tag_local = elem.tag.split("}")[-1].lower()
        if tag_local in nombres_locales and (elem.text or "").strip():
            return (elem.text or "").strip()
    return ""


def extraer_poligonos_acp(xml_texto: str) -> list[dict]:
    avisos = []
    try:
        raiz = ET.fromstring(xml_texto)
    except ET.ParseError:
        return avisos

    for idx, item in enumerate(raiz.findall(".//item")):
        titulo = limpiar_texto_acp(item.findtext("title") or "")
        enlace = (item.findtext("link") or "").strip()
        acp_id = (item.findtext("guid") or enlace or titulo or f"acp_{idx}").strip()
        contenido_xml = ET.tostring(item, encoding="unicode", method="xml")

        pub_raw = item.findtext("pubDate") or _buscar_texto_tag(item, ("sent", "updated", "pubdate"))
        emision = formatear_hora_art(pub_raw)

        exp_raw = _buscar_texto_tag(item, ("expires",))
        validez = formatear_hora_art(exp_raw) if exp_raw else None
        if not validez:
            desc_raw = item.findtext("description") or _buscar_texto_tag(item, ("description", "summary"))
            validez = extraer_validez_texto(desc_raw)

        pares = re.findall(r"(-?\d+\.\d+)[,\s]+(-?\d+\.\d+)", contenido_xml)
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
                        "emision": emision,
                        "validez": validez,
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
    for paso in range(18):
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
                files={"animation": (archivo_gif.name, f, "image/gif")},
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

    # Modo de prueba manual: conserva el formato de mensaje de prueba y publica en docs/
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
            publicar_en_docs(archivo_gif, {
                "archivo": archivo_gif.name,
                "radar_label": etiqueta,
                "tipo": "PRUEBA",
                "titulo": "Prueba manual SINARAME",
                "emision": datetime.now(TZ_SINARAME).strftime("%d/%m/%Y %H:%M ART"),
                "caption": caption,
            })
        return

    aeropuertos = cargar_aeropuertos()
    estado = depurar_estado(cargar_estado())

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

        # Agrupar aeropuertos afectados por radar para generar un solo GIF por radar
        por_radar: dict[str, list[dict]] = {}
        for ad in afectados:
            for rad in ad["radares"]:
                lista_ads = por_radar.setdefault(rad, [])
                if not any(x["oaci"] == ad["oaci"] for x in lista_ads):
                    lista_ads.append(ad)

        ads_global_texto = ", ".join(
            f"{a['oaci']} ({a['ad']})" if a["ad"] else a["oaci"]
            for a in afectados
        )
        titulo_acp = aviso["titulo"] or acp_id
        print(f"[ACP] {titulo_acp} | Aeropuertos: {ads_global_texto}")

        gifs_creados = []
        for rad, ads_rad in por_radar.items():
            archivo_gif = SALIDA_DIR / f"{rad}_{corrida_utc}.gif"
            ok, _detalle = generar_gif_sinarame(rad, archivo_gif)
            print(f" - {rad}: {'OK' if ok else 'OMITIDO'}")
            if ok:
                ads_rad_texto = ", ".join(
                    f"{a['oaci']} ({a['ad']})" if a["ad"] else a["oaci"]
                    for a in ads_rad
                )
                nombre_radar = NOMBRES_RADARES.get(rad, "")
                etiqueta_radar = f"{rad} - {nombre_radar}" if nombre_radar else rad

                lineas = [
                    f"ACP: {titulo_acp}",
                    f"Aeropuertos: {ads_rad_texto}",
                    f"Radar: {etiqueta_radar}",
                ]
                if aviso.get("emision"):
                    lineas.append(f"Emisión: {aviso['emision']}")
                if aviso.get("validez"):
                    lineas.append(f"Validez: {aviso['validez']}")

                caption = "\n".join(lineas)
                enviado = enviar_gif_telegram(archivo_gif, caption)
                publicar_en_docs(archivo_gif, {
                    "archivo": archivo_gif.name,
                    "radar_label": etiqueta_radar,
                    "tipo": "ACP",
                    "titulo": titulo_acp,
                    "aeropuertos": ads_rad_texto,
                    "emision": aviso.get("emision"),
                    "validez": aviso.get("validez"),
                    "caption": caption,
                })
                gifs_creados.append({
                    "radar": rad,
                    "aeropuertos": [a["oaci"] for a in ads_rad],
                    "archivo": str(archivo_gif),
                    "telegram_enviado": enviado,
                })

        estado[acp_id] = {
            "detectado_utc": datetime.now(timezone.utc).isoformat(),
            "aeropuertos": [a["oaci"] for a in afectados],
            "radares": list(por_radar.keys()),
            "gifs": gifs_creados,
        }
        resumen_corrida.append({
            "acp_id": acp_id,
            "titulo": titulo_acp,
            "aeropuertos": ads_global_texto,
            "gifs": gifs_creados,
        })

    guardar_estado(estado)
    (SALIDA_DIR / "ultimo_resumen.json").write_text(
        json.dumps(resumen_corrida, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
