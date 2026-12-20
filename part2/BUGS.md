# Análisis de Bugs — `part2/dispatch_buggy.py`

A continuación se documentan los errores detectados línea por línea en `part2/dispatch_buggy.py`, su impacto en producción y la corrección aplicada en `part2/dispatch_fixed.py`.

---

## 1. Configuración de fecha/hora y modelo `Line`

| Ubicación | Descripción del Bug | Consecuencia en Producción | Corrección en `dispatch_fixed.py` |
|---|---|---|---|
| `Line.__init__` (L17) y `run_campaign` (L44) | Uso de `date.today()` y `datetime.now()` sin zona horaria (`America/Lima`). | Si el servidor corre en UTC (estándar en cloud/Docker), el corte de presupuesto diario ocurre a las 19:00 hora Lima en vez de medianoche, y las comparaciones entre `datetime` naive/aware lanzan `TypeError`. | Se usa `ZoneInfo("America/Lima")` (`_to_lima_now` / `_lima_today`) de forma consistente en `Line.__init__`, `can_send` y `run_campaign`. |

---

## 2. `pick_line(lines)` (L26-28)

| Ubicación | Descripción del Bug | Consecuencia en Producción | Corrección en `dispatch_fixed.py` |
|---|---|---|---|
| `pick_line` (L26-28) | No filtra líneas `RESTRICTED` ni `RETIRED`, ni reactiva líneas `RESTRICTED` cuyo `restricted_until <= now`. | Selecciona líneas bloqueadas o retiradas; además, las líneas que cumplieron su timelock de 6h o capping diario nunca vuelven a `ACTIVE`. | Acepta `now=None`, reactiva líneas `RESTRICTED` vencidas (`restricted_until <= now`) y filtra únicamente líneas elegibles (`can_send(line, now)`). |
| `pick_line` (L28) | No resetea el cupo del día anterior antes de comparar `line.sent_today`. | Una línea que ayer envió 20 mensajes y hoy 0 aparece con `sent_today=20` y queda postergada frente a otras. | `can_send(line, now)` resetea el presupuesto diario al evaluar cada candidata antes de elegir el mínimo `sent_today`. |
| `pick_line` (L28) | `min(lines, ...)` lanza `ValueError` si no hay ninguna línea elegible. | Caída no controlada (`ValueError: min() iterable argument is empty`) que aborta la campaña. | Retorna `None` cuando no hay líneas elegibles. |

---

## 3. `can_send(line, now)` (L30-37)

| Ubicación | Descripción del Bug | Consecuencia en Producción | Corrección en `dispatch_fixed.py` |
|---|---|---|---|
| `can_send` (L31-32) | Usa `date.today()` en vez de la fecha de `now` en `America/Lima`, y al resetear `line.sent_today = 0` **olvida actualizar `line.budget_day`**. | Al cambiar de día, `line.budget_day != today` es verdadero en **cada** llamada, reseteando `sent_today = 0` infinitamente y provocando envíos ilimitados (ban seguro de la línea). | Se calcula `today_lima = _to_lima(now).date()` y al resetear se actualiza `line.budget_day = today_lima`. |
| `can_send` (L33) | Compara `line.sent_today > DAILY_MAX` en vez de `>=`. | Permite enviar 21 mensajes en lugar de 20 (`DAILY_MAX`). | Se corrige a `line.sent_today >= DAILY_MAX`. |
| `can_send` (L35) | Usa `(now - line.last_sent_at).seconds` en vez de `.total_seconds()`. | `.seconds` solo devuelve el resto módulo 24h; una línea inactiva por 1 día y 5 minutos (86,700 s) reporta `300 < 900` y queda falsamente bloqueada. | Se reemplaza por `(now - line.last_sent_at).total_seconds() < MIN_INTERVAL_SECONDS`. |
| `can_send` (L30-37) | No valida `line.state == "ACTIVE"`. | Permite enviar desde líneas `RESTRICTED` o `RETIRED`. | Se verifica `line.state == "ACTIVE"` (previa reactivación si `restricted_until <= now`). |

---

## 4. `normalize(phone)` (L39-40)

