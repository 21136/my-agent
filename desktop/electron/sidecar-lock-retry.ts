/** Probe only; Python remains the sole authority on acquiring the session lock. */
export function holderAlive(pid: number): boolean {
  try { process.kill(pid, 0); return true; }
  catch (error) { return (error as NodeJS.ErrnoException).code !== 'ESRCH'; }
}

export async function waitForLockRelease(pid: number, isAlive: (pid: number) => boolean,
  delay: (ms: number) => Promise<void>, cancelled: () => boolean): Promise<boolean> {
  if (!Number.isSafeInteger(pid) || pid <= 0 || pid > 0x7fffffff) return false;
  for (let attempt = 0; attempt <= 8; attempt++) {
    if (cancelled()) return false;
    if (!isAlive(pid)) return true;
    if (attempt < 8) await delay(500);
  }
  return false;
}
