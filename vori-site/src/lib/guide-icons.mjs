// Visual identity belongs to presentation, keeping editorial content independent.
const topics = {
  quickstart: 'audio-lines', conversation: 'message-circle', attention: 'shield-check',
  scratchpad: 'scan-text', commands: 'terminal', tasks: 'list-checks', agents: 'blocks',
  work: 'layers', memory: 'brain', shell: 'terminal', extensions: 'git-branch',
  settings: 'settings', phone: 'smartphone', troubleshooting: 'circle-help', reference: 'book-open',
}
export const guideIcon = slug => topics[slug] || 'book-open'
export const groupIcon = id => ({ 'everyday-work': 'layers', 'extend-connect': 'git-branch', 'help-reference': 'circle-help' }[id] || 'book-open')
