# AI Factory — Arquitectura Completa y Guía de Uso

Esta guía explica **cómo está construida `ai-factory` por dentro**, cómo se conecta con **`HomeTutorPro`** y **`devsusana-portfolio`**, qué hace cada archivo y cada comando, y qué pruebas reales conviene pasar antes de usarla en el día a día.

---

## 1. La idea central: un motor único + contratos por repositorio

Antes, cada proyecto duplicaba su propia carpeta de agentes (`agents_dev/` en Android y `agents_web/` en Portfolio). Ahora hay **un único paquete Python** (`ai-factory`) desacoplado de cualquier producto:

```text
  ai-factory (motor único en Python)
     ├── lee .agents/factory.json   ──▶ HomeTutorPro (Android / Kotlin / Gradle)
     └── lee .agents/factory.json   ──▶ devsusana-portfolio (Web / Kobweb / Gradle)
```

Cada repositorio de producto **solo** aporta su contrato:
1. **`AGENTS.md`**: Constitución global del proyecto (stack, convenciones, límites). Se carga siempre al principio del `system_prompt` para aprovechar el *Prompt Caching*.
2. **`.agents/factory.json`**: Configuración técnica del repo (persona, `build_cmd`, `test_cmd`, `jit_rules`, `default_rules`, `review_rules`, `worktree_base_branch`, `worktree_copy_files`).
3. **`.agents/rules/*.md`**: Reglas especializadas por capa o tema. Solo se inyectan si la spec menciona ciertas palabras clave (*Just-in-Time*).
4. **`specs/_TEMPLATE.md` y `specs/*.md`**: Contratos de cada funcionalidad (`## 2. Alcance (Scope)` y `## 6. Comandos de verificación`).

---

## 2. Mapa completo de módulos (`ai_factory/`)

| Archivo | Responsabilidad |
| :--- | :--- |
| `ai_factory/cli.py` | Punto de entrada CLI (`ai-factory <subcomando>`). Orquesta los 12 subcomandos. |
| `ai_factory/project_config.py` | Carga y guarda `.agents/factory.json` (`ProjectConfig`) y plantillas (`android`, `web`, `generic`). |
| `ai_factory/providers/base.py` | Interfaz común `BaseLLMProvider`, `LLMResponse` y `ToolCall`. |
| `ai_factory/providers/router.py` | `ModelRouter`: asigna modelos por rol (`fast`, `builder`, `reviewer`) y permite overrides por env vars. |
| `ai_factory/providers/gemini_provider.py` | Conector nativo de Google GenAI con reintentos exponenciales ante errores 429/503. |
| `ai_factory/providers/anthropic_provider.py` | Conector de Anthropic (Claude). |
| `ai_factory/core/engine.py` | `AgenticEngine`: bucle ReAct del Builder, carga de reglas JIT, compactación de historial, control FinOps y llamada al `BlindReviewer`. |
| `ai_factory/core/system_tools.py` | Herramientas del agente (`read_file`, `patch_file`, `write_new_file`, `run_command`, `list_files`), parser de Scope y `ToolContext` aislado por instancia/hilo. |
| `ai_factory/core/interactive.py` | Herramientas interactivas (`ask_human` y confirmación de diff antes de aprobar). |
| `ai_factory/core/repo_map.py` | Genera un mapa compacto del repositorio (rutas + símbolos Kotlin/Python) priorizando los archivos dentro del Scope de la spec. |
| `ai_factory/core/blind_reviewer.py` | `BlindReviewer`: agente revisor independiente, sin herramientas de edición y sin historial del Builder. |
| `ai_factory/core/orchestrator.py` | `FeatureOrchestrator`: crea un *git worktree* hermano, copia `worktree_copy_files`, ejecuta `AgenticEngine` y opcionalmente abre PR con `gh`. |
| `ai_factory/core/swarm.py` | `SwarmOrchestrator`: verifica que varias specs tengan Scopes disjuntos y las ejecuta en paralelo en worktrees separados. |
| `ai_factory/core/blueprint.py` | `BlueprintDecomposer`: descompone un documento grande en varias specs con Scopes independientes para lanzarlas con `swarm`. |
| `ai_factory/core/interviewer.py` | `SpecInterviewer`: entrevista interactiva por terminal para refinar una idea y guardar la spec en `specs/`. |
| `ai_factory/core/pr_reviewer.py` | `PRReviewer`: pensado para CI (GitHub Actions); saca el diff de la PR, pasa `BlindReviewer` y publica el comentario en GitHub. |
| `ai_factory/core/maintenance.py` | `run_doctor` (preflight de entorno/API/modelos), `clean_worktrees` (limpieza de `*-wt-*`) y `copy_worktree_files`. |
| `ai_factory/core/telemetry.py` | `RunRecord` y `RunLedger`: calcula costes estimados por modelo y guarda métricas en `.agents/.telemetry/runs.jsonl`. |
| `ai_factory/mcp_server.py` | Servidor MCP por `stdio` (JSON-RPC 2.0) sin dependencias externas para exponer herramientas de `ai-factory` al IDE. |
| `ai_factory/evals/eval_harness.py` | Suite de evaluación determinista (o `--live`) usando `default_cases.json` para detectar regresiones en el `BlindReviewer`. |

