# Formato de checkpoint

Un checkpoint es la evidencia verificable de lo que una asignación ha hecho.
Combina deliberadamente dos fuentes que pueden contradecirse:

- lo que el **agente dice** que hizo;
- lo que **Git muestra** que hizo.

FlowMarshal nunca trata la primera como verdad. Se guardan juntas precisamente
para poder compararlas, y el briefing del siguiente agente le dice que inspeccione
la segunda.

---

## 1. Un directorio, no un archivo

```text
checkpoints\CP-2VBN8HTR\
├── checkpoint.yaml    manifiesto legible
├── working.patch      diff sin stage  (ausente si está vacío)
└── staged.patch       diff con stage  (ausente si está vacío)
```

Los parches viven en archivos aparte. Empotrar un parche en YAML lo re-entrecomilla
en cada reescritura y lo deja inservible sin extraerlo antes; así se pueden pasar
directamente a `git apply`.

Un parche vacío **no se escribe**. Un `working.patch` de cero bytes sería
indistinguible de una captura que falló.

---

## 2. `checkpoint.yaml`

```yaml
schema_version: 1
checkpoint_id: CP-2VBN8HTR
task_id: FM-20260806-A1B2C3D4
assignment_id: ASG-7K3MQ9WZ
agent_id: fake
created_at: '2026-08-06T11:04:07Z'

# Desde la fase 3, la evidencia viene del worktree aislado de la asignacion.
workspace_id: WS-EF56GH78
worktree_path: C:\Users\...\FlowMarshal\w\9c1c7b431fc2\20260806-a1b2cd34\ef56gh78
branch_name: flowmarshal/fm-20260806-a1b2cd34/ws-ef56gh78

git:
  repository_root: C:\Users\...\FlowMarshal\w\9c1c7b431fc2\20260806-a1b2cd34\ef56gh78
  branch: develop            # null si HEAD está desprendido
  head_commit: 716e9d2…      # sha completo; null si no hay commits
  is_detached: false
  has_commits: true
  changes:
    - path: src/main/java/ReturnService.java
      index_status: M
      worktree_status: ' '
      original_path: null
    - path: informe de ventas.txt
      index_status: '?'
      worktree_status: '?'
      original_path: null
  working_patch_bytes: 1834
  staged_patch_bytes: 0

contribution:
  agent_id: fake
  execution_id: EXE-QW4ZP1LM
  summary: Endpoint de creación implementado
  completed:
    - Endpoint de creación
    - Validación del estado del pedido
  pending:
    - Persistencia de la devolución
  failed_attempts:
    - ReturnServiceTest falla por una dependencia no mockeada
  notes: null

verification:
  results: []                # siempre vacío en la fase 2

working_patch: working.patch # null si el diff estaba vacío
staged_patch: null
```

---

## 3. La evidencia de Git

**Se captura desde el worktree de la asignación**, nunca desde el checkout del
usuario: describir el árbol de trabajo del usuario contaría los cambios
equivocados. Los campos `workspace_id`, `worktree_path` y `branch_name` dicen de
dónde salió, y `git.repository_root` apunta al worktree, no al repositorio.

Las asignaciones creadas antes de la fase 3 no tienen workspace; sus checkpoints
llevan esos tres campos a `null` y siguen capturando desde el repositorio.

Se captura con estos comandos, siempre como listas de argumentos y a través del
`GitClient`:

| Dato | Comando |
| --- | --- |
| Commit HEAD | `git rev-parse HEAD` |
| Rama | `git branch --show-current` |
| Estado del árbol | `git status --porcelain=v1 -z` |
| Diff sin stage | `git diff --binary` |
| Diff con stage | `git diff --cached --binary` |

### Por qué `-z`

Sin `-z`, Git entrecomilla y escapa cualquier ruta con espacios o bytes no ASCII,
y habría que desescaparla para usarla. Con separadores NUL las rutas llegan tal
cual. Las entradas de renombrado o copia (`R`, `C`) traen un segundo campo con la
ruta original, así que el parseo no puede ser un `split` a secas.

### Por qué los diffs se capturan como bytes

`ProcessRequest.binary_output` mantiene la salida sin decodificar. Un parche
decodificado con una codificación tolerante y vuelto a codificar como UTF-8 puede
cambiar de bytes, y un parche cuyos bytes cambiaron **ya no se aplica**. Es la
única parte del sistema que lo necesita.

### Casos que se manejan

| Situación | Comportamiento |
| --- | --- |
| Repositorio limpio | `changes` vacío, sin archivos de parche |
| HEAD desprendido | `branch: null`, `is_detached: true` |
| Repositorio sin commits | `head_commit: null`, `has_commits: false` |
| Archivos sin seguimiento | Se registra la ruta, **no** el contenido |
| Nombres con espacios o acentos | Preservados literalmente |
| Fallo de Git | `CheckpointError`; **no se anexa ningún evento** |

---

## 4. Lo que no se guarda

**El contenido de los archivos sin seguimiento de Git.** Solo su ruta.

`git diff` no los ve, y copiarlos al checkpoint significaría duplicar tamaño
arbitrario dentro del directorio de la tarea, incluidos `node_modules` o un
`target/` recién construido si el `.gitignore` no está afinado.

Consecuencia, y hay que tenerla presente: **un relevo continúa en el mismo
worktree**, y por eso no hace falta copiarlos: el agente entrante los encuentra
donde estaban. Llevar trabajo sin seguimiento a otra máquina o a otro checkout
sigue sin estar soportado.

El manifiesto lo dice explícitamente y la CLI lo avisa cuando hay archivos sin
seguimiento:

```text
Untracked file contents are not captured. Continue in the same workspace,
or recreate them.
```

---

## 5. Orden de escritura

```text
1. pedir la contribución al agente      ← si falla, no hay checkpoint
2. capturar la evidencia de Git         ← si falla, no hay checkpoint
3. escribir working.patch y staged.patch
4. escribir checkpoint.yaml (reemplazo atómico)
5. anexar CHECKPOINT_CREATED            ← solo ahora existe el checkpoint
6. reproyectar y guardar state.yaml
```

El evento va **el último**, y solo cuando el manifiesto y sus parches están a
salvo en disco. Un `CHECKPOINT_CREATED` apuntando a un directorio inexistente
corrompería cualquier relevo posterior.

Las revisiones de plan invierten ese orden por necesidad —el evento referencia el
digest del artefacto, así que el artefacto va primero— y por eso compensan
borrándolo si el evento no se puede escribir
([ADR-0010](adr/0010-immutable-plan-revisions.md)).

---

## 6. `verification`

Vacío todavía: no hay nada que ejecute la suite. La fase 4 añadió que un plan
**nombre** los checks que prueban cada asignación —y valida que existan en
`.flowmarshal/verification.yaml`—, pero no ejecuta ninguno: eso llega en la fase
7. La forma se fija ahora para que el formato de checkpoint no cambie cuando
empiece a rellenarse:

```yaml
verification:
  results:
    - name: backend-tests
      passed: false
      exit_code: 1
      duration_seconds: 84.2
      detail: 2 tests failed
```
