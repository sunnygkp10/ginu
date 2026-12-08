import { execSync } from 'node:child_process';

/** Short git SHA for the current HEAD, or '' when not inside a checkout.
 *  Falls back to VORI_GIT_COMMIT: a CI source pulled from an S3 zip (no
 *  `.git`, e.g. the Windows CodeBuild job) has no other way to know it. */
export function gitCommit(): string {
  try {
    return execSync('git rev-parse --short HEAD', { stdio: ['ignore', 'pipe', 'ignore'] })
      .toString().trim();
  } catch {
    return process.env.VORI_GIT_COMMIT ?? '';
  }
}
