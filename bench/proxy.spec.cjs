// Run from a Playwright project with the two DEV_TEST_* origins set to unused loopback ports.
const { test, expect } = require('../playwright/adapter.cjs');
const http = require('node:http');
const api = process.env.DEV_TEST_API_URL, front = process.env.DEV_TEST_BASE_URL;

test('preserves the logical API target and publishes headers before a gated body', async ({ page }) => {
  let release, seen;
  const server = http.createServer((req, res) => {
    res.setHeader('access-control-allow-origin', front);
    res.setHeader('access-control-allow-credentials', 'true');
    if (req.method === 'OPTIONS') {
      res.setHeader('access-control-allow-headers', 'x-logical-target');
      return res.writeHead(204).end();
    }
    seen = [req.headers['x-logical-target'], req.headers.origin, req.headers.cookie];
    release = () => res.end('done');
    res.writeHead(202, { 'content-type': 'text/plain' });
    res.write('waiting:');
  });
  await new Promise((resolve, reject) => server.once('error', reject).listen(Number(new URL(api).port), '127.0.0.1', resolve));
  try {
    await page.context().addCookies([{ url: front, name: 'session', value: 'test', httpOnly: true, sameSite: 'Lax' }]);
    await page.route(front + '/app', route => route.fulfill({ contentType: 'text/html', body: `<!doctype html><head><script>
      const logical = '${api}/slow';
      window.result = fetch(logical, { credentials: 'include', headers: { 'x-logical-target': logical } }).then(r => r.text());
    </script></head>` }));
    const response = page.waitForResponse(api + '/slow', { timeout: 5000 });
    await page.goto('/app');
    const r = await response;
    expect(r.status()).toBe(202);
    expect(seen).toEqual([api + '/slow', front, 'session=test']);
    release();
    expect(await r.text()).toBe('waiting:done');
    expect(await page.evaluate(() => window.result)).toBe('waiting:done');
  } finally {
    server.closeAllConnections?.();
    server.close();
  }
});
