# Native approval device persistence

`approval-mode-remember.ts` stores only an `auto`/`full` approval grant in Electron `safeStorage` ciphertext under the active app's `userData`. It refuses persistence unless Windows OS-backed encryption is available. The sealed record is stored at an identity-digest-specific filename and bound to the canonical sidecar root, its data directory, normal-workbench profile, and user-data path; development candidates, adopted/fixed/test hosts, and one-click child processes do not receive the native checkbox or restoration.

The native confirmation checkbox is opt-in and unchecked by default. Full approval confirmation names the potentially destructive/network/key/project-boundary effects and says the duration is until returning to manual approval. Native changes are serialized. Switching modes first attempts to remove any old sealed grant; manual mode still calls the authenticated sidecar to revoke in-process approval even if file cleanup fails, then reports cleanup failure. Restart restoration happens before sidecar-ready is announced, using the authenticated sidecar control client; it requires the saved backend preference to match the sealed grant while the effective mode is still manual, and verifies the backend acknowledgement. A readable same-identity mismatch is revoked rather than overwritten. Reads reject symlinks and are capped at 16 KiB. Renderer messages never expose raw filesystem errors. The legacy editable JSON preference is not a grant.

Electron `safeStorage` protects the file with OS-backed encryption, not against arbitrary compromise by another process running as the same OS user (including a terminal with equivalent user access).

## Focused checks

From the sandbox desktop directory:

```powershell
node --test tests/approval-mode-remember-native.test.mjs
.\node_modules\.bin\tsc.cmd -p tsconfig.node.json --noEmit
```

Real two-launch check (isolated): build/launch only `F:\my-agent-main\.worktrees\sandbox\desktop` with its normal workbench root, set `auto` or `full`, check **记住此设备**, confirm actual backend mode and checkbox success; quit that sandbox process cleanly; launch the same sandbox app/root again and verify the sidecar ready transition completes only after backend acknowledgement and the UI reports the actual restored mode. Repeat with checkbox unchecked, a different sandbox root/profile, and `manual` reset; each must remain manual after relaunch. Do not use the stable desktop or production sidecar for this check. No user desktop was launched as part of implementation.
