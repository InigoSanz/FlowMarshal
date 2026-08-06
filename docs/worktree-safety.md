# Seguridad al retirar worktrees

Retirar un worktree es la operación más destructiva de FlowMarshal. Este
documento describe exactamente qué la protege.

Decisión de fondo:
[ADR-0008](adr/0008-git-worktrees-as-isolation-boundary.md).

---

## 1. La regla que gobierna todo

> **FlowMarshal nunca ejecuta un borrado recursivo sobre una ruta que le han
> dado.**

No hay ninguna llamada a `shutil.rmtree` sobre una ruta de workspace en el
código de producción. El borrado lo hace `git worktree remove`, que valida por su
cuenta que la ruta es realmente uno de sus worktrees y limpia además sus propios
archivos administrativos.

Todo lo demás en este documento es defensa en profundidad **por delante** de esa
llamada.

---

## 2. La lista blanca

`WorkspacePathPolicy.ensure_managed()` corre antes que cualquier otra cosa. Una
ruta debe superar todas estas comprobaciones:

| Comprobación | Rechaza |
| --- | --- |
| No vacía | `""`, `"   "` |
| Resolución canónica | Cualquier forma de escribir la ruta se normaliza primero |
| Dentro de la raíz administrada | Cualquier cosa fuera de `workspace.root` |
| Descendiente **estricto** | La propia raíz administrada |
| Comparación insensible a mayúsculas en Windows | `C:\W\x` frente a `c:\w\x` |
| Sin reparse points en el camino | Symlinks, junctions, puntos de montaje |

Además, antes de retirar:

| Comprobación | Rechaza |
| --- | --- |
| No es el checkout principal | La ruta del repositorio del usuario |
| No es el worktree principal de Git | Lo que `git worktree list` da como primero |
| Git lo reconoce | Si no, se poda el metadato en vez de borrar a ciegas |
| Coincide con el workspace registrado | Una ruta que no es la que el log dice |

### Por qué se resuelve la ruta primero

`Path.resolve()` sigue enlaces y colapsa `..`. Después de resolver, una ruta que
se escapaba de la raíz **falla la comprobación de contención**, sin importar cómo
estuviera escrita:

```text
<root>\..\..\otro-sitio        → resuelve fuera de <root>  → rechazada
<root>\a\..\b                  → resuelve dentro           → aceptada
```

### Por qué los junctions necesitan un chequeo aparte

`Path.is_symlink()` **no** informa de un directory junction en Windows, y un
junction dentro de la raíz administrada es exactamente cómo una ruta aparentemente
interna puede apuntar a otro sitio. Por eso se leen los atributos del archivo:

```python
info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
```

Se comprueba cada componente del camino desde la raíz hasta el destino, no solo
el último.

---

## 3. Cambios sin confirmar

Por defecto, un worktree con entradas en `git status` se **rechaza**:

```text
Workspace WS-J5P4V136 has 3 uncommitted change(s) in <path>.
Removing it would discard them. Commit them, or pass --force to accept the loss.
```

`--force` acepta la pérdida explícitamente, y el evento `WORKSPACE_REMOVED`
registra `forced: true` junto con cuántos cambios había. La salida lo dice:

```text
--force discarded 3 uncommitted change(s)
```

`--force` **no** salta la lista blanca ni las comprobaciones de propiedad. Solo
cambia una cosa: la tolerancia a perder trabajo local.

---

## 4. Ramas

Las ramas **se conservan** al retirar un workspace. Liberar un directorio y tirar
commits son cosas distintas, así que son opciones distintas.

`--delete-branch` solo procede si todas estas condiciones se cumplen:

1. la rama está en el namespace `flowmarshal/` — si no, no la creamos nosotros;
2. no es `main`, `master`, `trunk`, `develop` ni `HEAD`;
3. no es la rama base de la tarea;
4. ningún worktree la tiene checkouteada;
5. ningún otro workspace vivo la usa;
6. el usuario la pidió expresamente.

El borrado usa `git branch --delete`, **nunca** `--force`. Git se niega a
eliminar una rama cuyos commits no estén integrados en ningún sitio, y esa
negativa es una función: el worktree ya se retiró correctamente, así que se
informa de que la rama se conservó y por qué, sin fallar la operación.

```text
Removed workspace WS-594D035E
  branch kept: 'git branch --delete flowmarshal/...' failed: the branch is not fully merged
```

La eliminación forzada de ramas **no está implementada** en esta fase, a
propósito.

---

## 5. Compensación

Crear un worktree cambia Git **antes** que el event store, porque no se puede
registrar algo que aún no existe. Si Git crea el worktree y luego falla el
registro:

```text
1. git worktree remove --force <path>
2. git branch --delete <branch>        (la creó esta misma operación)
3. si algo falla → WorkspaceCompensationError
```

El paso 2 solo borra la rama que **esta operación** creó: la preparación se
niega a empezar si la rama ya existía, así que nunca puede tocar una preexistente.

Cuando la compensación falla, el error trae todo lo necesario para terminar a
mano:

```text
A worktree was created but could not be recorded, and the automatic rollback failed.
  cause          event store is on fire
  rollback       could not remove the worktree: ...
  repository     C:\Users\...\pedidos api
  worktree path  C:\Users\...\w\9c1c7b43\20260806-kh2pe2h2\j5p4v136
  branch         flowmarshal/fm-20260806-kh2pe2h2/ws-j5p4v136
Finish by hand from the repository:
  git worktree remove --force "C:\Users\..."
  git branch --delete flowmarshal/...
Then run 'flowmarshal workspace reconcile <task-id> --check'.
```

**No se declara un éxito parcial y no se oculta un workspace huérfano.**

---

## 6. Qué puede y qué no puede `--repair`

| Puede | No puede |
| --- | --- |
| Reescribir una copia de metadatos desde el event log | Borrar directorios desconocidos |
| Marcar un workspace como `MISSING` | Eliminar ramas |
| Podar entradas que Git ya considera prunables | Descartar cambios |
| | Reasignar workspaces ambiguos |

Podar solo elimina el registro interno de Git de un directorio **que ya no
existe**. No puede tocar un worktree presente.

Cuando algo necesita una persona, el informe lo dice en lugar de adivinar:

```text
2 divergence(s) need a human decision. --repair never deletes directories or
branches, discards changes, or picks between two candidate workspaces.
```

---

## 7. El checkout principal

FlowMarshal **nunca** modifica el checkout del usuario. Está comprobado en tres
sitios:

- los agentes se lanzan con `cwd` igual al worktree, nunca al repositorio;
- los checkpoints capturan evidencia desde el worktree;
- la retirada rechaza explícitamente la ruta del repositorio y el worktree
  principal que Git reporta.

Hay tests de integración que, tras un ciclo completo, verifican que
`git status --porcelain` en el checkout principal sigue vacío y que la rama sigue
siendo la que era.

---

## 8. Límites conocidos

- **Sin seguridad entre procesos.** Dos FlowMarshal actuando sobre la misma tarea
  a la vez pueden pisarse. Los locks son por tarea y dentro de un proceso
  ([ADR-0006](adr/0006-event-log-and-state-projection.md)).
- **Rutas largas.** Se comprueba la longitud prevista, pero un proyecto muy
  anidado puede seguir chocando con MAX_PATH al construir. Ajusta
  `workspace.root`.
- **`git worktree move`.** Mover un worktree a mano se detecta como
  `PATH_MISMATCH` y requiere intervención: reasignarlo automáticamente sería
  adivinar.
- **Reparse points dentro de la raíz.** Se rechazan siempre, incluso los que
  apuntan a un destino interno, porque pueden reapuntarse después.
