'use strict';

const { setTimeout: delay } = require('node:timers/promises');

function install(page) {
  let x = 0, y = 0, pressed;
  async function send(phase, px, py, { button = 'left', clickCount = 1, modifiers = [] } = {}, dx = 0, dy = 0) {
    if (![px, py, dx, dy].every(Number.isFinite)) throw Error('Expected finite mouse coordinates');
    if (!Number.isSafeInteger(clickCount) || clickCount < 1) throw Error('Expected positive clickCount');
    const flags = modifiers.map(name => name === 'ControlOrMeta' ? 'Meta' : name).join('+');
    await page.cmd('mouse', phase, px, py, button, clickCount, flags, dx, dy);
  }
  async function move(toX, toY, { steps = 1, modifiers } = {}) {
    if (!Number.isSafeInteger(steps) || steps < 1) throw Error('Expected positive mouse steps');
    const fromX = x, fromY = y;
    for (let i = 1; i <= steps; ++i) {
      const px = i === steps ? toX : fromX + (toX - fromX) * i / steps;
      const py = i === steps ? toY : fromY + (toY - fromY) * i / steps;
      await send(pressed ? 'drag' : 'move', px, py, { button: pressed, modifiers });
      x = px;
      y = py;
    }
  }
  async function down(options = {}) {
    if (pressed) throw Error('UNSUPPORTED: simultaneous mouse buttons');
    await send('down', x, y, options);
    pressed = options.button ?? 'left';
  }
  async function up(options = {}) {
    if (pressed && pressed !== (options.button ?? 'left')) throw Error('Different mouse button held');
    await send('up', x, y, options);
    pressed = undefined;
  }
  async function click(px, py, { clickCount = 1, delay: ms = 0, button, modifiers } = {}) {
    if (!Number.isSafeInteger(clickCount) || clickCount < 1) throw Error('Expected positive clickCount');
    await move(px, py, { modifiers });
    for (let i = 1; i <= clickCount; ++i) {
      const options = { button, modifiers, clickCount: i };
      await down(options);
      if (ms) await delay(ms);
      await up(options);
      if (ms && i < clickCount) await delay(ms);
    }
  }
  page.mouse = {
    move, down, up, click,
    dblclick: (px, py, options) => click(px, py, { ...options, clickCount: 2 }),
    wheel: (dx, dy) => send('wheel', x, y, {}, dx, dy),
  };
}

module.exports = { install };
