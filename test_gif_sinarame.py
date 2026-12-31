from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests
from monitor_acp import SINARAME_CACHE_BASE, HEADERS, generar_gif_sinarame

RADAR_PRUEBA = "RMA5"


def main() -> None:
    ahora = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    ahora = ahora.replace(minute=(ahora.minute // 10) * 10)
    print(f"Hora UTC de referencia: {ahora.isoformat()}")

    # Diagnóstico rápido de los últimos 6 slots
    for paso in range(6):
        ts = (ahora - timedelta(minutes=10 * paso)).strftime("%Y%m%d%H%M%S")
        url = f"{SINARAME_CACHE_BASE}/{RADAR_PRUEBA}/{ts}.png"
        try:
            r = requests.get(url, headers=HEADERS, timeout=10)
            ct = r.headers.get("content-type", "")
            print(f"  {ts} -> HTTP {r.status_code} | {ct} | {len(r.content)} bytes")
        except requests.RequestException as exc:
            print(f"  {ts} -> ERROR RED: {exc}")

    salida_dir = Path("salida_gifs")
    salida_dir.mkdir(exist_ok=True)
    destino = salida_dir / f"test_{RADAR_PRUEBA}.gif"
    ok, detalle = generar_gif_sinarame(RADAR_PRUEBA, destino, cantidad_cuadros=6)
    print(f"Resultado GIF: {'OK' if ok else 'OMITIDO'} ({detalle})")


if __name__ == "__main__":
    main()
