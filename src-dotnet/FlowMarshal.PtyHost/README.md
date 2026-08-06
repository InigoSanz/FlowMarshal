# FlowMarshal.PtyHost

> **Vacío a propósito.** Este componente se implementa en la **fase 6**.

Host de pseudoconsola en .NET que permitirá a FlowMarshal ejecutar sesiones
interactivas de `claude`, `codex`, `agent` y `agy` sobre **Windows ConPTY**.

## Estado actual

No hay código. Este directorio contiene únicamente documentación.

- Contrato y protocolo: [`../../docs/pty-host.md`](../../docs/pty-host.md)
- Decisión y alternativas: [`../../docs/adr/0005-dotnet-conpty-host.md`](../../docs/adr/0005-dotnet-conpty-host.md)

## Relación con el build de Python

Ninguna, y así debe seguir.

- `uv sync`, `uv run pytest`, `uv run ruff check .` y `uv run mypy src` **no**
  requieren el SDK de .NET.
- Ruff tiene este directorio en `extend-exclude`.
- Cuando exista el proyecto .NET, se compilará por separado y se distribuirá
  como binario auxiliar. Su ruta se configura en `pty.host_path`.

## Resumen del contrato

| Aspecto | Decisión |
| --- | --- |
| Tecnología | .NET, `CreatePseudoConsole` (Windows 10 1809+) |
| Transporte | Named pipe local `\\.\pipe\flowmarshal-pty-<session-id>` |
| Framing | 1 byte de tipo + 4 bytes de longitud LE + carga |
| Canales | Datos de terminal (bytes opacos) y control (JSON UTF-8), separados |
| Versionado | Negociado en `hello`/`ready`; incompatible ⇒ error explícito |
| Comandos | Listas de argumentos, nunca cadenas |
| Alcance | Solo terminal. Sin Git, sin tareas, sin secretos, sin persistencia |
| Pruebas | Con un programa de consola falso, sin agentes reales |

## Cuando llegue la fase 6

Estructura prevista:

```text
src-dotnet/FlowMarshal.PtyHost/
├── FlowMarshal.PtyHost.csproj
├── Program.cs
├── ConPty/            envoltura de CreatePseudoConsole
├── Protocol/          framing y mensajes
└── Session/           ciclo de vida y terminacion del arbol
```

Compilación prevista:

```powershell
dotnet build src-dotnet\FlowMarshal.PtyHost -c Release
```

Y a continuación, en `%USERPROFILE%\.flowmarshal\config.yaml`:

```yaml
pty:
  enabled: true
  host_path: "C:\\ruta\\a\\FlowMarshal.PtyHost.exe"
```

`flowmarshal doctor` pasará entonces de `NOT INSTALLED` a `OK`.
