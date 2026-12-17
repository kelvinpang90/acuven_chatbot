import { defineConfig } from '@playwright/test'

// Page tests (docs/product/DESIGN_BROWSER_ACCEPTANCE.md, B-7): the built pages in
// a real browser, with every backend answer made up by the test. Run
// `npm run build` first, then `npm run test:pages`.
const PORT = 4173
const ORIGIN = `http://127.0.0.1:${PORT}`

export default defineConfig({
  testDir: 'tests',
  fullyParallel: true,
  // `test.only` left in by mistake would quietly skip everything else.
  forbidOnly: !!process.env.CI,
  // No retries: nothing here depends on a network, so a flaky test is a bug.
  retries: 0,
  reporter: process.env.CI ? [['list'], ['github']] : 'list',
  use: {
    baseURL: ORIGIN,
    // The Chrome already on the machine, the CI runner's included, rather than
    // one downloaded for each run.
    channel: 'chrome',
    // Wide enough for the console's three panes.
    viewport: { width: 1440, height: 900 },
    // One would answer requests before the fake backend sees them.
    serviceWorkers: 'block',
  },
  webServer: {
    command: `npm run preview -- --host 127.0.0.1 --port ${PORT} --strictPort`,
    url: ORIGIN,
    // Never a server somebody left running: it may be serving an older build.
    reuseExistingServer: false,
  },
})
