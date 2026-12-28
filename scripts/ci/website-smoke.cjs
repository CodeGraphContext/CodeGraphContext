// Run against a local production preview without making third-party requests.
const { chromium } = require("playwright");

async function smoke() {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({
      viewport: { width: 375, height: 812 },
      reducedMotion: "reduce",
    });
    await page.route("**/*", route => {
      const url = new URL(route.request().url());
      return url.origin === "http://127.0.0.1:4173" ? route.continue() : route.abort();
    });
    const button = name => page.getByRole("button", { name, exact: true });
    await page.goto("http://127.0.0.1:4173/");
    await button("Open menu").click();
    await page.getByRole("link", { name: "Installation", exact: true }).first().waitFor();
    await button("Close menu").click();
    await page.goto("http://127.0.0.1:4173/explore");
    await button("ZIP").click();
    await page.getByLabel("Upload ZIP file").waitFor({ state: "attached" });
    await button("CGC Bundle").click();
    await page.getByLabel("Upload CGC bundle").waitFor({ state: "attached" });
  } finally {
    await browser.close();
  }
}

smoke().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
