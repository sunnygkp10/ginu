// Component tests (*.test.tsx) get jest-dom's DOM matchers (toBeInTheDocument,
// etc.) for free; pure-function *.test.ts files never import this and are
// unaffected.
import '@testing-library/jest-dom/vitest';

// @testing-library/react's auto-cleanup only self-registers when it finds a
// Jest-shaped global `afterEach` — this project doesn't turn on vitest's
// `test.globals`, so without this line each test's DOM leaks into the next.
import { afterEach } from 'vitest';
import { cleanup } from '@testing-library/react';
afterEach(cleanup);

// main.tsx installs the one keydown dispatcher; component tests that press keys need it too.
import { installDispatcher } from './keys/dispatch';
installDispatcher();
