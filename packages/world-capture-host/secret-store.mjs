import { execFile } from 'node:child_process';
import { createHash, randomBytes, randomUUID } from 'node:crypto';
import { access } from 'node:fs/promises';
import { join } from 'node:path';

// Exact targets from MANAGED-COMPONENT-PROPOSAL.md. Tests use testNames with their own suffix, never the product names.
export const productionNames = Object.freeze({ service: 'com.example.world.capture.oauth.v1', target: 'example-org/WorldCapture/OAuth/v1' });
export const testNames = Object.freeze({ service: 'com.example.world.capture.oauth.test', target: 'example-org/WorldCaptureTest/OAuth/v1' });

const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const sha256 = value => createHash('sha256').update(value, 'utf8').digest('hex');
export const normalizedIssuer = issuer => new URL(issuer).href.replace(/\/$/, '');

// I:S:P:C:D — issuer and client digests, read-back scope/principal UUIDs and the public device UUID.
export function secretTarget({ issuer, scope_id, principal_id, client_id, device_id }, names = productionNames) {
  if (![scope_id, principal_id, device_id].every(value => uuid.test(value)) || typeof client_id !== 'string' || !client_id) {
    throw new TypeError('A stored login needs its issuer, scope, principal, client and device.');
  }
  const parts = [sha256(normalizedIssuer(issuer)), scope_id, principal_id, sha256(client_id), device_id];
  return { service: names.service, account: parts.join(':'), target: `${names.target}/${parts.join('/')}` };
}

export function osSecretStore(names = productionNames) {
  if (process.platform === 'darwin') return keychain(names);
  if (process.platform === 'win32') return credentialManager(names);
  return { available: async () => false, probe: unsupported, write: unsupported, read: unsupported, remove: unsupported };
}
const unsupported = async () => { throw new Error('No supported OS secret store on this platform.'); };

// macOS: generic password in the user's login keychain, written in-process by the host's own binary.
function keychain(names) {
  const keyring = () => import('@napi-rs/keyring');
  const entry = async binding => {
    const { AsyncEntry } = await keyring();
    const { service, account } = secretTarget(binding, names);
    return new AsyncEntry(service, account);
  };
  return {
    available: async () => { try { await keyring(); return true; } catch { return false; } },
    // A throwaway item under a separate probe service: write, read back, delete.
    probe: async () => {
      const { AsyncEntry } = await keyring();
      const probe = new AsyncEntry(`${names.service}.probe`, randomUUID());
      const value = randomBytes(16).toString('hex');
      try {
        await probe.setPassword(value);
        if (await probe.getPassword() !== value) throw new Error('The keychain did not return the probe value.');
      } finally { await probe.deletePassword().catch(() => {}); }
      return true;
    },
    write: async (binding, token) => (await entry(binding)).setPassword(token),
    read: async binding => (await entry(binding)).getPassword(),
    remove: async binding => (await entry(binding)).deletePassword(),
  };
}