---

## 3. Cómo funciona por dentro (los 5 pilares)

### A. Contexto eficiente: Prompt Caching + JIT Rules + Repo Map
En cada ejecución, `AgenticEngine._build_system_prompt()` construye el prompt en este orden exacto:
1. Persona del proyecto (`ProjectConfig.persona`) + **`AGENTS.md`** completo.
2. Protocolo estricto ReAct (inspeccionar antes de editar, `patch_file` quirúrgico, verificar con build/tests).
3. **Reglas JIT**: busca las claves de `jit_rules` dentro del texto de la spec (ej. si la spec habla de `domain/`, carga `.agents/rules/domain.md` y `BUSINESS_RULES.md`; si no coincide ninguna, usa `default_rules`).
4. **Repo Map** (`repo_map.py`): lista de archivos y símbolos (clases, interfaces, funciones) dando prioridad a los archivos que caen dentro del Scope.
5. **Spec activa**: el contenido completo de `specs/<feature>.md`.

Como el `system_prompt` no cambia entre iteraciones del mismo *run*, la caché de prefijo del modelo reutiliza ese bloque pagando solo una fracción del coste.

### B. Aislamiento por Worktree y Scope Enforcement
* **Worktrees (`FeatureOrchestrator` / `SwarmOrchestrator`):** en lugar de ensuciar tu rama actual, crea un directorio hermano `../<repo>-wt-<slug>` en una rama `feat/<slug>` basada en `worktree_base_branch` (`develop`).
* **Archivos locales ignorados (`worktree_copy_files`):** en `HomeTutorPro`, Gradle necesita `local.properties` y `app/google-services.json`, que están en `.gitignore`. `factory.json` los declara en `worktree_copy_files` para copiarlos automáticamente al nuevo worktree.
* **Control de Scope en tiempo de escritura (`ToolContext`):** `extract_allowed_scope_paths()` lee la sección `## 2. Alcance` (ignorando lo que viene tras `PROHIBIDO`). Tanto `patch_file` como `write_new_file` rechazan cualquier ruta fuera de ese prefijo de directorio/archivo (`is_path_in_scope`).
* **Aislamiento de hilos:** `ToolContext` encapsula `workspace_root` y `allowed_scope` por instancia/hilo (`threading.local`), sin `os.chdir()` ni estado global compartido entre workers.

### C. Blind Reviewer (Revisión en 2 fases)
Cuando el Builder termina y deja de pedir herramientas, entra `BlindReviewer` **desde cero** (no ve los pensamientos ni intentos fallidos del Builder, y no tiene herramientas de escritura):
1. **Fase determinista ($0.00):**
   * Comprueba que haya cambios reales (`git diff HEAD` + archivos nuevos sin trackear, excluyendo `.agents/.telemetry/`).
   * Comprueba que **todos** los archivos modificados estén dentro del Scope de la spec.
   * Ejecuta los comandos de `## 6. Comandos de verificación` (ej. `./gradlew compileDebugKotlin` o `./gradlew kobwebExport`). Si fallan, rechaza sin llamar al LLM.
2. **Fase LLM (`reviewer`):**
   * Revisa el diff + la spec + los logs de verificación + `review_rules` de `factory.json` y emite `VERDICT: PASS` o `VERDICT: FAIL`.
   * Si falla y quedan rondas (`max_review_rounds = 1`), le devuelve al Builder los fallos concretos para que los corrija.

