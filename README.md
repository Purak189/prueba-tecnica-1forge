# Servicio Resiliente de Campañas de WhatsApp (Parte 1)

API REST pura en **Django 5.x** para el envío resiliente de campañas outbound de WhatsApp, gestión de cupos diarios en hora Lima (`America/Lima`), circuit breakers por línea, ingesta idempotente de webhooks entrantes y métricas por campaña.

> **Bonus (Frontend desacoplado):** El panel web en **React + Tailwind** se encuentra separado en la carpeta `part1-bonus/`.

---

## 1. Cómo levantar el proyecto y ejecutar pruebas

### Con Docker (recomendado)
Desde la raíz del repositorio:
```bash
docker compose up --build
```
Esto levanta simultáneamente:
- **Backend API (`part1/`):** `http://localhost:8000` (ejecuta `migrate` automáticamente)
- **Mini-CRM Web (`part1-bonus/`):** `http://localhost:5173`

Endpoints principales de la API:
- **Health Check:** `GET http://localhost:8000/` (verifica conexión real a BD y retorna hora Lima)
- **Campañas:** `GET /api/campaigns/` y `POST /api/campaigns/`
- **Importar CSV:** `POST /api/contacts/import/` (`multipart/form-data` con `file` y `campaign_id` opcional)
- **Despacho de campaña:** `POST /api/campaigns/<id>/dispatch/`
- **Métricas por campaña:** `GET /campaigns/<id>/metrics`
- **Pool de líneas:** `GET /api/lines/` y `POST /api/lines/seed/`
- **Webhook entrante:** `POST /webhook/inbound`

### Flujo de Demo en 4 pasos (Mini-CRM en `http://localhost:5173`)
1. **Inicializar líneas:** Verifica el indicador verde de salud del backend en el header y haz clic en **"Inicializar líneas de prueba"** (`POST /api/lines/seed/`).
2. **Crear campaña y cargar CSV:** Crea una campaña (máx. 180 caracteres), haz clic en **"Descargar CSV de ejemplo"** y súbelo con **"Subir CSV e Inscribir"** para ver importados, inscritos y descartados.
3. **Ejecutar despacho:** Presiona **"Ejecutar ciclo de despacho"** para rotar líneas, visualizar KPIs (`Enviados`, `Pendientes`, `Fallidos` como `No LID for user`) y barras de uso diario.
4. **Simular respuestas:** Usa el **Simulador de Webhook Entrante** con los botones rápidos (*"Sí, me interesa"*, *"Gracias por escribir, horario de oficina"*, *"STOP baja"*) y observa la clasificación y actualización automática de métricas.

