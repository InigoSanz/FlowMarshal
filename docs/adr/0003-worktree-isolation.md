# ADR-0003 — Aislamiento mediante Git worktrees

- **Estado**: aceptada (implementación en la fase 3)
- **Fecha**: 2026-08-06
- **Fase**: decidida en la 1, implementada en la 3

## Contexto

FlowMarshal ejecutará varios agentes simultáneamente sobre el mismo repositorio.
Cada agente escribe archivos, ejecuta builds y hace commits.

Si dos agentes comparten un mismo checkout ocurre, con certeza:

- sobrescritura mutua de archivos;
- un `git checkout` de un agente cambiando el suelo bajo los pies del otro;
- índices corrompidos por operaciones concurrentes;
- diffs y checkpoints que no reflejan el trabajo de un único agente;
- resultados de test que no se pueden atribuir a nadie.

Además, el usuario tiene su propio checkout abierto en su editor. FlowMarshal
**no debe tocarlo** durante ejecuciones paralelas.

## Alternativas consideradas

**Un solo checkout, agentes en secuencia** — Elimina el problema pero también el
producto: la ejecución paralela es una capacidad central.

**Clonar el repositorio por agente** — Aísla, pero duplica el historial por
cada agente (costoso en repositorios grandes), obliga a sincronizar ramas entre
clones e introduce remotes intermedios que complican la integración.

**Copiar el directorio de trabajo** — Rápido de implementar, desastroso en la
práctica: sin metadatos de Git no hay diff, ni commit, ni checkpoint fiable, que
es justamente la fuente de verdad de FlowMarshal.

**Contenedores Docker por agente** — Aislamiento excelente, pero convierte
Docker en requisito de ejecución, algo excluido explícitamente. Además los
agentes están autenticados en el equipo del usuario, no dentro de un contenedor.

## Decisión

**Un Git worktree y una rama por asignación.**

```text
flowmarshal/<task-id>/claude
flowmarshal/<task-id>/codex
flowmarshal/<task-id>/cursor
flowmarshal/<task-id>/antigravity
flowmarshal/<task-id>/integration
```

Los worktrees viven **fuera** del repositorio principal:

```text
%LOCALAPPDATA%\FlowMarshal\worktrees\<task-id>\<agente>\
```

Motivo de la ubicación externa: un worktree dentro del repositorio aparecería
en el `git status` del usuario, sería recorrido por los builds y por las
herramientas del editor, y podría acabar indexado o commiteado por accidente.

Cada asignación recibe: su rama, su worktree, su directorio de ejecución, su log
y su asignación de archivos.

### Reglas de seguridad para el borrado

El borrado de worktrees es la operación más destructiva del producto. Por eso:

- Solo se admiten rutas **dentro** del área gestionada
  (`%LOCALAPPDATA%\FlowMarshal\worktrees`). Cualquier otra se rechaza.
- La ruta se resuelve y se valida **antes** de cualquier borrado, no después.
- Se usa `git worktree remove`, no un borrado de directorio, para que Git
  mantenga sus metadatos coherentes.
- El caso negativo (ruta fuera del área) tendrá prueba explícita.

## Consecuencias

**Positivas**

- Un objeto `.git` compartido: no se duplica el historial.
- Cada agente tiene un diff limpio y atribuible, que es la base del checkpoint
  y del relevo.
- El checkout del usuario permanece intacto.
- La integración es un merge normal entre ramas locales.
- Un agente puede fallar sin arrastrar a los demás.

**Negativas**

- Espacio en disco: un directorio de trabajo por agente. Aceptable frente a
  clonar el historial completo.
- Los builds no comparten caché entre worktrees (`node_modules`, `~/.m2` local,
  `target/`). Puede hacer más lentas las verificaciones paralelas.
- Rutas más largas: `%LOCALAPPDATA%\FlowMarshal\worktrees\<task>\<agente>\` más la
  profundidad del proyecto puede acercarse al límite de 260 caracteres de
  Windows. Hay que decidir la política de rutas largas en la fase 3.
- Los worktrees huérfanos requieren limpieza; `git worktree prune` debe formar
  parte del mantenimiento.

**Neutras**

- Los agentes ven una ruta de trabajo distinta de la habitual del usuario. Las
  instrucciones que se les entregan deben ser explícitas al respecto.
