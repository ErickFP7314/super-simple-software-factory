# Factory UI

Interfaz web local para operar una fábrica SSSF ya instalada: lanzar workflows, ver runs, fases, contexto por agente y eventos, revisar lo terminado, cambiar modelo y thinking del roster, y programar prompts (cron).

```bash
uv run .claude/skills/sssf/apps/factory-ui/server.py                 # cwd = repo con adws/
uv run .claude/skills/sssf/apps/factory-ui/server.py --project /ruta --port 4910
```

Abre `http://127.0.0.1:4900`. Sin dependencias (Python estándar). No arranca nada por sí sola.

- Vistas: Fábrica, Atención (bandeja de revisión), Run (fases, eventos, agentes, gates, archivos crudos), Agentes · Core 4, Cron, Changelog, Ajustes (temas, barra de navegación, atajos).
- Paridad agente↔UI: cada botón es una llamada de `/api/index`.
- Seguridad: solo `127.0.0.1`, valida `Host`/`Origin`, exige `X-SSSF-UI` en los POST, sin shell (listas de argumentos), archivos solo de `adws/adw_data/sessions/`.
- Límites: los cron corren solo mientras el servidor esté abierto; no compacta contexto; no es un chat; no sustituye al visualizador (`apps/visualizer`) para la cascada por carriles.
- Verificado: API, edición del YAML, seguridad y carga en navegador contra una base de datos de prueba. No verificado: lanzar ADWs reales, cron y detener runs vivos desde la UI.
