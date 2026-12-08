import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

// Parse declarations only. Importing the Python session would load voice engines.
// Resolved from this file, not the working directory: the app's help sync imports
// the guide from Ginu-web.
const script = fileURLToPath(new URL('../../scripts/guide-reference.py', import.meta.url))
export const reference = JSON.parse(execFileSync('python3', [script], {encoding:'utf8'}))

// Diagnostic, display-tuning and capture commands exist for development and
// support; they are not part of working with Ginu and the guide does not teach them.
const developerCommands = new Set(['verbose', 'diagnostics', 'recording', 'dump', 'ui', 'show', 'hide', 'remeasure'])
reference.commands = reference.commands.filter(command => !developerCommands.has(command.name))
reference.shortcuts = reference.shortcuts.filter(([, action]) => !['verbosity', 'reset display'].includes(action))
