// Runs before every test file (vite.config.ts `setupFiles`). Tests share workers
// (`isolate: false`), so reset per-test global state here instead of in each file.
import 'fake-indexeddb/auto';
import { IDBFactory } from 'fake-indexeddb';
import { afterEach, beforeEach, vi } from 'vitest';

beforeEach(() => {
  // A brand-new, empty in-memory IndexedDB for every test.
  globalThis.indexedDB = new IDBFactory();
});

afterEach(() => {
  vi.useRealTimers();
});
