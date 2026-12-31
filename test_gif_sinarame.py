from pathlib import Path
from monitor_acp import generar_gif_sinarame

RADAR_PRUEBA = "RMA5"  # Podés cambiarlo a RMA2, RMA10, etc.


def main() -> None:
    salida_dir = Path("salida_gifs")
    salida_dir.mkdir(exist_ok=True)
    destino = salida_dir / f"test_{RADAR_PRUEBA}.gif"

    ok, detalle = generar_gif_sinarame(RADAR_PRUEBA, destino, cantidad_cuadros=6)
    print(f"Radar {RADAR_PRUEBA}: {'OK' if ok else 'OMITIDO'} ({detalle})")
    if ok:
        print(f"Archivo listo: {destino}")


if __name__ == "__main__":
    main()