### D. FinOps: por qué existe, para qué sirve y cómo funciona

#### ¿Por qué y para qué?
Un agente ReAct autónomo puede quemar presupuesto muy rápido si no tiene frenos:
1. **Crecimiento cuadrático de tokens:** en cada turno se reenvía todo el historial anterior (incluyendo salidas enormes de `./gradlew` o archivos leídos).
2. **Bucles infinitos:** si el agente se atasca repitiendo el mismo parche o comando que falla, puede agotar las 25–30 iteraciones gastando dinero sin avanzar.
3. **Sobrecoste por modelo:** usar un modelo caro para tareas mecánicas (leer archivos, aplicar parches) dispara la factura sin mejorar el resultado.
4. **Ceguera de costes:** sin registro por repositorio, no sabes cuánto cuesta implementar una feature ni qué porcentaje de ejecuciones termina aprobado.

#### Las 6 defensas FinOps de `ai-factory`
1. **Routing por rol (`ModelRouter` en `providers/router.py`):**
   * Usa por defecto un modelo ligero para construir (`gemini-3.1-flash-lite` en `builder`/`fast`) y uno más capaz solo para la revisión final (`gemini-3.8-flash` en `reviewer`).
   * Se puede sobreescribir con `AI_FACTORY_BUILDER_MODEL` y `AI_FACTORY_REVIEWER_MODEL` (o `--provider claude`).
2. **Preflight a coste \$0.00 (`ai-factory dry-run`):**
   * Antes de gastar nada, calcula cuántos tokens base tiene el prompt, qué reglas JIT se cargarán, qué Scope se ha detectado y qué comandos se ejecutarán.
3. **Prompt Caching + Reglas JIT:**
   * Lo estable (`AGENTS.md` + protocolo) va al principio del `system_prompt` y no cambia entre turnos, maximizando `cached_tokens`.
   * Las reglas de `.agents/rules/` solo se inyectan si la spec las necesita.
4. **Control de tamaño de historial y logs:**
   * `system_tools.run_command` recorta salidas largas conservando cabecera + final (donde Gradle imprime el error).
   * `AgenticEngine._compact_tool_results()` resume resultados de turnos antiguos (conservando `head + tail`) para evitar crecimiento cuadrático.
5. **Cortafuegos en tiempo de ejecución:**
   * **Presupuesto duro (`--max-cost-usd`):** si `estimated_cost_usd >= max_cost_usd`, detiene la ejecución (`outcome = "budget_exceeded"`).
   * **Detección de bucle (*Stall Detection*):** si el agente repite exactamente la misma llamada de herramienta 3 veces seguidas, se detiene (`outcome = "stalled"`).
6. **Contabilidad por repositorio (`RunLedger` en `core/telemetry.py`):**
   * Al terminar cada `run`, guarda una línea JSON en `<repo>/.agents/.telemetry/runs.jsonl` (ignorado en `.gitignore` en ambos repos) con `iterations`, `tool_calls`, `input_tokens`, `output_tokens`, `cached_tokens`, `cache_hit_rate`, `estimated_cost_usd`, `blind_review_passed`, `outcome` y `duration_sec`.
   * Con `ai-factory ledger --repo /ruta/al/repo` ves el resumen agregado (`total_runs`, `approved_runs`, `approval_rate`, `total_cost_usd`, `avg_cost_usd`).

---

### E. Servidor MCP (`ai-factory mcp`): qué es, cómo se usa y cómo se conecta a los proyectos

#### ¿Para qué sirve?
Cuando programas desde el IDE (Antigravity, Claude Code, Cursor, etc.) sin lanzar el bucle autónomo `ai-factory run`, el servidor MCP permite que **tu asistente del IDE consulte las mismas reglas, contratos y métricas de `ai-factory`** sin duplicar scripts en cada repo.

#### ¿Cómo funciona por dentro?
* Vive en `ai_factory/mcp_server.py` y se arranca con `ai-factory mcp`.
* Es un servidor **JSON-RPC 2.0 sobre `stdio`** (lee peticiones JSON línea a línea por `stdin` y responde por `stdout`), sin dependencias externas.
* Implementa el ciclo estándar MCP: `initialize`, `notifications/initialized`, `tools/list` y `tools/call`.

