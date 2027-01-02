# radares-sinarame-bot

# ⛈️ Radares SINARAME Bot

Sistema automatizado que monitorea Avisos a Muy Corto Plazo (ACP) del SMN, verifica la cobertura sobre aeropuertos de interés, genera animaciones GIF de los radares SINARAME, envía las alertas por **Telegram** y publica una **PWA móvil** en GitHub Pages.

🔗 **App Web (PWA):** <https://gmussetti.github.io/radares-sinarame-bot/>

---

## 📂 Estructura del repositorio

| Archivo | Descripción |
| :--- | :--- |
| `monitor_acp.py` | Script principal. Consulta los ACP, evalúa cobertura sobre aeropuertos, arma los GIFs, envía la alerta por Telegram (`sendAnimation`), actualiza `estado_acp.json` y ejecuta `publicar_en_docs()` para gestionar la PWA. |
| `estado_acp.json` | Registro persistente de ACPs ya procesados para evitar alertas duplicadas. |
| `.github/workflows/acp_bot.yml` | Workflow de GitHub Actions (`Monitor SINARAME`). Se dispara únicamente mediante `workflow_dispatch`, instala dependencias, corre `monitor_acp.py` y hace `git commit` / `git push` seguro solo si hay cambios reales. |
| `docs/index.html` | Interfaz web móvil (PWA) servida por GitHub Pages. Ordena los GIFs del más nuevo al más viejo, filtra vencidos (>24 h), adapta el margen superior para el notch/Dynamic Island en iOS y permite compartir archivo + texto o copiar el mensaje. |
| `docs/index.json` | Índice generado automáticamente que consume la PWA con los metadatos, fechas y el `caption` idéntico al de Telegram. |
| `docs/*.gif` | Animaciones vigentes publicadas para la web. |
| `docs/logo.png` | Logo del proyecto utilizado en el encabezado, favicon y `apple-touch-icon` para iPhone. |

---

## 🔄 Retención y límites de la PWA

El control de espacio y vigencia en `docs/` se rige por dos parámetros:

* **Tope por cantidad (`MAX_ITEMS_DOCS = 12`):** Mantiene hasta 12 tarjetas simultáneas. Si ingresan más, se desplazan y eliminan los archivos `.gif` más antiguos.
* **Tope por tiempo (`HORAS_RETENCION_DOCS = 24`):** Los GIFs con más de 24 horas se ocultan en la interfaz y se borran físicamente de `docs/` en la siguiente publicación.

---

## ⚙️ Automatización (Google Apps Script → GitHub Actions)

Para evitar los retrasos y desfases del `cron` interno de GitHub Actions, el disparo periódico se realiza externamente cada **5 minutos** desde **Google Apps Script**:

1. **Autenticación:** Se utiliza un *Fine-grained Personal Access Token* de GitHub (`apps-script-acp-bot`) **sin fecha de expiración**, con permiso **Actions: Read and write** limitado únicamente a este repositorio. El token se guarda de forma segura en `ScriptProperties` bajo la clave `GITHUB_PAT`.
2. **Disparador:** Un activador por tiempo (`triggerCada5Min`) ejecuta una petición `POST` a:

   ```
   https://api.github.com/repos/gmussetti/radares-sinarame-bot/actions/workflows/acp_bot.yml/dispatches
   ```
3. **Ejecución:** GitHub Actions ejecuta `monitor_acp.py`. Si hay novedades, actualiza `estado_acp.json` y `docs/`, y GitHub Pages despliega la nueva versión de la web automáticamente.

> **Importante:** El bloque `schedule:` fue eliminado de `.github/workflows/acp_bot.yml` para evitar colisiones y conflictos de `git push` entre dos relojes disparando al mismo tiempo.

---

## 🔑 Mantenimiento y puntos de control

* **Token de GitHub (`apps-script-acp-bot`):** Configurado sin expiración. Se mantiene guardado únicamente en `ScriptProperties` (`GITHUB_PAT`) dentro de Google Apps Script y nunca en el código. Si alguna vez dejás de usar el trigger o necesitás rotarlo:
  1. Revocar o generar un nuevo *Fine-grained PAT* en GitHub con permiso **Actions: Read and write** sobre `radares-sinarame-bot`.
  2. Pegarlo en `guardarTokenGitHub()` dentro de Google Apps Script y ejecutar la función una vez.
  3. Borrar el token del código en el editor de Apps Script y guardar.
  4. Verificar que `dispararMonitorAcp` devuelva `HTTP 204`.
* **Secrets de Telegram:** `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID` están configurados en *Settings → Secrets and variables → Actions* y no caducan por fecha.
* **Pruebas manuales:** Podés forzar un envío de prueba desde **Actions → Monitor SINARAME → Run workflow**, configurando `force_test: true` y el código del radar en `test_radar` (ej. `RMA2`, `RMA7`).
* **Peso del repositorio:** Aunque los `.gif` vencidos se eliminan de `docs/`, el historial de commits de `main` conserva versiones anteriores. Si en el futuro el repositorio crece demasiado, se puede evaluar limpiar el historial o publicar `docs/` en una rama separada.