// Windows: CredWriteW/CredReadW/CredDeleteW with CRED_TYPE_GENERIC and CRED_PERSIST_LOCAL_MACHINE. Every secret is
// read from and written to the console inside the compiled class, so no PowerShell cmdlet, pipeline or transcript
// ever holds it. stdin lines: operation, target, [base64 secret]; stdout: one answer line.
const bridge = `
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class WorldCaptureCredential {
  [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
  public struct CREDENTIAL {
    public int Flags; public int Type; public IntPtr TargetName; public IntPtr Comment; public uint LastWrittenLow; public uint LastWrittenHigh;
    public int CredentialBlobSize; public IntPtr CredentialBlob; public int Persist; public int AttributeCount;
    public IntPtr Attributes; public IntPtr TargetAlias; public IntPtr UserName;
  }
  [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern bool CredWriteW(ref CREDENTIAL credential, int flags);
  [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern bool CredReadW(string target, int type, int flags, out IntPtr credential);
  [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern bool CredDeleteW(string target, int type, int flags);
  [DllImport("advapi32.dll")]
  static extern void CredFree(IntPtr buffer);
  const int Generic = 1, LocalMachine = 2, NotFound = 1168;
  static void Write(string target, byte[] secret) {
    var credential = new CREDENTIAL { Type = Generic, Persist = LocalMachine, CredentialBlobSize = secret.Length };
    credential.TargetName = Marshal.StringToHGlobalUni(target);
    credential.UserName = Marshal.StringToHGlobalUni("world-local-capture");
    credential.CredentialBlob = Marshal.AllocHGlobal(secret.Length);
    try {
      Marshal.Copy(secret, 0, credential.CredentialBlob, secret.Length);
      if (!CredWriteW(ref credential, 0)) throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
    } finally {
      Marshal.Copy(new byte[secret.Length], 0, credential.CredentialBlob, secret.Length);
      Marshal.FreeHGlobal(credential.CredentialBlob);
      Marshal.FreeHGlobal(credential.TargetName);
      Marshal.FreeHGlobal(credential.UserName);
    }
  }
  static string Read(string target) {
    IntPtr pointer;
    if (!CredReadW(target, Generic, 0, out pointer)) {
      int error = Marshal.GetLastWin32Error();
      if (error == NotFound) return "absent";
      throw new System.ComponentModel.Win32Exception(error);
    }
    try {
      var credential = (CREDENTIAL)Marshal.PtrToStructure(pointer, typeof(CREDENTIAL));
      if (credential.Type != Generic || credential.Persist != LocalMachine) return "foreign";
      var secret = new byte[credential.CredentialBlobSize];
      Marshal.Copy(credential.CredentialBlob, secret, 0, secret.Length);
      try { return "found " + Convert.ToBase64String(secret); } finally { Array.Clear(secret, 0, secret.Length); }
    } finally { CredFree(pointer); }
  }
  static string Delete(string target) {
    if (CredDeleteW(target, Generic, 0)) return "deleted";
    int error = Marshal.GetLastWin32Error();
    if (error == NotFound) return "absent";
    throw new System.ComponentModel.Win32Exception(error);
  }
  public static void Run() {
    string operation = Console.In.ReadLine(), target = Console.In.ReadLine();
    string answer;
    if (operation == "probe") answer = "ok";
    else if (operation == "write") {
      byte[] secret = Convert.FromBase64String(Console.In.ReadLine());
      try { Write(target, secret); } finally { Array.Clear(secret, 0, secret.Length); }
      answer = "ok";
    }
    else if (operation == "read") answer = Read(target);
    else if (operation == "delete") answer = Delete(target);
    else throw new ArgumentException("Unsupported request.");
    Console.Out.WriteLine(answer);
    Console.Out.Flush();
  }
}
'@
[WorldCaptureCredential]::Run()
`;
// Exported so audit tests can recognise the bridge's own PowerShell processes; it contains no secret.
export const encodedBridge = Buffer.from(bridge, 'utf16le').toString('base64');

function credentialManager(names) {
  const powershell = join(process.env.SystemRoot ?? 'C:\\Windows', 'System32/WindowsPowerShell/v1.0/powershell.exe');
  const call = (...lines) => new Promise((resolve, reject) => {
    const child = execFile(powershell, ['-NoLogo', '-NoProfile', '-NonInteractive', '-EncodedCommand', encodedBridge],
      { windowsHide: true, timeout: 60000, maxBuffer: 1 << 20 }, (error, stdout) => {
        // PowerShell diagnostics are discarded; the bridge never writes the request back.
        if (error) { reject(new Error('The Windows credential store request failed.')); return; }
        resolve(stdout.trim().split(/\r?\n/).at(-1));
      });
    child.stdin.end(lines.join('\n') + '\n');
  });
  const target = binding => secretTarget(binding, names).target;
  return {
    available: async () => { try { await access(powershell); return true; } catch { return false; } },
    // Compiles the bridge without touching any credential.
    probe: async () => {
      if (await call('probe', '-') !== 'ok') throw new Error('The Windows credential store bridge is unavailable.');
      return true;
    },
    write: async (binding, token) => {
      if (await call('write', target(binding), Buffer.from(token, 'utf8').toString('base64')) !== 'ok') {
        throw new Error('The Windows credential store did not confirm the write.');
      }
    },
    read: async binding => {
      const answer = await call('read', target(binding));
      if (answer === 'absent') return null;
      if (!answer?.startsWith('found ')) throw new Error('The stored credential is not this component\'s local generic credential.');
      return Buffer.from(answer.slice(6), 'base64').toString('utf8');
    },
    remove: async binding => {
      const answer = await call('delete', target(binding));
      if (!['deleted', 'absent'].includes(answer)) throw new Error('The Windows credential store did not confirm the deletion.');
      return answer === 'deleted';
    },
  };
}
