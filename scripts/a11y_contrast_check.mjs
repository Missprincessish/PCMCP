#!/usr/bin/env node
/**
 * Automated WCAG 2.2 Level AA color-contrast gate for the PCMCP Analytics Dashboard.
 *
 * Serves `ui_src/dist` locally, opens all 8 audited views in headless Chromium via
 * Playwright, runs axe-core (`wcag2a`, `wcag2aa`, `wcag21a`, `wcag21aa`, `wcag22aa`),
 * and exits non-zero if any `color-contrast` violation is detected.
 *
 * Usage:
 *   node scripts/a11y_contrast_check.mjs [--dist ui_src/dist] [--screenshots-dir /tmp/a11y-screens]
 */
import http from 'node:http'
import fs from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = path.resolve(__dirname, '..')

function parseArgs(argv) {
  const opts = {
    distDir: path.join(REPO_ROOT, 'ui_src', 'dist'),
    screenshotsDir: null,
  }
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === '--dist' && argv[i + 1]) {
      opts.distDir = path.resolve(argv[++i])
    } else if (argv[i] === '--screenshots-dir' && argv[i + 1]) {
      opts.screenshotsDir = path.resolve(argv[++i])
    }
  }
  return opts
}

function loadDeps() {
  const searchBases = [
    process.cwd(),
    REPO_ROOT,
    path.join(REPO_ROOT, 'ui_src'),
    ...(process.env.NODE_PATH ? process.env.NODE_PATH.split(path.delimiter).filter(Boolean) : []),
  ]
  const tryResolve = (pkg) => {
    for (const base of searchBases) {
      try {
        const req = createRequire(path.join(base, 'package.json'))
        return req.resolve(pkg)
      } catch {}
    }
    return null
  }

  const pwPath = tryResolve('playwright') || tryResolve('playwright-core')
  const axePath = tryResolve('axe-core')
  if (!pwPath || !axePath) {
    console.error(
      'Missing playwright/playwright-core or axe-core. Install them (e.g. via NODE_PATH=/tmp/a11y-runner/node_modules) before running.',
    )
    process.exit(2)
  }
  const req = createRequire(import.meta.url)
  const { chromium } = req(pwPath)
  return { chromium, axePath }
}

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.json': 'application/json; charset=utf-8',
  '.txt': 'text/plain; charset=utf-8',
  '.ico': 'image/x-icon',
}

function startStaticServer(distDir) {
  return new Promise((resolve, reject) => {
    if (!fs.existsSync(path.join(distDir, 'index.html'))) {
      reject(new Error(`Built dashboard not found at ${distDir}/index.html. Run 'pnpm build' in ui_src first.`))
      return
    }
    const server = http.createServer((req, res) => {
      const urlPath = decodeURIComponent((req.url || '/').split('?')[0])
      let filePath = path.join(distDir, urlPath === '/' ? 'index.html' : urlPath)
      if (!filePath.startsWith(distDir) || !fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
        filePath = path.join(distDir, 'index.html')
      }
      const ext = path.extname(filePath).toLowerCase()
      res.writeHead(200, { 'Content-Type': MIME[ext] || 'application/octet-stream' })
      fs.createReadStream(filePath).pipe(res)
    })
    server.on('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address()
      resolve({ server, url: `http://127.0.0.1:${port}` })
    })
  })
}

async function launchBrowser(chromium) {
  const launchOpts = {
    headless: true,
    args: ['--no-sandbox', '--disable-setuid-sandbox'],
  }
  if (process.env.PLAYWRIGHT_CHROME_PATH) {
    launchOpts.executablePath = process.env.PLAYWRIGHT_CHROME_PATH
  }
  try {
    return await chromium.launch(launchOpts)
  } catch (err) {
    if (!launchOpts.executablePath && fs.existsSync('/usr/bin/google-chrome')) {
      return await chromium.launch({ ...launchOpts, executablePath: '/usr/bin/google-chrome' })
    }
    throw err
  }
}

