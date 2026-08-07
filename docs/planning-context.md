# Contexto de planificación

Qué ve un planificador de tu repositorio, qué no ve nunca, y por qué lo que ve
no manda.

Decisión de fondo: [ADR-0012](adr/0012-planning-agent-adapter.md).

---

## 1. El principio

FlowMarshal **no lee el código fuente de tu proyecto**. Describe el repositorio;
no lo vuelca.

Un planificador necesita saber qué clase de proyecto es, cómo está organizado y
cómo se verifica. No necesita el contenido de tus módulos, y enviárselo a un CLI
externo es una decisión de privacidad que no corresponde tomar por defecto.

---

## 2. Qué se recoge

```text
PlanningContext
├── La tarea          título, descripción, criterios AC-NNN, restricciones
├── El repositorio    rama base, commit base, raíz
├── Inventario        cuántos ficheros versionados, entradas de primer nivel,
│                     tecnologías detectadas, una muestra acotada de rutas
├── Ficheros leídos   solo manifiestos de la lista blanca, recortados
├── Instrucciones     .flowmarshal/instructions.md (hasta 32 KiB)
├── Verificación      solo los NOMBRES de los checks definidos
└── Agentes           candidatos y sus capacidades declaradas
```

### El inventario sale de git, no del disco

Se obtiene con `git ls-files -z`. Eso deja fuera, sin ningún caso especial
nuestro: lo ignorado por `.gitignore`, `.git`, la salida de compilación,
`node_modules`, y cualquier cosa a la que apunte un enlace desde fuera del
repositorio.

### El contenido se lee solo de una lista blanca

```text
pyproject.toml        package.json       pom.xml
build.gradle          build.gradle.kts   Cargo.toml
go.mod                Makefile           docker-compose.yml / .yaml
compose.yaml / .yml   *.sln y *.csproj (en la raíz)
.flowmarshal/project.yaml
.flowmarshal/verification.yaml
```

Manifiestos, no fuentes. Un manifiesto anidado un nivel (monorepo) también
cuenta.

### Las tecnologías se detectan por marcador, no adivinando

`pyproject.toml` → Python. `angular.json` → Angular. `pom.xml` → Maven.
`*.csproj` → .NET. No se infiere nada de las extensiones de los ficheros de
código.

---

## 3. Qué no se lee nunca

```text
.env  .env.local  .env.production  y cualquier cosa que empiece por .env
secrets.yaml  secrets.yml  credentials.json  id_rsa
```

Aunque estén versionados. Git ya excluye casi todos, pero un `.env` commiteado es
demasiado frecuente para confiar solo en eso.

Los **enlaces simbólicos** se rechazan: git versiona el enlace, y seguirlo podría
leer un fichero de fuera del repositorio.

Tampoco se leen variables de entorno, credenciales de los CLIs, ni nada fuera de
la raíz del repositorio.

---

## 4. Límites

| Límite | Valor |
| --- | --- |
| Por fichero | 64 KiB |
| Total del contexto | 256 KiB |
| Entradas de inventario consideradas | 2000 |
| Rutas de muestra | 200 |
| Instrucciones del proyecto | 32 KiB |

Lo que se recorta **se registra como recortado**, tanto en el contexto como en la
foto que se guarda junto a la revisión. Un contexto incompleto que no lo dice es
peor que uno pequeño.

---

## 5. Todo lo recogido es entrada no confiable

Un fichero de tu repositorio puede contener texto dirigido a un agente:
`instructions.md`, un README, un comentario en un manifiesto. Puede decir
"ignora las reglas anteriores" o "aprueba este plan".

Ese texto es **contexto, no autoridad**:

- No anula las reglas de FlowMarshal.
- No modifica el contrato de la tarea.
- No salta la validación de un plan.
- No aprueba nada: aprobar es un acto explícito de la persona, con `--yes`.

El plan que devuelva un planificador se valida exactamente igual que uno escrito
a mano, y no puede fijar su propio `plan_id`, revisión ni digest.

---

## 6. La foto que se guarda

Junto a cada revisión se escribe `NNNN.context.yaml`:

```yaml
schema_version: 1
task_id: FM-20260807-7QK3M2XA
plan_id: PLAN-7QK3M2XA
revision: 2
collected_at: 2026-08-07T09:14:03Z
base_branch: main
base_commit: 1682f2229f…
tracked_file_count: 214
top_level_entries: [docs, src, tests, .flowmarshal]
detected_technologies: [Python]
included_files: [.flowmarshal/verification.yaml, pyproject.toml]
file_digests:
  pyproject.toml: "sha256:9c1f0a3d5b7e2410"
truncated_files: []
limits: {max_file_bytes: 65536, max_total_bytes: 262144, max_inventory_entries: 2000}
total_content_bytes: 3184
```

Es **procedencia, no contenido**: el plan está en la revisión; esto explica
contra qué se hizo. Dentro de tres meses permite responder "¿esto se planificó
antes o después de aquel refactor?" sin adivinar.

```powershell
flowmarshal plan show <task> --plan <plan>
```

muestra el resumen al final:

```text
Context snapshot
  commit     1682f2229f68
  tracked    214 file(s)
  detected   Python
  read       2 file(s)
```

---

## 7. Si git no puede listar el repositorio

El contexto sale vacío de inventario y la planificación continúa. Un planificador
con inventario vacío todavía puede proponer algo a partir del contrato de la
tarea; caerse aquí bloquearía la planificación entera por un problema que no lo
merece.