#### ¿Cómo se conecta con `HomeTutorPro` y `devsusana-portfolio`?
**No hay que instalar nada dentro de `HomeTutorPro` ni de `devsusana-portfolio`.**
1. Configuras **una sola vez** el servidor MCP en tu cliente/IDE apuntando al ejecutable de `ai-factory` dentro de su `.venv`:
   ```json
   {
     "mcpServers": {
       "ai-factory": {
         "command": "/Users/susanacordobaserrano/ai-factory/.venv/bin/ai-factory",
         "args": ["mcp"]
       }
     }
   }
   ```
2. Cuando trabajas en **`HomeTutorPro`** o en **`devsusana-portfolio`**, el cliente MCP llama a las herramientas pasando el parámetro `repo` con la ruta del proyecto (y `ai-factory` lee su `.agents/factory.json`, sus reglas y su `.agents/.telemetry/runs.jsonl`).

#### Las 4 herramientas MCP expuestas
| Herramienta | Parámetros | Qué hace en el proyecto destino |
| :--- | :--- | :--- |
| `factory_get_config` | `repo` | Devuelve el `.agents/factory.json` del proyecto (`persona`, `build_cmd`, `test_cmd`, `jit_rules`, `review_rules`, etc.). |
| `factory_select_jit_rules` | `repo`, `spec_text` | Dada una spec, devuelve qué archivos de `.agents/rules/*.md` aplican (o `default_rules`). |
| `factory_check_scope` | `spec_text`, `files` | Valida si una lista de archivos que vas a tocar cumple el `## 2. Alcance (Scope)` de la spec (`in_scope`, `violations`). |
| `factory_ledger_summary` | `repo` | Devuelve el resumen FinOps (`total_runs`, `approved_runs`, `approval_rate`, `total_cost_usd`, etc.) de ese proyecto. |

---

## 4. Flujo de trabajo recomendado (de la idea a la PR)

1. **Comprobar salud del entorno (gratis):**
   ```bash
   ai-factory doctor --repo /ruta/al/repo --provider gemini
   ```
2. **Crear o refinar la spec (opcional):**
   ```bash
   ai-factory interview --repo /ruta/al/repo --goal "Descripción de la feature"
   ```
3. **Preflight a coste $0.00 (ver qué reglas JIT, Scope y comandos detecta):**
   ```bash
   ai-factory dry-run --repo /ruta/al/repo --spec specs/mi_feature.md --max-cost-usd 0.15
   ```
4. **Ejecutar en worktree aislado:**
   ```bash
   ai-factory run --repo /ruta/al/repo --spec specs/mi_feature.md --max-cost-usd 0.15
   ```
   *(O en paralelo si tienes un blueprint o varias specs con Scopes disjuntos usando `blueprint` / `swarm`.)*
5. **Revisar telemetría y limpiar worktrees cuando termines:**
   ```bash
   ai-factory ledger --repo /ruta/al/repo
   ai-factory clean --repo /ruta/al/repo --delete-branches
   ```

---

## 5. Requisitos, Instalación y Configuración Necesaria

### A. Requisitos del sistema
* **Python >= 3.10** (dependencias en `pyproject.toml`: `google-genai>=1.0.0` y `anthropic>=0.40.0`).
* **Git** (obligatorio para worktrees, `BlindReviewer` y `PRReviewer`).
* **GitHub CLI (`gh`)** *(opcional)*: solo si quieres usar `--pr` en `run` o `swarm` para crear PRs desde terminal (`gh auth login`).
* **Requisitos propios de cada proyecto:**
  * **`HomeTutorPro`**: JDK 21, Android SDK (`local.properties`) y `app/google-services.json` (se copian solos al crear worktrees vía `worktree_copy_files`).
  * **`devsusana-portfolio`**: JDK 21 (para `./gradlew kobwebExport`), Python 3 (para `scripts/verify_export.py`) y Firebase CLI si despliegas manualmente.

### B. Instalación local de `ai-factory`
Dentro de `/Users/susanacordobaserrano/ai-factory`:
```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e .
```
Para poder ejecutar `ai-factory` desde cualquier carpeta (por ejemplo dentro de `HomeTutorPro` o `devsusana-portfolio`) sin activar el `.venv` cada vez, añade el `bin` al `PATH` en `~/.zshrc` o crea un enlace simbólico:
```bash
# Opción recomendada: symlink en ~/.local/bin (si está en tu PATH)
ln -sf /Users/susanacordobaserrano/ai-factory/.venv/bin/ai-factory ~/.local/bin/ai-factory
```

