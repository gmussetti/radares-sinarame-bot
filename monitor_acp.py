import html
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import requests

APP_URL = "https://gmussetti.github.io/radares-sinarame-bot/"
TZ_UTC = ZoneInfo("UTC")
TZ_ART = ZoneInfo("America/Argentina/Buenos_Aires")

MESES_ES = [
    "", "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"
]

BASE_DIR = Path(__file__).resolve().parent
DOCS_DIR = BASE_DIR / "docs"
STATE_FILE = BASE_DIR / "estado_acp.json"
INDEX_JSON = DOCS_DIR / "index.json"

RETENCION_HORAS = 24
MAX_ITEMS_DOCS = 12

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
FORCE_TEST = os.environ.get("FORCE_TEST", "false").strip().lower() == "true"
TEST_RADAR = os.environ.get("TEST_RADAR", "RMA2").strip().upper()


def parsear_utc(valor) -> datetime:
    if isinstance(valor, datetime):
        dt = valor
    else:
        texto = str(valor).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(texto)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ_UTC)
    return dt.astimezone(TZ_UTC)


def formatear_emision_art(emision_utc) -> str:
    dt_art = parsear_utc(emision_utc).astimezone(TZ_ART)
    return f"{dt_art.day} de {MESES_ES[dt_art.month]} {dt_art:%H:%M} ART"


def construir_textos_alerta(descripcion: str, validez: str, emision_utc) -> tuple[str, str]:
    desc = str(descripcion or "").strip()
    val = str(validez or "").strip()
    emision_art = formatear_emision_art(emision_utc)

    caption_compartir = (
        "🚨 Aviso a muy corto plazo\n"
        f"⚠️ {desc}\n"
        f"🕒 Valido por: {val}\n"
        f"📅 Fecha de emisión: {emision_art}"
    )

    caption_telegram = (
        "<b>[Nueva visualización disponible]</b>\n"
        "🚨 Aviso a muy corto plazo\n"
        f"⚠️ {html.escape(desc)}\n"
        f"🕒 Valido por: {html.escape(val)}\n"
        f"📅 Fecha de emisión: {html.escape(emision_art)}\n"
        f'👉 Ver más: <a href="{html.escape(APP_URL, quote=True)}">Abrir app</a>'
    )

    return caption_telegram, caption_compartir


def enviar_gif_telegram(gif_path: Path, caption_telegram: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise RuntimeError("Faltan TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID en el entorno.")

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendAnimation"
    with open(gif_path, "rb") as f:
        resp = requests.post(
            url,
            data={
                "chat_id": TELEGRAM_CHAT_ID,
                "caption": caption_telegram,
                "parse_mode": "HTML",
            },
            files={"animation": (gif_path.name, f, "image/gif")},
            timeout=60,
        )
    resp.raise_for_status()


def cargar_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def guardar_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def publicar_en_docs(nuevo_item: dict | None = None) -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    ahora_utc = datetime.now(timezone.utc)
    limite_utc = ahora_utc - timedelta(hours=RETENCION_HORAS)

    data = cargar_json(INDEX_JSON, {"actualizado_art": "", "items": []})
    items = data.get("items", []) if isinstance(data, dict) else []

    if nuevo_item:
        items = [x for x in items if x.get("id") != nuevo_item.get("id")]
        items.insert(0, nuevo_item)

    vigentes = []
    vencidos = []
    for item in items:
        try:
            pub = parsear_utc(item.get("publicado_utc", ""))
        except Exception:
            vencidos.append(item)
            continue
        if pub >= limite_utc:
            vigentes.append(item)
        else:
            vencidos.append(item)

    vigentes.sort(key=lambda x: parsear_utc(x.get("publicado_utc", "1970-01-01T00:00:00+00:00")), reverse=True)

    excedentes = vigentes[MAX_ITEMS_DOCS:]
    vigentes = vigentes[:MAX_ITEMS_DOCS]

    for item in vencidos + excedentes:
        nombre = item.get("archivo")
        if nombre:
            ruta = DOCS_DIR / nombre
            if ruta.exists() and ruta.is_file():
                ruta.unlink()

    # Limpieza de GIFs huérfanos en docs/ que ya no están en vigentes
    archivos_validos = {x.get("archivo") for x in vigentes if x.get("archivo")}
    for gif in DOCS_DIR.glob("*.gif"):
        if gif.name not in archivos_validos:
            gif.unlink()

    payload = {
        "actualizado_utc": ahora_utc.isoformat(),
        "actualizado_art": datetime.now(TZ_ART).strftime("%d/%m/%Y %H:%M ART"),
        "items": vigentes,
    }
    guardar_json(INDEX_JSON, payload)


def obtener_alertas_acp() -> list[dict]:
    """
    Reemplazá este stub por tu consulta real a SMN CAP/GeoRSS y generación de GIFs.
    Debe devolver una lista de dicts con:
      - id, radar, aeropuerto, archivo (nombre del .gif en docs/),
        descripcion, validez, emision_utc, publicado_utc
    """
    if FORCE_TEST:
        ahora = datetime.now(timezone.utc)
        return [{
            "id": f"TEST-{TEST_RADAR}-{ahora:%Y%m%d%H%M}",
            "radar": TEST_RADAR,
            "aeropuerto": "SAAV",
            "archivo": f"test_{TEST_RADAR.lower()}.gif",
            "descripcion": "TORMENTAS FUERTES CON LLUVIAS INTENSAS Y OCASIONAL CAIDA DE GRANIZO",
            "validez": "2 horas",
            "emision_utc": ahora.isoformat(),
            "publicado_utc": ahora.isoformat(),
        }]
    return []


def main() -> None:
    estado = cargar_json(STATE_FILE, {"enviados": []})
    enviados = set(estado.get("enviados", []))

    alertas = obtener_alertas_acp()
    hubo_cambios = False

    for alerta in alertas:
        alerta_id = alerta["id"]
        if alerta_id in enviados and not FORCE_TEST:
            continue

        gif_path = DOCS_DIR / alerta["archivo"]
        if not gif_path.exists():
            continue

        caption_telegram, caption_compartir = construir_textos_alerta(
            descripcion=alerta["descripcion"],
            validez=alerta["validez"],
            emision_utc=alerta["emision_utc"],
        )

        enviar_gif_telegram(gif_path, caption_telegram)

        item_doc = {
            "id": alerta_id,
            "radar": alerta.get("radar", ""),
            "aeropuerto": alerta.get("aeropuerto", ""),
            "archivo": alerta["archivo"],
            "publicado_utc": parsear_utc(alerta["publicado_utc"]).isoformat(),
            "caption": caption_compartir,
            "caption_compartir": caption_compartir,
            "caption_telegram": caption_telegram,
        }
        publicar_en_docs(item_doc)

        enviados.add(alerta_id)
        hubo_cambios = True

    if not hubo_cambios:
        publicar_en_docs(None)

    estado["enviados"] = sorted(enviados)[-500:]
    guardar_json(STATE_FILE, estado)


if __name__ == "__main__":
    main()