const VIEWS = [
  {
    id: '01-overview',
    name: 'Overview',
    navigate: async () => {},
  },
  {
    id: '02-add-connection',
    name: 'Add Connection',
    navigate: async (page) => {
      await page.locator('.pro-sidebar nav button', { hasText: 'Add Connection' }).click()
    },
  },
  {
    id: '03-privacy-permissions',
    name: 'Privacy & Permissions',
    navigate: async (page) => {
      await page.locator('.pro-sidebar nav button', { hasText: 'Privacy & Permissions' }).click()
    },
  },
  {
    id: '04-settings',
    name: 'Settings',
    navigate: async (page) => {
      await page.locator('.pro-sidebar nav button', { hasText: 'Settings' }).click()
    },
  },
  {
    id: '05-custom-dashboards',
    name: 'Custom Dashboards',
    navigate: async (page) => {
      await page.locator('.pro-sidebar nav button', { hasText: 'Custom Dashboards' }).click()
    },
  },
  {
    id: '06-system-health-detail',
    name: 'System Health Detail',
    navigate: async (page) => {
      await page.locator('.pro-sidebar nav button', { hasText: 'System Health' }).click()
    },
  },
  {
    id: '07-sidequest-world-map',
    name: 'SideQuest World Map',
    navigate: async (page) => {
      await page.locator('.mode-switch button', { hasText: 'SideQuest' }).click()
      await page.locator('.game-shell').waitFor({ state: 'visible', timeout: 5000 })
      await page.locator('.game-sidebar nav button', { hasText: 'World Map' }).click()
      await page.locator('.world-screen').waitFor({ state: 'visible', timeout: 5000 })
    },
  },
  {
    id: '08-sidequest-boss-battles',
    name: 'SideQuest Boss Battles',
    navigate: async (page) => {
      await page.locator('.game-sidebar nav button', { hasText: 'Boss Battles' }).click()
    },
  },
]

async function main() {
  const opts = parseArgs(process.argv.slice(2))
  const { chromium, axePath } = loadDeps()
  const { server, url } = await startStaticServer(opts.distDir)

  if (opts.screenshotsDir) {
    fs.mkdirSync(opts.screenshotsDir, { recursive: true })
  }

  let browser
  let totalContrastViolations = 0
  const summary = []

  try {
    browser = await launchBrowser(chromium)
    const context = await browser.newContext({ viewport: { width: 1280, height: 800 } })
    const page = await context.newPage()

    // Stub any local PCMCP daemon calls so offline mode renders deterministically without hanging
    await page.route('http://127.0.0.1:*/v1/**', (route) => route.abort('connectionrefused'))
    await page.route('http://localhost:*/v1/**', (route) => route.abort('connectionrefused'))

    await page.goto(url, { waitUntil: 'networkidle' })
    await page.locator('.pro-shell').waitFor({ state: 'visible', timeout: 10000 })
    await page.addScriptTag({ path: axePath })

    for (const view of VIEWS) {
      await view.navigate(page)
      await page.waitForTimeout(350)

      if (opts.screenshotsDir) {
        await page.screenshot({ path: path.join(opts.screenshotsDir, `${view.id}.png`), fullPage: false })
      }

      const results = await page.evaluate(async () => {
        return await window.axe.run(document, {
          runOnly: {
            type: 'tag',
            values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'],
          },
        })
      })

      const contrastViolations = results.violations.filter((v) => v.id === 'color-contrast')
      const failingNodes = contrastViolations.flatMap((v) => v.nodes)
      totalContrastViolations += failingNodes.length

      summary.push({
        view: view.name,
        failingNodes: failingNodes.length,
        incompleteContrast: results.incomplete
          .filter((i) => i.id === 'color-contrast')
          .reduce((acc, i) => acc + i.nodes.length, 0),
      })

      const status = failingNodes.length === 0 ? 'PASS' : 'FAIL'
      console.log(`[${status}] ${view.name}: ${failingNodes.length} color-contrast violation(s)`)
      for (const node of failingNodes) {
        const target = node.target.join(' ')
        const msg = node.failureSummary?.replace(/\s+/g, ' ').trim() || ''
        console.log(`  - ${target}: ${msg}`)
      }
    }

    console.log('\nSummary:', JSON.stringify({ totalContrastViolations, views: summary }, null, 2))
  } finally {
    if (browser) await browser.close()
    server.close()
  }

  if (totalContrastViolations > 0) {
    console.error(`\nContrast gate FAILED with ${totalContrastViolations} total color-contrast violation(s).`)
    process.exit(1)
  }
  console.log('\nContrast gate PASSED: 0 color-contrast violations across all 8 views.')
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
