# ADR-0008 — Git worktrees como frontera de aislamiento

- **Estado**: aceptada
- **Fecha**: 2026-08-06
- **Fase**: 3
- **Relación**: implementa y **refina** [ADR-0003](0003-worktree-isolation.md)

## Contexto

[ADR-0003](0003-worktree-isolation.md) decidió, en la fase 1, que el aislamiento
entre agentes se haría con Git worktrees. Esta ADR es la que lo construye, y
corrige dos detalles que aquella dio por buenos sin implementarlos.

Lo que la fase 3 tenía que resolver de verdad:

- crear worktrees sin tocar el checkout del usuario;
- que dos líneas de trabajo nunca compartan directorio modificable;
- que un worktree parta siempre del mismo commit, aunque `main` avance;
- que la ruta quepa en Windows;
- que retirar un worktree no pueda destruir trabajo por accidente;
- que la discrepancia entre lo que FlowMarshal cree y lo que Git tiene sea
  detectable.

## Decisiones

### 1. Git es la autoridad sobre la existencia

Tres fuentes describen un workspace y pueden discrepar:

| Fuente | Autoridad sobre |
| --- | --- |
| `events.jsonl` | La **intención**: qué pidió FlowMarshal y cuándo |
| `workspaces/<id>.yaml` | Una **copia legible**, auxiliar |
| `git worktree list` | La **existencia real** del worktree |

FlowMarshal nunca afirma que un worktree existe porque aparezca en
`state.yaml`. Tras crear uno se le pregunta a Git —ruta, rama y HEAD— y solo
entonces se anexa `WORKSPACE_PREPARED`. `workspace list` muestra las dos
columnas, `Recorded` y `Git`, precisamente porque pueden no coincidir.

Se analiza `git worktree list --porcelain -z`, nunca la salida tabulada. Con
`-z` las rutas con espacios y acentos llegan literales. Si un git antiguo no
acepta `-z`, se reintenta con `--porcelain` a secas.

### 2. Una rama por workspace, derivada solo de identificadores

Formato, centralizado en `BranchNamePolicy`:

```text
flowmarshal/<task-id>/<workspace-id>
flowmarshal/<task-id>/integration
```

El **título de la tarea nunca entra en el nombre de la rama**. Un título puede
llevar espacios, acentos, dos puntos, una barra o el nombre de un cliente: nada
de eso pertenece a un ref, y parte de ello no pertenece a un historial
compartido. Como los identificadores ya están restringidos a `[0-9A-Z-]`, el
nombre resultante es seguro por construcción.

El prefijo `flowmarshal/` responde "¿esta rama es nuestra?" sin consultar un
registro, que es lo que permite negarse a borrar cualquier rama ajena.

La política valida además longitud, nombres de dispositivo reservados de
Windows (`con`, `nul`, `com1`…) y sufijos `.lock`, porque un ref suelto acaba
siendo un componente de ruta. **Git tiene la última palabra**: se ejecuta
`git check-ref-format --branch` y la política solo añade restricciones encima,
nunca las relaja.

### 3. Los worktrees parten del `base_commit` registrado

No de donde apunte la rama base ahora.

Una tarea creada la semana pasada debe seguir partiendo de donde empezó, aunque
`main` haya avanzado veinte commits desde entonces. La rama base es información
descriptiva; **el commit base es el origen reproducible**.

Si ese commit ya no existe —tras un reset o un force-push— la preparación se
niega con un mensaje que lo dice. No se ramifica desde otro sitio en silencio.

### 4. Rutas cortas, con hash de repositorio

```text
%LOCALAPPDATA%\FlowMarshal\w\<repo-fingerprint>\<task-short>\<workspace-short>
```

Por ejemplo:

```text
C:\Users\<usuario>\AppData\Local\FlowMarshal\w\9c1c7b431fc2\20260806-kh2pe2h2\j5p4v136
```

**Esto sustituye** la ruta que proponía el ADR-0003
(`worktrees\<task-completo>\<agente>`): era demasiado larga. Windows limita la
mayoría de rutas a 260 caracteres y los archivos del proyecto se anidan por
debajo, así que cada carácter aquí es uno menos para `node_modules` o para un
paquete Java profundo. De ahí `w` en vez de `worktrees`, y de ahí que los
prefijos constantes `FM-` y `WS-` se recorten.

