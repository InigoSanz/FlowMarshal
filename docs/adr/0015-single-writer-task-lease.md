# ADR-0015 — Un solo escritor por tarea, garantizado por el sistema operativo

- **Estado**: aceptada
- **Fecha**: 2026-08-07
- **Fase**: 5

## Contexto

[ADR-0006](0006-event-log-and-state-projection.md) garantizó un único escritor
**dentro de un proceso**: un `asyncio.Lock` por tarea, y lo dijo con todas las
letras —no había protección entre procesos, y no se afirmaba que la hubiera—.

Era defendible mientras cada comando duraba un segundo. La ventana para que dos
FlowMarshal escribieran a la vez existía, pero había que provocarla a propósito.

`flowmarshal run` la abre de par en par. Mantiene una tarea abierta durante
minutos mientras los agentes trabajan, y durante ese rato el usuario **va** a
abrir otra terminal: para mirar `status`, para leer `logs`, para ver qué está
haciendo. Eso está bien. Lo que no puede pasar es que ejecute un segundo comando
que escriba: dos procesos anexando al mismo `events.jsonl` intercalarían números
de secuencia y corromperían el historial que todo lo demás reconstruye.

## Decisiones

### 1. Un *lease* por tarea, tomado por los comandos que mutan

```text
tasks/<task-id>/task.lock
```

`run`, `task accept-assignment`, `task continue-assignment` y
`execution reconcile --repair` lo toman mientras trabajan. Los comandos de solo
lectura —`status`, `logs`, `task show`, `execution list`, `plan show`, y
`run --dry-run`— **no lo tocan**, porque no mutan nada y bloquearlos sería
bloquear justo lo que el usuario necesita mientras espera.

### 2. La autoridad es el lock del sistema operativo, no el fichero

`msvcrt.locking` en Windows, `fcntl.flock` en el resto, tras una única
abstracción. La propiedad que importa es que **el núcleo lo libera cuando el
proceso muere**: un `task.lock` que sobrevive a un corte de luz no bloquea a
nadie, porque el siguiente escritor lo adquiere sin más.

Un diseño basado en "si el fichero existe, está ocupado" habría necesitado
timeouts, comprobaciones de PID y una heurística para decidir cuándo un lock es
viejo. Todas esas heurísticas se equivocan alguna vez, y equivocarse aquí
significa dos escritores.

### 3. El contenido del fichero es metadatos, y es opcional

`pid`, `command`, `started_at`. Sirve para una sola cosa: que el mensaje de
error diga *quién* tiene la tarea.

```text
Task FM-20260807-A1B2C3D4 is currently controlled by FlowMarshal process 12345
(flowmarshal run FM-..., started 2026-08-07T09:14:03Z).
Read-only commands ('status', 'logs', 'task show', 'execution list') are still
available.
```

Si el fichero está corrupto o no se puede leer, el lease sigue funcionando: se
pierde el nombre del culpable, no la garantía.

### 4. El byte que se bloquea no es el byte que se lee

Detalle de Windows que costó un fallo real: `msvcrt.locking` bloquea una
*región*, y una región bloqueada **no se puede ni leer** desde otro proceso.
Bloquear el byte 0 dejaba los metadatos ilegibles justo mientras alguien los
necesitaba. El lock se toma en un desplazamiento muy por detrás del contenido
(`1 << 30`), de modo que los metadatos quedan legibles y la exclusión intacta.

### 5. No hay demonio

El lease dura lo que dura el comando. No hay un servicio en segundo plano, ni un
registro central de tareas activas, ni nada que haya que arrancar. Cuando la
fase 6 traiga sesiones interactivas de larga duración habrá que revisarlo; hasta
entonces, un fichero y una llamada al núcleo son todo el mecanismo.

## Alternativas consideradas

**Un fichero centinela con PID y comprobación de vida** — Portátil y fácil de
leer. Descartada: el PID se reutiliza, así que "el proceso 12345 existe" no
significa "mi FlowMarshal sigue vivo", y actuar sobre esa suposición lleva a
matar un proceso ajeno o a bloquear una tarea para siempre.

**Un lock global para todo FlowMarshal** — Trivial. Descartada: dos tareas
distintas no tienen ninguna razón para esperarse, y la fase 5 existe
precisamente para hacer cosas en paralelo.

**Una base de datos con transacciones** — Resolvería esto y más. Descartada por
la misma razón que en la fase 2: SQLite convierte un historial legible con
`type` en un fichero binario que hay que consultar con una herramienta.

## Consecuencias

**Positivas**

- Dos escritores simultáneos sobre una tarea son imposibles, no improbables.
- Los lectores nunca se bloquean, que es el caso frecuente.
- Un crash no deja nada que limpiar: el núcleo lo hace.
- El mensaje de error explica la situación en vez de fallar sin más.

**Negativas**

- Código específico por plataforma, aunque sean seis líneas por rama.
- Sobre sistemas de ficheros de red los bloqueos son notoriamente poco fiables;
  la raíz de datos es local por defecto, y así debe quedarse.
- Es *cooperativo*: protege a FlowMarshal de FlowMarshal. Un editor que abra
  `events.jsonl` y escriba dentro no lo impide nada.

**Neutras**

- La garantía de un solo escritor dentro del proceso (ADR-0006) sigue ahí; el
  lease la extiende, no la sustituye.