### En local
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r part1/requirements.txt
copy part1\.env.example part1\.env
python part1/manage.py migrate
python part1/manage.py runserver
```

### Pruebas y cobertura (`pytest --cov`)
```powershell
cd part1
..\.venv\Scripts\pytest.exe --cov
```

---

## 2. Decisiones de arquitectura

Se adoptó una arquitectura **Django REST desacoplada** con capa explícita de **servicios de dominio (`services/`)**, **adaptadores de proveedor (`providers/`)** y **CORS (`django-cors-headers`)** configurado por `.env` para el frontend en `part1-bonus/`:

- **Modelos (`apps/messaging/models.py`)**: encapsulan el estado persistente e invariantes críticas a nivel de base de datos (`UniqueConstraint` por campaña/contacto, `message_id` único en `InboundMessage`, validación de 180 caracteres en `Campaign`).
- **Servicios (`apps/messaging/services/`)**: concentran la lógica de negocio pura (`csv_importer.py`, `dispatcher.py`, `inbound_classifier.py`, `metrics.py`), manteniéndola desacoplada de HTTP/CLI para reutilizarla idénticamente desde endpoints, management commands y tests.
- **Proveedores (`apps/messaging/providers/`)**: la clase abstracta `WhatsAppProvider` desacopla el despachador del transporte concreto. `MockProvider` permite reproducir de forma determinista timelocks (`463`), capping diario (`475`), errores de usuario (`500 No LID`) y caídas de red (`ProviderConnectionError`), facilitando sustituirlo por un cliente real (Meta Cloud API / Evolution API / Baileys) sin tocar el dominio.
- **Seguridad en logs (`config/logging_filters.py`)**: `SensitiveDataFilter` enmascara teléfonos peruanos (`51987***321`) y redacta cuerpos de mensajes (`[REDACTED]`) antes de emitir cualquier registro.

---

## 3. Detección de `AUTO_REPLY` e Idempotencia

### Detección de `AUTO_REPLY` sin bucles
En `apps/messaging/services/inbound_classifier.py`, todo mensaje entrante se evalúa en orden estricto (`OPT_OUT` → `AUTO_REPLY` → `INTERESADO` → `OTRO`). Se clasifica como `AUTO_REPLY` si cumple cualquiera de dos reglas:
1. **Regla temporal (< 10 s):** el `timestamp` del mensaje entrante ocurre menos de 10 segundos después del `sent_at` del último `CampaignDelivery` con estado `SENT` para ese contacto.
2. **Regla léxica:** el cuerpo normalizado (sin tildes, minúsculas) coincide con patrones típicos de bots/ausencia (`"horario de atención"`, `"gracias por escribir"`, `"en breve te atenderemos"`, `"mensaje automático"`, `"fuera de horario"`).

El procesamiento de `AUTO_REPLY` **nunca** encola ni dispara mensajes salientes, cortando cualquier posible bucle infinito.

### Garantía de Idempotencia
- **Outbound (`CampaignDelivery`)**: la restricción de base de datos `UniqueConstraint(fields=['campaign', 'contact'], name='uq_delivery_campaign_contact')` impide duplicar entregas incluso ante reinicios o reejecuciones. El despachador solo procesa entregas en estado `PENDING` para contactos `VALID`.
- **Inbound (`InboundMessage`)**: el campo `message_id` es único (`unique=True`). Antes de procesar, `process_inbound_webhook` verifica si `message_id` ya existe (y maneja `IntegrityError` ante concurrencia) devolviendo `200 OK` con `"duplicate": true` sin reprocesar ni alterar el estado del contacto.

---

## 4. Reporte de cobertura (`pytest --cov`)

Resultado obtenido ejecutando `pytest --cov` sobre `apps.messaging` y `config.logging_filters`:
- **Cobertura total:** **93%** (`990` sentencias, `71` sin cubrir, `20` pruebas pasando en `2.31s`).
- **Qué se decidió no cubrir en esta etapa:**
  - Ramas defensivas de fallback ante `IntegrityError` concurrente o archivos `Path`/binarios en `csv_importer.py` (82%).
  - Ramas de error de parsing JSON/timestamp inválido en `views.py` (85%) y ejecución CLI sin `--campaign-id` en `dispatch_campaigns.py` (81%).
  - Métodos `__str__` de modelos y ramas secundarias de formatos no estándar en `logging_filters.py` (78%).

---

## 5. Uso de IA

Se utilizó **Antigravity (asistente de ingeniería de software basado en IA)** como copiloto técnico para:
- Acelerar el scaffolding del proyecto Django, definición de modelos, migraciones, vistas MTV y configuración de Docker.
- Diseñar casos de prueba unitarios y de integración para escenarios temporales (`ZoneInfo("America/Lima")`, `FakeClock`, circuit breakers `463`/`475`/`500`).
- Revisar la consistencia de las restricciones de idempotencia, sanitización de logs e historial de commits.

---

## 6. Evolución y Roadmap (Fuera de alcance actual)

### Arquitectura Multi-Agente / Multi-Vendedor con asignación Round-Robin
Para derivar automáticamente los leads clasificados como **`INTERESADO`** hacia asesores humanos disponibles, se propone la siguiente evolución desacoplada:

1. **Nuevos modelos de dominio:**
   - `SalesAgent`: `user` (FK), `is_available` (bool), `active_chats_count` (int), `max_concurrent_chats` (int), `last_assigned_at` (DateTimeField).
   - `LeadAssignment`: `inbound_message` / `contact`, `agent` (FK nullable), `status` (`QUEUED`, `ASSIGNED`, `CLOSED`), `assigned_at`.
2. **Cola asíncrona (Celery / Redis o Django-Q):**
   - Cuando `inbound_classifier.py` clasifica un mensaje como `INTERESADO`, publica un evento/tarea `assign_interested_lead(contact_id, inbound_id)` sin bloquear la respuesta `200 OK` del webhook.
3. **Algoritmo Round-Robin con bloqueo optimista/pesimista:**
   - El worker selecciona dentro de `transaction.atomic()` al `SalesAgent` con `is_available=True` y `active_chats_count < max_concurrent_chats`, ordenado por `last_assigned_at ASC NULLS FIRST, id ASC` usando `select_for_update(skip_locked=True)`.
   - Si no hay asesores disponibles, el `LeadAssignment` permanece en estado `QUEUED` y se reintenta cuando un asesor libera un cupo o cambia su estado a disponible.
4. **Notificación en tiempo real:**
   - Actualización del panel web mediante WebSockets (Django Channels) o polling ligero para alertar al asesor asignado con el contexto de la campaña origen.

---

## Parte 2 — Auditoría y Corrección Quirúrgica (`part2/`)

En `part2/` se conserva intacto el archivo original con errores (`dispatch_buggy.py`) junto con su análisis detallado (`part2/BUGS.md`), la versión corregida quirúrgicamente (`part2/dispatch_fixed.py`) y la suite de regresión (`part2/test_dispatch.py`).

### Cómo ejecutar los tests de la Parte 2
- Contra la versión corregida (`dispatch_fixed.py`):
  ```powershell
  .\.venv\Scripts\pytest.exe part2/test_dispatch.py
  ```
- Contra la versión original con bugs (`dispatch_buggy.py`) para verificar la regresión:
  ```powershell
  $env:TARGET_MODULE="buggy"; .\.venv\Scripts\pytest.exe part2/test_dispatch.py
  ```

