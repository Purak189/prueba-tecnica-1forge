# Prueba Técnica — Servicio de Envío de Campañas de WhatsApp

Repositorio estructurado para alojar la **Parte 1** y la **Parte 2** de la prueba técnica.

## Estructura

- `part1/`: Servicio de envío de campañas de WhatsApp resiliente en Django 5.x (arquitectura MTV + `services/` + `providers/`).

## Inicio rápido (`part1/`)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r part1/requirements.txt
copy part1\.env.example part1\.env
python part1/manage.py migrate
python part1/manage.py test
```
