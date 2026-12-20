# DROPI INTELLIGENCE — MVP Opción A (Fase 1)

Sistema local determinista de inteligencia comercial para **Dropi Ecuador**, diseñado con arquitectura **Opción A**:
- **Ingesta asistida por Antigravity + Dropi MCP oficial (allowlist estricta de 8 herramientas de solo lectura)**
- **Validación estricta con Pydantic v2** (sanitización de `\r\n`, derivación `SIMPLE` vs `VARIABLE`, Zero-PII)
- **Persistencia local en SQLite WAL** (`PRAGMA journal_mode=WAL`, `foreign_keys=ON`, queries 100% parametrizadas)
- **FastAPI local con bind estricto a `127.0.0.1`**

## Ejecución local
```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

## Pruebas (`pytest`)
```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