El **fingerprint** son 12 caracteres hexadecimales de SHA-256 sobre la ruta
canónica del repositorio, plegada a minúsculas porque en Windows `C:\Repos\app`
y `c:\repos\app` son el mismo directorio. Se usa un hash y no la ruta para que
el directorio no herede su longitud ni la exponga.

Antes de crear nada se comprueba la longitud prevista contra
`workspace.path_warning_threshold` (200 por defecto, 60 de margen). **No se
presupone que `LongPathsEnabled` esté activo.** La raíz es configurable con
`workspace.root`, porque en una máquina con proyectos muy anidados mover los
worktrees a `D:\w` puede ser la diferencia entre funcionar y no.

### 5. Lista blanca antes de cualquier operación destructiva

Detalle completo en [`../worktree-safety.md`](../worktree-safety.md). Lo
esencial: **FlowMarshal nunca ejecuta un borrado recursivo sobre una ruta que le
han dado**. Delega en `git worktree remove`, que valida por su cuenta que la
ruta es realmente uno de sus worktrees.

La comprobación previa resuelve la ruta canónicamente, exige que esté
estrictamente dentro de la raíz administrada, compara sin distinguir mayúsculas
en Windows, y rechaza symlinks, junctions y demás reparse points en cualquier
componente del camino. Un junction no lo detecta `Path.is_symlink()`, así que se
leen los atributos del archivo.

### 6. Eliminación conservadora por defecto

| Acción | Por defecto | Opción explícita |
| --- | --- | --- |
| Worktree con cambios sin confirmar | Se rechaza | `--force` |
| Rama | Se conserva | `--delete-branch` |
| Historial y checkpoints | Se conservan siempre | — |

`--force` y `--delete-branch` son **opciones separadas**: aceptar perder cambios
locales y borrar una rama son decisiones distintas.

El borrado de rama usa `git branch --delete`, nunca `--force`. Git se niega a
eliminar una rama cuyos commits no estén integrados en ningún sitio, y esa
negativa es una función, no un estorbo: la retirada del worktree ya ha
funcionado, así que se informa de que la rama se conservó y por qué.

Guardas adicionales antes de borrar una rama: debe estar en el namespace de
FlowMarshal, no puede ser `main`/`master`/`trunk`/`develop`, ni la rama base de
la tarea, ni estar en uso por otro worktree, ni pertenecer a otro workspace vivo.

### 7. Compensación, y ningún éxito parcial

Crear un worktree cambia **Git antes que el event store**, porque no se puede
registrar algo que todavía no existe. Si Git crea el worktree pero falla el
`WORKSPACE_PREPARED`:

1. se retira el worktree;
2. se borra la rama que esa misma operación creó (nunca una preexistente: la
   preparación se niega a empezar si la rama ya existe);
3. si algo de eso falla, se lanza `WorkspaceCompensationError` con ruta, rama,
   repositorio y **los comandos manuales exactos**.

Un workspace huérfano se anuncia, no se esconde.

### 8. Reconciliación que detecta pero casi nunca repara

`--check` no modifica nada y sale con código distinto de cero si hay
divergencia, para que sirva desde un script.

`--repair` solo hace lo que no puede perder nada: reescribir una copia de
metadatos desde el log, marcar un workspace como `MISSING`, y podar entradas que
Git ya considera prunables (metadatos de un directorio que ya no existe).

**No puede** borrar directorios desconocidos, eliminar ramas, descartar cambios
ni elegir entre dos workspaces ambiguos. Eso necesita una persona.

## Consecuencias

**Positivas**

- Dos agentes trabajan a la vez sin verse.
- El checkout del usuario nunca se modifica.
- Un worktree es reproducible: mismo commit base, siempre.
- Retirar un workspace no pierde commits.
- La divergencia entre Git y FlowMarshal es visible y accionable.

**Negativas**

- Un directorio de trabajo por workspace ocupa disco. Aceptable frente a clonar
  el historial.
- Los builds no comparten caché entre worktrees (`node_modules`, `target/`).
- Las rutas siguen siendo el punto débil en Windows pese al acortamiento.
- Un worktree movido a mano con `git worktree move` requiere intervención: la
  reconciliación lo detecta pero no lo reasigna sola.

**Neutras**

- El contrato `GitClient` crece bastante. Sigue siendo la única puerta hacia
  Git: ningún servicio, comando ni repositorio ejecuta `git` por su cuenta
  ([ADR-0002](0002-use-native-git.md)).
