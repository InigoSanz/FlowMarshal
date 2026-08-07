# Propiedad de rutas

Cómo FlowMarshal decide si dos asignaciones acabarían editando los mismos
ficheros, y por qué prefiere decir "no lo sé" antes que arriesgarse.

Forma parte de la validación de un plan
([`planning-lifecycle.md`](planning-lifecycle.md)).

---

## 1. El problema

Dos agentes en paralelo sobre el mismo directorio son dos agentes que van a
pisarse. FlowMarshal los aísla en worktrees distintos
([ADR-0008](adr/0008-git-worktrees-as-isolation-boundary.md)), así que no se
corrompen entre sí mientras trabajan — pero el conflicto reaparece entero al
integrar, y para entonces ya se ha gastado el trabajo de los dos.

Por eso un plan declara **qué ámbito reclama cada asignación**, y la validación
lo comprueba antes de aprobar.

---

## 2. Declarar un ámbito

```yaml
path_claims:
  - pattern: src/api/**
    mode: OWNER
  - pattern: docs/api.md
    mode: READ_ONLY
    note: Lo consulta para respetar el contrato publicado
```

| Modo | Significa |
| --- | --- |
| `OWNER` | Responsabilidad principal. **Dos asignaciones no pueden ser dueñas de ámbitos que se solapan** |
| `SHARED` | Varias pueden modificarlo. Permitido, pero señalado como riesgo |
| `READ_ONLY` | Lo necesita como referencia; no debe escribir ahí |

---

## 3. Sintaxis de un patrón

Deliberadamente pequeña:

| Patrón | Qué casa |
| --- | --- |
| `docs/guide.md` | Exactamente ese fichero |
| `backend/*` | Los hijos directos de `backend` |
| `backend/**` | Todo lo que cuelgue de `backend`, recursivamente |
| `src/*/tests` | Un segmento cualquiera en medio |

Los patrones son **relativos al repositorio** y usan `/` como separador, en
cualquier plataforma. Las barras invertidas se convierten en vez de rechazarse:
un plan escrito en Windows las va a traer, y negarse sería pedantería.

Se rechaza un patrón que:

- esté vacío o no nombre nada,
- sea absoluto (`/etc/passwd`) o tenga letra de unidad (`C:/Windows`),
- escape del repositorio con `..`,
- apunte a `.git` o `.flowmarshal`,
- contenga un NUL,
- pase de 240 caracteres.

---

## 4. Tres respuestas, no dos

Un solucionador general de intersección de globs es lo bastante sutil como para
equivocarse sin que nadie lo note. Y una respuesta equivocada aquí significa o
bien bloquear un plan válido, o bien dejar pasar dos agentes que van a pelearse
por los mismos ficheros.

Así que el análisis es **conservador** y tiene tres salidas:

| Resultado | Significa |
| --- | --- |
| `NONE` | Se puede demostrar que no casan el mismo fichero |
| `CERTAIN` | Se puede demostrar que sí |
| `UNCERTAIN` | Los comodines son demasiado enrevesados para decidirlo |

**`UNCERTAIN` nunca se trata como independiente.** Se informa como aviso, con los
dos patrones delante, y quien decide es la persona.

### Cómo se decide

1. Patrones idénticos → `CERTAIN`.
2. Prefijos literales que divergen (`src/api/**` vs `src/web/**`) → `NONE`,
   pasen lo que pasen los comodines más abajo.
3. Ambos "simples" (una ruta literal, o un prefijo literal más `**`):
   - dos rutas literales distintas → `NONE`;
   - un subárbol que contiene al otro ámbito → `CERTAIN`.
4. Cualquier otra cosa → `UNCERTAIN`.

### Ejemplos

```text
src/api/**        vs  src/api/**            CERTAIN   idénticos
src/api/**        vs  src/api/orders.py     CERTAIN   el fichero está dentro
src/**            vs  src/web/app.ts        CERTAIN   el subárbol lo engloba
src/api/**        vs  src/web/**            NONE      árboles distintos
docs/guide.md     vs  docs/reference.md     NONE      ficheros distintos
src/*/handlers/*.py vs src/api/**/*.py      UNCERTAIN comodín en medio
src/*             vs  src/api/orders.py     UNCERTAIN "*" podría ser un directorio
```

---

## 5. Qué produce cada combinación

| Situación | Solapamiento | Severidad | Código |
| --- | --- | --- | --- |
| `OWNER` + `OWNER` | `CERTAIN` | **ERROR** | `PATH_OWNER_CONFLICT` |
| Dos que escriben (`OWNER`/`SHARED`) | `CERTAIN` | WARNING | `PATH_SHARED_SCOPE` |
| Dos que escriben | `UNCERTAIN` | WARNING | `PATH_OVERLAP_UNCERTAIN` |
| Uno escribe, otro lee | `CERTAIN` | INFO | `PATH_WRITE_OVER_READ_ONLY` |
| Una asignación sin ámbitos, habiendo varias | — | WARNING | `NO_PATH_CLAIMS` |

Un ERROR de propiedad **no es anulable**. Un flag capaz de aprobar dos dueños del
mismo directorio convertiría toda esta comprobación en decoración.

Los avisos sí se aceptan a mano:

```powershell
flowmarshal plan approve <task> --plan <plan> --revision 2 --yes --accept-warnings
```

---

## 6. Ámbitos independientes y reparto

La coherencia del plan usa lo mismo: se cuentan los ámbitos `OWNER` que
demostrablemente no se tocan. Si hay más asignaciones de implementación que
ámbitos independientes, se avisa
(`MORE_IMPLEMENTERS_THAN_INDEPENDENT_SCOPES`): tres agentes sobre dos ámbitos no
es paralelismo, es cola.

---

## 7. Lo que esto **no** es

- **No es un permiso.** En la fase 4 nada impide físicamente que un agente
  escriba fuera de su ámbito; la declaración sirve para validar el plan y para
  redactar el briefing. El aislamiento real lo da el worktree.
- **No sustituye a la integración.** Que dos ámbitos no se solapen no garantiza
  que las ramas fusionen limpias: pueden chocar por semántica, no por ficheros.
- **No adivina.** Si el patrón es ambiguo, lo dice.
