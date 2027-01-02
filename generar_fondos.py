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

ARGENMAP_URL = (
    "https://wms.ign.gob.ar/geoserver/gwc/service/wmts?"
    "REQUEST=GetTile&SERVICE=WMTS&VERSION=1.0.0&LAYER=capabaseargenmap"
    "&STYLE=default&TILEMATRIXSET=EPSG:3857&TILEMATRIX=EPSG:3857:{z}"
    "&TILEROW={y}&TILECOL={x}&FORMAT=image/png"
)
CARTO_URL = "https://a.basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "image/png,image/*,*/*;q=0.8",
}

RADIO_KM = 240.0
ZOOM = 7
TAMANO_SALIDA = (800, 800)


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


def cargar_fuente(tamano: int = 13) -> ImageFont.ImageFont:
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
        try:
            out.append({
                "oaci": str(r["OACI"]).strip(),
                "lat": float(r["LATITUD"]),
                "lon": float(r["LONGITUD"]),
            })
        except (KeyError, ValueError, TypeError):
            continue
    return out


def fetch_png(session: requests.Session, url: str, log_err: list[str]) -> Image.Image | None:
    try:
        resp = session.get(url, headers=HEADERS, timeout=15)
        ct = resp.headers.get("content-type", "").lower()
        if resp.status_code == 200 and "image" in ct:
            img = Image.open(BytesIO(resp.content)).convert("RGBA")
            extrema = img.getextrema()
            if len(extrema) >= 4 and extrema[3][1] > 0:
                return img
        if len(log_err) < 3:
            log_err.append(f"HTTP {resp.status_code} ({ct}) -> {url[:90]}")
    except requests.RequestException as exc:
        if len(log_err) < 3:
            log_err.append(f"{type(exc).__name__}: {exc}")
    return None


def dibujar_texto_con_halo(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    texto: str,
    fuente: ImageFont.ImageFont,
    fill: tuple[int, int, int],
    halo: tuple[int, int, int] = (255, 255, 255),
) -> None:
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1)):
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

    ok_ign = ok_carto = 0
    errores: list[str] = []

    for ty in range(y_min, y_max + 1):
        for tx in range(x_min, x_max + 1):
            px = (tx - x_min) * 256
            py = (ty - y_min) * 256
            tile = fetch_png(session, ARGENMAP_URL.format(z=ZOOM, x=tx, y=ty), errores)
            if tile is not None:
                lienzo.alpha_composite(tile, (px, py))
                ok_ign += 1
                continue

            tile = fetch_png(session, CARTO_URL.format(z=ZOOM, x=tx, y=ty), errores)
            if tile is not None:
                lienzo.alpha_composite(tile, (px, py))
                ok_carto += 1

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
    fuente = cargar_fuente(13)

    centro_px = TAMANO_SALIDA[0] / 2.0
    for km in (50, 100, 240):
        radio_px = (km / (RADIO_KM * 1.08)) * (TAMANO_SALIDA[0] / 2.0)
        draw.ellipse(
            [centro_px - radio_px, centro_px - radio_px, centro_px + radio_px, centro_px + radio_px],
            outline=(30, 41, 59),
            width=1,
        )

    for ad in aeropuertos:
        if distancia_km(lat_c, lon_c, ad["lat"], ad["lon"]) <= RADIO_KM * 1.05:
            ax, ay = latlon_a_web_mercator(ad["lat"], ad["lon"])
            px = ((ax - min_x) / (max_x - min_x)) * TAMANO_SALIDA[0]
            py = ((max_y - ay) / (max_y - min_y)) * TAMANO_SALIDA[1]
            r = 4
            draw.ellipse(
                [px - r, py - r, px + r, py + r],
                fill=(15, 23, 42),
                outline=(255, 255, 255),
                width=1,
            )
            dibujar_texto_con_halo(draw, px + 7, py - 7, ad["oaci"], fuente, (15, 23, 42))

    draw.regular_polygon(
        (centro_px, centro_px, 6),
        n_sides=3,
        fill=(185, 28, 28),
        outline=(255, 255, 255),
    )
    dibujar_texto_con_halo(draw, centro_px + 9, centro_px - 9, codigo, fuente, (185, 28, 28))

    print(f"  {codigo}: IGN={ok_ign}, CARTO={ok_carto} | err={errores[:1]}")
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
