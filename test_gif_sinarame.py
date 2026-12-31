from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo
import requests
from PIL import Image
from monitor_acp import SINARAME_CACHE_BASE, HEADERS

RADAR_PRUEBA = "RMA5"
TZ_ART = ZoneInfo("America/Argentina/Buenos_Aires")


def main() -> None:
    ahora_art = datetime.now(TZ_ART).replace(second=0, microsecond=0)
    ahora_art = ahora_art.replace(minute=(ahora_art.minute // 10) * 10)
    print(f"Hora ART de referencia: {ahora_art.isoformat()}")

    cuadros = []
    for paso in range(18):  # Hasta 3 horas hacia atrás en ART
        dt = ahora_art - timedelta(minutes=10 * paso)
        ts = dt.strftime("%Y%m%d%H%M%S")
        url = f"{SINARAME_CACHE_BASE}/{RADAR_PRUEBA}/{ts}.png"
        try:
            r = requests.get(url, headers=HEADERS, timeout=10)
            ct = r.headers.get("content-type", "")
            if paso < 6:
                print(f"  {ts} -> HTTP {r.status_code} | {ct} | {len(r.content)} bytes")
            if r.status_code == 200 and ct.startswith("image"):
                img = Image.open(BytesIO(r.content)).convert("RGBA")
                if img.size[0] > 50 and img.size[1] > 50:
                    cuadros.append((ts, img))
        except requests.RequestException as exc:
            if paso < 6:
                print(f"  {ts} -> ERROR RED: {exc}")
        if len(cuadros) == 6:
            break

    if len(cuadros) >= 2:
        salida_dir = Path("salida_gifs")
        salida_dir.mkdir(exist_ok=True)
        destino = salida_dir / f"test_{RADAR_PRUEBA}_ART.gif"
        cuadros.sort(key=lambda x: x[0])
        imgs = [c[1] for c in cuadros]
        imgs[0].save(destino, save_all=True, append_images=imgs[1:], duration=600, loop=0)
        print(f"GIF OK: {destino} ({cuadros[0][0]} -> {cuadros[-1][0]}, {len(cuadros)} cuadros)")
    else:
        print("Resultado GIF: OMITIDO (sin cuadros suficientes en ART)")


if __name__ == "__main__":
    main()
