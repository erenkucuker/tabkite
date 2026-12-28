'use strict';

const { spawn } = require('node:child_process');
const { createInterface } = require('node:readline');
const { existsSync, readFileSync } = require('node:fs');
const { join } = require('node:path');

// Bound the lifetime of native caches even across successful resets.
const MAX_LEASES = 8;
const IDLE_MS = 10000;
const MAX_WORKERS = 8;
class Session {
  constructor(reduce, zone, scale) {
    this.counter = 0;
    this.leases = 0;
    this.pending = new Map();
    const bin = process.env.TABKITE_BIN || ['../tabkite', '../target/release/tabkite', '../../../bin/tabkite']
      .map(name => join(__dirname, name)).find(existsSync) || 'tabkite';
    this.child = spawn(bin, ['--backend', 'webkit', 'mcp', '--allow-files', '--allow-proxy',
      ...(scale === 1 ? ['--scale', '1'] : []), ...(reduce ? ['--reduced-motion'] : [])], {
      // Own a private process group so a hung MCP and its Dormer helper
      // can be stopped together, without signalling the test runner.
      detached: true,
      stdio: ['pipe', 'pipe', 'inherit'],
      env: { PATH: process.env.PATH, HOME: process.env.HOME, TMPDIR: process.env.TMPDIR,
        LANG: 'en_US.UTF-8', TABKITE_EVENTS: '1', ...(zone ? { TABKITE_TIMEZONE: zone } : {}) },
    });
    const fail = error => {
      this.error ??= error;
      for (const entry of this.pending.values()) entry.reject(error);
      this.pending.clear();
    };
    this.child.stdin.on('error', fail);
    this.child.stdout.on('error', fail);
    this.child.on('error', fail);
    this.done = new Promise(resolve => this.child.once('close', code => {
      fail(new Error(`Tabkite MCP exited ${code}`));
      resolve();
    }));
    createInterface({ input: this.child.stdout }).on('error', fail).on('line', line => {
      try {
        const { id, result, error } = JSON.parse(line);
        const entry = this.pending.get(id);
        if (!entry) return fail(new Error('Unexpected Tabkite MCP response'));
        this.pending.delete(id);
        const text = result?.content?.[0]?.text;
        if (error || result?.isError) {
          const reason = error?.message || text;
          if (/timed out|Dormer exited/i.test(reason)) this.tainted = true;
          entry.reject(new Error(`Tabkite ${entry.op}: ${reason}`));
        } else entry.resolve(text);
      } catch (e) { fail(e); }
    });
  }

  async send(...args) {
    if (this.error) throw this.error;
    if (this.stopping) throw Error('WebKit worker has stopped');
    const id = ++this.counter;
    const body = JSON.stringify({ jsonrpc: '2.0', id, method: 'tools/call',
      params: { name: 'tabkite', arguments: { args: args.map(String) } } });
    if (Buffer.byteLength(body) > 1048576) throw Error('UNSUPPORTED: Tabkite MCP 1 MiB input');
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject, op: args[0] });
      this.child.stdin.write(body + '\n');
    });
  }

  stop() {
    if (!this.stopping) {
      this.stopping = true;
      this.child.stdin.end();
      const timer = setTimeout(() => {
        const { pid, exitCode, signalCode } = this.child;
        if (!pid || exitCode !== null || signalCode !== null) return;
        try { process.kill(-pid, 'SIGKILL'); }
        catch (e) { if (e.code !== 'ESRCH') throw e; }
      }, 2500);
      this.done.then(() => clearTimeout(timer));
    }
    return this.done;
  }
}

// Each page owns its transport. Only one confirmed-empty worker may stay warm.
class Pool {
  workers = new Set();

  takeIdle() {
    clearTimeout(this.timer);
    const idle = this.idle;
    this.idle = undefined;
    return idle;
  }

  acquire(reduce, zone, scale = 1) {
    if (this.closed) throw Error('WebKit pool has closed');
    const key = JSON.stringify([reduce, zone, scale]);
    const idle = this.takeIdle();
    const reused = idle?.key === key && !idle.error;
    let session = idle;
    if (!reused) {
      idle?.stop();
      // Waiting for another page of the same test to close can deadlock it.
      if (this.workers.size >= MAX_WORKERS) throw Error(`WebKit worker limit (${MAX_WORKERS}) reached`);
      const worker = new Session(reduce, zone, scale);
      worker.key = key;
      this.workers.add(worker);
      worker.done.then(() => {
        this.workers.delete(worker);
        if (this.idle === worker) this.takeIdle();
      });
      session = worker;
    }
    session.leases++;
    // Revoke access synchronously, before reset can yield to late continuations.
    return {
      reused,
      async send(...args) {
        if (!session) throw Error('WebKit lease has ended');
        return session.send(...args);
      },
      release: healthy => {
        if (!session) return;
        const worker = session;
        session = undefined;
        return this.release(worker, healthy);
      },
    };
  }

  async release(session, healthy) {
    if (this.closed || !healthy || this.idle || session.leases >= MAX_LEASES ||
        session.pending.size || session.tainted || session.error) {
      return session.stop();
    }
    try {
      if (await session.send('reset') !== 'reset') throw Error('Unconfirmed Tabkite reset');
    } catch (e) {
      await session.stop();
      if (!this.closed) throw e;
      return;
    }
    if (this.closed || this.idle || session.error) return session.stop();
    this.idle = session;
    this.timer = setTimeout(() => this.takeIdle().stop(), IDLE_MS).unref();
  }

  async close() {
    this.closed = true;
    this.takeIdle();
    await Promise.all(Array.from(this.workers, worker => worker.stop()));
  }
}

// Use the same virtual clock as the installed test runner, including its
// navigation log. Do not replace the host's deadlines with the page's clock.
let clockSource;
function clock(page) {
  let installed = false;
  async function call(op, arg) {
    if (!installed) {
      if (!clockSource) {
        const bundle = readFileSync(join(process.cwd(), 'node_modules/playwright-core/lib/coreBundle.js'), 'utf8');
        const literal = bundle.slice(bundle.indexOf('// packages/playwright-core/src/generated/clockSource.ts')).match(/^    source = (.+);$/m);
        if (!literal) throw Error('UNSUPPORTED: Playwright clock bundle');
        clockSource = Function('return ' + literal[1])();
      }
      const init = `(()=>{const module={};${clockSource}\nif(!globalThis.__pwClock)globalThis.__pwClock=(module.exports.inject())(globalThis,'webkit')})();`;
      page.init.push(init);
      if (page.started) await page.js(init);
      installed = true;
    }
    const value = arg === undefined ? 'undefined' : Number(arg);
    page.init.push(`globalThis.__pwClock.controller.log('${op}',${Date.now()},${value});`);
    if (page.started) await page.js(`globalThis.__pwClock.controller.${op}(${value})`);
  }
  return {
    install: (o = {}) => call('install', o.time ?? Date.now()),
    pauseAt: t => call('pauseAt', t), setFixedTime: t => call('setFixedTime', t),
    fastForward: t => call('fastForward', t), resume: () => call('resume'), runFor: t => call('runFor', t),
  };
}

module.exports = { Pool, clock };
