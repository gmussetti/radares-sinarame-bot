import csv
import math
from io import BytesIO
from pathlib import Path

import pandas as pd
import requests
from PIL import Image, ImageDraw, ImageFont

FONDOS_DIR = Path("fondos")
AEROPUERTOS_CSV = Path("radares_aeropuerto.csv")
RADARES_SMN_CSV = Path("radares_smn.csv")

# Bases sin etiquetas sin marca de agua (evita CartoDB nolabels y capabaseargenmap con toponimia)
TILE_SOURCES_SIN_ETIQUETAS = [
    (
        "esri_gray_base",
        "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}",
    ),
    (
        "esri_ocean_base",
        "https://server.arcgisonline.com/ArcGIS/rest/services/Ocean/World_Ocean_Base/MapServer/tile/{z}/{y}/{x}",
    ),
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "image/png,image/*,*/*;q=0.8",
}

RADIO_KM = 240.0
ZOOM = 7
TAMANO_SALIDA = (800, 800)
FACTOR_BORDE_EXTERIOR = 0.99
TAMANO_FUENTE_OACI = 18


def latlon_a_web_mercator(lat: float, lon: float) -> tuple[float, float]:
    r = 6378137.0
    x = math.radians(lon) * r
    y = math.log(math.tan(math.pi / 4.0 + math.radians(lat) / 2.0)) * r
    return x, y


def distancia_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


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


def cargar_fuente(tamano: int = 18) -> ImageFont.ImageFont:
    for ruta in (
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        if Path(ruta).exists():
            try:
                return ImageFont.truetype(ruta, tamano)
            except OSError:
                continue
    return ImageFont.load_default()


def cargar_radares_smn(ruta: Path) -> list[dict]:
    radares = []
    vistos: set[str] = set()
    with ruta.open("r", encoding="utf-8-sig") as f:
        for fila in csv.DictReader(f):
            codigo = (
                fila.get("Código") or fila.get("codigo") or fila.get("radar") or ""
            ).strip().upper()
            if codigo.endswith("_240"):
                codigo = codigo[:-4]
            if not codigo or codigo in vistos:
                continue

            coords = (fila.get("Coordenadas") or fila.get("coordenadas") or "").strip()
            if coords:
                partes = [p.strip() for p in coords.split(",")]
                if len(partes) != 2:
                    continue
                lat, lon = float(partes[0]), float(partes[1])
            else:
                lat, lon = float(fila["lat"]), float(fila["lon"])

            vistos.add(codigo)
            radares.append({"codigo": codigo, "lat": lat, "lon": lon})
    return radares


def cargar_aeropuertos() -> list[dict]:
    if not AEROPUERTOS_CSV.exists():
        return []
    df = pd.read_csv(AEROPUERTOS_CSV)
    out = []
    for _, r in df.iterrows():
        coords = parsear_lat_lon(r)
        if coords is None:
            continue
        lat, lon = coords
        oaci = str(r.get("OACI", "")).strip()
        if oaci:
            out.append({"oaci": oaci, "lat": lat, "lon": lon})
    return out


def fetch_png(session: requests.Session, url: str, log_err: list[str]) -> Image.Image | None:
    try:
        resp = session.get(url, headers=HEADERS, timeout=15)
        ct = resp.headers.get("content-type", "").lower()
        if resp.status_code != 200 or "image" not in ct or len(resp.content) < 512:
            if len(log_err) < 3:
                log_err.append(f"HTTP {resp.status_code} ({ct}, {len(resp.content)}B) -> {url[:90]}")
            return None

        if "apikey" in resp.url.lower() or "error" in resp.url.lower():
            if len(log_err) < 3:
                log_err.append(f"Redirect sospechoso -> {resp.url[:90]}")
            return None

        img = Image.open(BytesIO(resp.content)).convert("RGBA")
        extrema = img.getextrema()
        if len(extrema) >= 4 and extrema[3][1] > 0:
            return img

        if len(log_err) < 3:
            log_err.append(f"Tile transparente -> {url[:90]}")
    except requests.RequestException as exc:
        if len(log_err) < 3:
            log_err.append(f"{type(exc).__name__}: {exc}")
    return None


def cajas_colisionan(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    pad: float = 3.5,
) -> bool:
    return not (
        a[2] + pad < b[0]
        or a[0] - pad > b[2]
        or a[3] + pad < b[1]
        or a[1] - pad > b[3]
    )


def dibujar_texto_con_halo(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    texto: str,
    fuente: ImageFont.ImageFont,
    fill: tuple[int, int, int],
    halo: tuple[int, int, int] = (255, 255, 255),
) -> None:
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (1, -1), (-1, 1)):
        draw.text((x + dx, y + dy), texto, fill=halo, font=fuente)
    draw.text((x, y), texto, fill=fill, font=fuente)


