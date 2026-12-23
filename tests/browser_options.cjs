const engine = process.env.BARKAD_BROWSER_ENGINE || 'chromium';
const supportedEngines = ['chromium', 'firefox', 'webkit'];

if (!supportedEngines.includes(engine)) {
  throw new Error(`BARKAD_BROWSER_ENGINE must be one of: ${supportedEngines.join(', ')}`);
}

const playwright = require(process.env.BARKAD_PLAYWRIGHT || 'playwright');

function launchBrowser() {
  return playwright[engine].launch({ executablePath: process.env.BARKAD_BROWSER_PATH });
}

function newPage(browser, { isMobile, ...options }) {
  // Playwright Firefox uses the requested viewport and touch support without mobile emulation.
  if (engine === 'firefox') return browser.newPage(options);
  return browser.newPage({ ...options, isMobile });
}

module.exports = { launchBrowser, newPage };
