// Run after npm run build to check the published files without executing React.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const asset = name => readFileSync(new URL("../dist/" + name, import.meta.url), "utf8");
const html = asset("index.html");

test("the homepage has one canonical URL and matching social metadata", () => {
  assert.equal(html.match(/rel="canonical"/g)?.length, 1);
  assert.ok(html.includes('rel="canonical" href="https://cgc.codes/"'));
  assert.ok(html.includes('property="og:url" content="https://cgc.codes/"'));
  const title = html.match(/<title>([^<]+)<\/title>/)[1];
  const description = html.match(/name="description" content="([^"]+)"/)[1];
  for (const prefix of ["og", "twitter"]) {
    assert.ok(html.includes(`"${prefix}:title" content="${title}"`));
    assert.ok(html.includes(`"${prefix}:description" content="${description}"`));
  }
});

test("the sitemap advertises the public homepage and is discoverable", () => {
  assert.ok(asset("robots.txt").includes("Sitemap: https://cgc.codes/sitemap.xml"));
  assert.deepEqual(asset("sitemap.xml").match(/<loc>.*?<\/loc>/g), ["<loc>https://cgc.codes/</loc>"]);
});

test("the initial document contains useful text and navigation", () => {
  assert.ok(html.includes("<h1>CodeGraphContext</h1>"));
  assert.ok(html.includes("pip install codegraphcontext"));
  assert.ok(html.includes('href="https://codegraphcontext.github.io/"'));
  assert.ok(html.includes('href="https://github.com/CodeGraphContext/CodeGraphContext"'));
});
