# Windows app interface

The host calls `Session` in [bridge.py](../lsw/bridge.py). It uses the same local Windows account and FreeRDP client for desktop and RemoteApp views. Each connection may reconnect the one interactive Windows session. The manager serializes changes and guest requests with an advisory lock on the private state directory. The lock ends when Windows acknowledges a launch. It does not last for the application's lifetime.

## Exchange

Windows setup copies [lsw.ps1](../lsw/oem/lsw.ps1) into `C:\OEM`. FreeRDP receives arguments, including the generated password, through standard input and uses trust on first use for the RDP certificate. The desktop is a normal RDP session. Each RemoteApp connection starts the PowerShell helper with a fixed verb, a fresh 32-character hexadecimal request ID and an optional hexadecimal argument.

| Call | Windows action | Successful result |
| --- | --- | --- |
| `scan()` | Enumerate the Windows shell's AppsFolder and derive IDs from its entries | An app ID to display name mapping, cached on the host |
| `launch(app_id)` | Resolve the 16-character ID against the current app list and ask Windows to open that item | The shell accepted the request |
| `install(path, digest)` | Copy the staged EXE to the Windows account's local LSW folder, verify its SHA-256 and start it | The process started. The installer can still ask questions, fail or be cancelled. |

The Linux folder chosen in settings appears as `\\tsclient\Linux`. Only RemoteApp connections also share the private exchange directory as `\\tsclient\LSW`. The helper writes JSON to a temporary file and renames it to the request ID with a `.json` extension. The host accepts a regular file of up to 1 MiB and checks the reply shape and app IDs. A successful response has boolean `ok` set to true. Failures supply a bounded message. An unanswered request times out after two minutes plus a copy allowance for installers.

## Trust and recovery

An EXE is read for the confirmation prompt, hashed again while staging and verified in Windows before launch. Windows keeps its local copy under `%LOCALAPPDATA%\LSW`. The host removes the staged copy. The hash does not authenticate a publisher, sandbox a Windows application or protect shared files from a compromised guest. The redirected drive allows the guest to respond and a guest can misreport its own state.

For an app that did not start, inspect the private `freerdp.log`, refresh the catalog and try the full desktop. The manager lets you open that desktop after app discovery fails. If the guest helper is missing, verify `C:\OEM\lsw.ps1` in the setup console. The OEM payload is copied during first installation. Updating the Linux package does not replace scripts in an existing Windows guest.