| Ubicación | Descripción del Bug | Consecuencia en Producción | Corrección en `dispatch_fixed.py` |
|---|---|---|---|
| `normalize` (L39-40) | Solo ejecuta `phone.strip()`. | El mismo contacto en formatos `987654321`, `+51 987654321` y `51-987-654-321` se trata como 3 números distintos, rompiendo la deduplicación contra `already_sent` y dejando pasar números inválidos. | Normaliza móviles peruanos al formato canónico `51XXXXXXXXX` (11 dígitos) y retorna `None` si el número es inválido. |

---

## 5. `run_campaign(contacts, lines, provider, already_sent, now=None)` (L42-57)

| Ubicación | Descripción del Bug | Consecuencia en Producción | Corrección en `dispatch_fixed.py` |
|---|---|---|---|
| `run_campaign` (L52) | `log.info("enviando a %s desde %s: %s", phone, line.name, MESSAGE)` imprime el teléfono completo y el cuerpo del mensaje. | Exposición de PII y contenido confidencial en logs de servidor/observabilidad. | Se enmascara el teléfono (`51987***321`) con `mask_phone()` y se elimina `MESSAGE` del log. |
| `run_campaign` (L53-57) | Nunca agrega `phone` a `already_sent` tras un envío exitoso (`200`). | Reenvíos duplicados al mismo contacto dentro de la corrida o en reintentos. | En `status == 200`, se agrega `phone` a `already_sent`. |
| `run_campaign` (L56-57) | Incrementa `line.sent_today += 1` y actualiza `line.last_sent_at` incluso en respuestas fallidas (`463`, `475`, `500`). | Desperdicia el cupo diario de la línea en mensajes no entregados y activa cooldown falso. | Solo incrementa `sent_today` y actualiza `last_sent_at` cuando `status == 200`. |
| `run_campaign` (L54-55) | En `463` y `475` marca `line.state = "RESTRICTED"` sin asignar `line.restricted_until`. | La línea queda bloqueada indefinidamente sin poder recuperarse tras las 6h (`463`) o la medianoche Lima (`475`). | Asigna `restricted_until = now + timedelta(hours=6)` para `463` y la próxima medianoche en `America/Lima` para `475`. |
| `run_campaign` (L53-57) | No maneja `500 No LID` ni excepciones de conexión del proveedor (`ProviderConnectionError`). | Una caída puntual de una línea aborta toda la campaña; un `500 No LID` no invalida al contacto y se reintenta infinitamente. | Captura errores de conexión saltando esa línea solo en el ciclo actual (sin retirarla); en `500`, agrega el contacto a `invalid_contacts` sin penalizar la línea. |
| `run_campaign` (L49-51) | Si `pick_line` retorna `None` o no hay línea disponible, no reintenta con otra línea tras un `463`/`475`/error de conexión y si `pick_line` falla rompe la corrida. | Pérdida de envíos posibles con otras líneas sanas o caída del proceso. | Itera buscando otra línea elegible en el ciclo; si no hay ninguna disponible (`line is None`), finaliza limpiamente preservando el estado. |

---

## 6. `handle_inbound(msg, provider)` (L60-70)

| Ubicación | Descripción del Bug | Consecuencia en Producción | Corrección en `dispatch_fixed.py` |
|---|---|---|---|
| `handle_inbound` (L60-70) | Carece de verificación de idempotencia por `message_id`. | Webhooks reintentados ejecutan acciones y respuestas duplicadas. | Verifica `message_id` contra `seen_ids` y retorna inmediatamente si ya fue procesado. |
| `handle_inbound` (L63-64) | No persiste el `OPT_OUT` ni detecta frases como `"no me escriban"` o `"cancelar"`. | Se sigue contactando a usuarios que solicitaron la baja (riesgo legal/bloqueo). | Detecta `"baja"`, `"stop"`, `"no me escriban"`, `"cancelar"` y persiste el teléfono normalizado en `opted_out`. |
| `handle_inbound` (L65-69) | Responde automáticamente a todo mensaje que no sea `"baja"` o `"stop"`. | **Bucle infinito** de respuestas automáticas contra bots/auto-responders (`AUTO_REPLY`). | Clasifica en `OPT_OUT`, `AUTO_REPLY` (<10s o patrones automáticos), `INTERESADO` y `OTRO`; **nunca** responde a un `AUTO_REPLY`. |
