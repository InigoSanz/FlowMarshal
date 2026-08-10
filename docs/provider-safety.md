# Seguridad frente a los proveedores

Qué hace FlowMarshal para no empeorar la seguridad de las herramientas que
coordina, y qué **no** puede hacer.

Decisión de fondo: [ADR-0016](adr/0016-safe-headless-provider-policy.md).

---

## 1. La regla

**FlowMarshal nunca pasa un flag cuyo propósito sea desactivar las
comprobaciones de permisos o el sandbox de un proveedor.**

```text
--dangerously-skip-permissions
--allow-dangerously-skip-permissions
--dangerously-bypass-approvals-and-sandbox
--dangerously-bypass-hook-trust
--danger-full-access      --sandbox danger-full-access
--yolo   --force   --no-sandbox   --auto-approve-all
--permission-mode bypassPermissions
```

Esos flags existen por una razón legítima: entornos aislados por otra cosa, donde
la protección la pone el entorno. La máquina del usuario no es ese entorno: ahí
están su repositorio, sus credenciales y su cuenta autenticada.

No es configurable. Un ajuste `allow_dangerous_flags: true` sería la misma
decisión tomada por defecto la primera vez que algo no funcione.

### Cómo se hace cumplir

- Los constructores de invocación no los generan.
- `assert_no_forbidden_flags` revisa cada argv antes de que llegue al SO.
- Un test recorre los proveedores cuya ayuda **sí** documenta un bypass y
  comprueba que la invocación construida no lo contiene.

Llegar a esa aserción sería un bug de FlowMarshal, no una situación de usuario:
por eso es una aserción y no un error de dominio.

---

## 2. Qué pasa cuando un CLI solo puede escribir así

Se le asigna `READ_ONLY_HEADLESS` o `INTERACTIVE_REQUIRED`: **no implementa**
hasta la fase 6. Lo que sí pueda hacer entretanto —planificar, responder— no lo
concede el nivel, lo decide la sonda: si observó también la capacidad `planning`,
podrá ser coordinador de un plan; si no, tampoco eso.

Cuando el nivel se rebaja por esta política, la matriz explica por qué:

```text
  <agente>: the CLI's non-interactive write mode works by approving every command
            rather than by confining writes to the workspace; FlowMarshal will
            not enable it
```

Y si el CLI **no está instalado**, no hay nada que rebajar: sale `UNAVAILABLE` y
en esa máquina no ejecuta, no planifica y no revisa.

No hace falta que los cuatro proveedores sean ejecutables. Es preferible un hueco
en la tabla a desarmar una herramienta para rellenarlo.

---

## 3. Las capas, y cuál protege de verdad

| Capa | Qué es | Qué garantiza |
| --- | --- | --- |
| **Worktree por asignación** | Aislamiento real ([ADR-0008](adr/0008-git-worktrees-as-isolation-boundary.md)) | El agente no toca el checkout del usuario |
| **Modo acotado del proveedor** | `acceptEdits`, `workspace-write` | Sus escrituras quedan dentro del directorio de trabajo |
| **Comprobación de alcance** | Revisión posterior | Informa de lo que se salió de lo declarado |
| **Aceptación humana** | Una persona mira | Nada se da por terminado sin revisión |

Conviene no confundirlas. **La comprobación de alcance no es contención**: no
revierte, no borra y no impide nada mientras el agente trabaja. Es lo que se mira
después.

---

## 4. Comprobación de alcance

Los `path_claims` que la fase 4 dejó declarar pasan a ser verificables. Tras cada
ejecución se comparan los ficheros cambiados con lo que la asignación reclamó:

| Resultado | Significa | ¿Bloquea aceptar? |
| --- | --- | --- |
| `EXPECTED_CHANGE` | Dentro de un ámbito propio (`OWNER`) | No |
| `SHARED_CHANGE` | Dentro de un ámbito `SHARED` | No |
| `READ_ONLY_VIOLATION` | Modificó algo declarado como solo lectura | **Sí** |
| `OUT_OF_SCOPE_CHANGE` | Fuera de todo lo reclamado | **Sí** |
| `OVERLAP_UNCERTAIN` | La asignación no declaró nada, no se puede concluir | No |

Además se detectan **commits que el agente hizo por su cuenta**. FlowMarshal es
dueño del ciclo de vida de la rama, así que un commit que no pidió se informa y
**no se toca**: el trabajo que hay dentro es real.

```text
Scope (3 changed path(s))
  EXPECTED_CHANGE: 2
  OUT_OF_SCOPE_CHANGE: 1
  ! infra/deploy.yaml - no claim of this assignment covers the path

The agent created 1 commit(s):
  1682f22 wire up the endpoint
  FlowMarshal owns the branch lifecycle and did not ask for these. They were
  left exactly as they are.
```

Aceptar requiere entonces `--accept-scope-warnings`, que es una confirmación
explícita de que alguien lo miró.

---

## 5. Qué se le pide al agente

El prompt es el mismo para todos los proveedores, y prohíbe explícitamente:

```text
git commit · git push · git merge · git rebase · git branch -D · git worktree
desplegar · tocar otro worktree o repositorio
leer o exfiltrar credenciales, tokens o .env
esquivar límites de uso o cambiar de cuenta
dar por terminada la asignación afirmándolo
```

Y le dice, con esas palabras, que no se fíe de ningún resumen sin mirar el
workspace. Un prompt no es un mecanismo de seguridad —es una instrucción a un
modelo—, pero sí fija lo que se espera, y lo que la comprobación posterior mira.

---

## 6. Datos que FlowMarshal no toca

- **No lee** `~/.claude`, `~/.codex`, `~/.cursor` ni bases de datos internas de
  ningún proveedor.
- **No escribe** en ellas ni copia su configuración.
- **No serializa ni registra** el entorno del proceso. Los agentes lo heredan
  para encontrar su autenticación; FlowMarshal solo añade variables explícitas y
  mínimas, y nunca guarda valores.
- **No intenta averiguar** cuánta cuota queda por métodos no soportados. Lo que
  sabe de una cuota es lo que el CLI imprimió.
- Los identificadores de sesión solo se recogen de la salida del propio CLI.

---

## 7. Límites, dichos en voz alta

**La redacción no detecta secretos arbitrarios.** Atrapa formas conocidas
(prefijos de clave, cabeceras `Bearer`, valores de flags tipo `--token`). Una
contraseña que parece prosa pasará. Se puede ampliar por configuración, y sigue
sin ser una garantía.

**El prompt no es una barrera.** Un agente puede ignorarlo. Lo que impide daño
fuera del worktree es el worktree y el modo acotado del proveedor.

**La comprobación de alcance es posterior.** Detecta, no previene.

**El lease protege a FlowMarshal de FlowMarshal.** Un editor que escriba en
`events.jsonl` no lo impide nada.

**Los `path_claims` no son un sandbox de sistema de ficheros**, y presentarlos
como tal daría una falsa sensación de seguridad.