def construir_mapa_radar(
    session: requests.Session,
    lat_c: float,
    lon_c: float,
    aeropuertos: list[dict],
    codigo: str,
) -> Image.Image:
    cx, cy = latlon_a_web_mercator(lat_c, lon_c)
    semilado_m = RADIO_KM * 1000.0 * 1.08
    min_x, max_x = cx - semilado_m, cx + semilado_m
    min_y, max_y = cy - semilado_m, cy + semilado_m

    origen = 20037508.342789244
    tam_tile = (2 * origen) / (2**ZOOM)
    x_min = math.floor((min_x + origen) / tam_tile)
    x_max = math.floor((max_x + origen) / tam_tile)
    y_min = math.floor((origen - max_y) / tam_tile)
    y_max = math.floor((origen - min_y) / tam_tile)

    lienzo_w = (x_max - x_min + 1) * 256
    lienzo_h = (y_max - y_min + 1) * 256
    lienzo = Image.new("RGBA", (lienzo_w, lienzo_h), (235, 240, 245, 255))

    stats: dict[str, int] = {}
    errores: list[str] = []

    for ty in range(y_min, y_max + 1):
        for tx in range(x_min, x_max + 1):
            px = (tx - x_min) * 256
            py = (ty - y_min) * 256
            for nombre_fuente, plantilla in TILE_SOURCES_SIN_ETIQUETAS:
                tile = fetch_png(session, plantilla.format(z=ZOOM, x=tx, y=ty), errores)
                if tile is not None:
                    lienzo.alpha_composite(tile, (px, py))
                    stats[nombre_fuente] = stats.get(nombre_fuente, 0) + 1
                    break

    def wm_a_lienzo(x: float, y: float) -> tuple[float, float]:
        px = ((x + origen) / tam_tile - x_min) * 256.0
        py = ((origen - y) / tam_tile - y_min) * 256.0
        return px, py

    p0_x, p0_y = wm_a_lienzo(min_x, max_y)
    p1_x, p1_y = wm_a_lienzo(max_x, min_y)
    left = max(0, min(lienzo_w - 1, round(p0_x)))
    top = max(0, min(lienzo_h - 1, round(p0_y)))
    right = max(left + 1, min(lienzo_w, round(p1_x)))
    bottom = max(top + 1, min(lienzo_h, round(p1_y)))

    recorte = (
        lienzo.crop((left, top, right, bottom))
        .resize(TAMANO_SALIDA, Image.Resampling.LANCZOS)
        .convert("RGB")
    )

    draw = ImageDraw.Draw(recorte)
    fuente = cargar_fuente(TAMANO_FUENTE_OACI)

    # Solo anillo exterior ajustado al borde de cobertura del radar
    centro_px = TAMANO_SALIDA[0] / 2.0
    radio_exterior_px = centro_px * FACTOR_BORDE_EXTERIOR
    draw.ellipse(
        [
            centro_px - radio_exterior_px,
            centro_px - radio_exterior_px,
            centro_px + radio_exterior_px,
            centro_px + radio_exterior_px,
        ],
        outline=(30, 41, 59),
        width=2,
    )

    # Proyectar aeropuertos cercanos
    puntos = []
    for ad in aeropuertos:
        if distancia_km(lat_c, lon_c, ad["lat"], ad["lon"]) <= RADIO_KM * 1.05:
            ax, ay = latlon_a_web_mercator(ad["lat"], ad["lon"])
            px = ((ax - min_x) / (max_x - min_x)) * TAMANO_SALIDA[0]
            py = ((max_y - ay) / (max_y - min_y)) * TAMANO_SALIDA[1]
            puntos.append({"oaci": ad["oaci"], "px": px, "py": py})

    puntos.sort(key=lambda p: (p["py"], p["px"]))

    ocupadas: list[tuple[float, float, float, float]] = []
    r = 5
    for p in puntos:
        px, py = p["px"], p["py"]
        ocupadas.append((px - r - 3, py - r - 3, px + r + 3, py + r + 3))

    candidatos_offset = [
        (10, -18),
        (10, 6),
        (-72, -18),
        (-72, 6),
        (20, -36),
        (20, 24),
        (-86, -36),
        (-86, 24),
        (-16, -34),
        (-16, 22),
    ]

    for p in puntos:
        px, py = p["px"], p["py"]
        texto = p["oaci"]
        bbox_txt = draw.textbbox((0, 0), texto, font=fuente)
        tw = bbox_txt[2] - bbox_txt[0]
        th = bbox_txt[3] - bbox_txt[1]

        elegido = None
        for ox, oy in candidatos_offset:
            tx_pos = max(4.0, min(TAMANO_SALIDA[0] - tw - 4.0, px + ox))
            ty_pos = max(4.0, min(TAMANO_SALIDA[1] - th - 4.0, py + oy))
            caja = (tx_pos, ty_pos, tx_pos + tw, ty_pos + th)
            if not any(cajas_colisionan(caja, c, pad=3.5) for c in ocupadas):
                elegido = (tx_pos, ty_pos, caja)
                break

        if elegido is None:
            tx_pos = max(4.0, min(TAMANO_SALIDA[0] - tw - 4.0, px + 10))
            ty_pos = max(4.0, min(TAMANO_SALIDA[1] - th - 4.0, py - 18))
            elegido = (tx_pos, ty_pos, (tx_pos, ty_pos, tx_pos + tw, ty_pos + th))

        tx_pos, ty_pos, caja = elegido
        ocupadas.append(caja)

        centro_etiqueta_x = tx_pos + tw / 2.0
        centro_etiqueta_y = ty_pos + th / 2.0
        if math.hypot(centro_etiqueta_x - px, centro_etiqueta_y - py) > 22:
            draw.line([(px, py), (tx_pos + 2, ty_pos + th / 2.0)], fill=(71, 85, 105), width=1)

        draw.ellipse(
            [px - r, py - r, px + r, py + r],
            fill=(15, 23, 42),
            outline=(255, 255, 255),
            width=1,
        )
        dibujar_texto_con_halo(draw, tx_pos, ty_pos, texto, fuente, (15, 23, 42))

    print(f"  {codigo}: base={stats} | err={errores[:1]}")
    return recorte


def main() -> None:
    FONDOS_DIR.mkdir(exist_ok=True)
    if not RADARES_SMN_CSV.exists():
        print(f"Falta {RADARES_SMN_CSV}")
        return

    radares = cargar_radares_smn(RADARES_SMN_CSV)
    aeropuertos = cargar_aeropuertos()
    with requests.Session() as session:
        for r in radares:
            img = construir_mapa_radar(session, r["lat"], r["lon"], aeropuertos, r["codigo"])
            destino = FONDOS_DIR / f"{r['codigo']}.png"
            img.save(destino)
            print(f"Generado {destino}")


if __name__ == "__main__":
    main()