### C. Variables de entorno (API Keys y modelos)
Añade en tu `~/.zshrc` (o expórtalas en la sesión antes de lanzar `run`, `interview`, `blueprint`, `pr-review` o `eval --live`):
```bash
# Obligatoria si usas Gemini (provider por defecto)
export GEMINI_API_KEY="tu-api-key-de-gemini"

# Solo si usas --provider claude o --reviewer-provider claude
export ANTHROPIC_API_KEY="tu-api-key-de-anthropic"

# Opcionales: sobreescriben los modelos por defecto del ModelRouter
# (por defecto: gemini-3.1-flash-lite y gemini-3.8-flash)
export AI_FACTORY_BUILDER_MODEL="gemini-3.1-flash-lite"
export AI_FACTORY_REVIEWER_MODEL="gemini-3.8-flash"
```
*(Comandos como `dry-run`, `doctor`, `ledger`, `clean`, `eval` determinista y `mcp` no consumen tokens.)*

### D. Configuración en GitHub (CI / Secrets)
* **`HomeTutorPro` (`.github/workflows/agent-review.yml`):**
  * Requiere el secret **`GEMINI_API_KEY`** en GitHub (`Settings > Secrets and variables > Actions`). `GITHUB_TOKEN` lo genera GitHub automáticamente.
  * Opcional: variable `AI_FACTORY_REVIEWER_MODEL` en `Actions > Variables`.
  * Requiere que la rama **`main`** de `DEVSusana/ai-factory` en GitHub esté al día con `develop`, ya que el workflow instala `git+https://github.com/DEVSusana/ai-factory.git`.
* **`devsusana-portfolio` (`.github/workflows/web-ci.yml`):**
  * **No requiere ningún secret** (solo compila con Kobweb y ejecuta `scripts/verify_export.py` en cada PR).

### E. Configuración del MCP en el IDE (opcional)
Si quieres usar las herramientas MCP de `ai-factory` desde Antigravity, Claude Code o Cursor, añade esto una sola vez en la configuración MCP de tu IDE (sin instalar nada dentro de `HomeTutorPro` ni `devsusana-portfolio`):
```json
{
  "mcpServers": {
    "ai-factory": {
      "command": "/Users/susanacordobaserrano/ai-factory/.venv/bin/ai-factory",
      "args": ["mcp"]
    }
  }
}
```

---

## 6. Estado actual: qué está verificado y qué falta por probar

### Ya verificado en local
* Suite unitaria de `ai-factory`: **15/15 tests** pasando (`unittest discover -s tests`), cubriendo `ProjectConfig`, `ModelRouter`, `AgenticEngine` (JIT, budget, stall), `BlindReviewer`, `SwarmOrchestrator`, `BlueprintDecomposer`, `SpecInterviewer`, `PRReviewer`, `MCP`, `doctor`, `clean`, `repo_map`, `worktree_copy_files` y aislamiento de `ToolContext`.
* Validación estática del portfolio: `scripts/verify_export.py` verifica correctamente los HTML exportados en `public/`.

### Pendiente de probar en entorno real (con API Key y en GitHub)
1. **Sincronizar `main` en `ai-factory`:** fusionar `develop` → `main` y hacer `push origin main` en GitHub para que `HomeTutorPro/.github/workflows/agent-review.yml` instale la versión actualizada al abrir una PR.
2. **Probar `doctor` con `GEMINI_API_KEY` real:** confirmar que `"models_verified": true` y `"ok": true` en ambos repos.
3. **Hacer 1 `run` piloto de extremo a extremo:** probar una spec pequeña real (p. ej. un ajuste menor en `HomeTutorPro` y otro en `devsusana-portfolio`) con `--max-cost-usd 0.10` para validar la creación de worktree, compilación Gradle dentro del worktree, `BlindReviewer` y `clean`.
4. **Probar CI en una PR real:**
   * En `devsusana-portfolio`: confirmar que `web-ci.yml` pasa en una PR (especialmente que `./gradlew kobwebExport` completa en `ubuntu-latest`).
   * En `HomeTutorPro`: confirmar que `agent-review.yml` comenta correctamente en la PR usando `ai-factory pr-review`.
