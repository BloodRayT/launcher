import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  ACTION_TYPES, ANCHORS, BASE_THEMES, ELEMENT_TYPES, MAX_ELEMENTS, MAX_IMAGE_DATA_CHARS, MAX_THEME_IMAGE_CHARS,
  WINDOW_HEIGHT, WINDOW_WIDTH, cloneTheme, constrainElement, createElement, customThemeChoice, elementBox,
  isSafeId, newThemeId, normalizeTheme, resolveThemeChoice, safeThemeImage,
} from '../src/theme-engine.js';

const DATA_PNG = 'data:image/png;base64,iVBORw0KGgo=';

test('normalizeTheme keeps a valid theme and fills safe defaults', () => {
  const theme = normalizeTheme({
    id: 'theme-my',
    name: '  Моя тема  ',
    base: 'lava',
    elements: [
      { id: 'el-rect', type: 'rectangle', x: 99999, y: -99999, width: 99999, height: 0, opacity: 5, style: { color: '#abc', radius: -5, blur: 100 } },
      { id: 'el-rect', type: 'text', style: { text: 'Привет', fontSize: 9999 } },
      { type: 'unknown', style: {} },
    ],
  });
  assert.equal(theme.id, 'theme-my');
  assert.equal(theme.name, 'Моя тема');
  assert.equal(theme.base, 'lava');
  assert.equal(theme.elements.length, 3);

  const rect = theme.elements[0];
  assert.equal(rect.type, 'rectangle');
  assert.equal(rect.width, WINDOW_WIDTH);
  assert.equal(rect.height, 8);
  assert.equal(rect.x, 4000);
  assert.equal(rect.y, -4000);
  assert.equal(rect.opacity, 1);
  assert.equal(rect.style.color, '#aabbcc');
  assert.equal(rect.style.radius, 0);
  assert.equal(rect.style.blur, 40);

  const text = theme.elements[1];
  assert.equal(text.type, 'text');
  assert.equal(text.style.text, 'Привет');
  assert.equal(text.style.fontSize, 160);
  assert.equal(text.style.shadow, true);
  assert.notEqual(text.id, 'el-rect', 'duplicate ids are regenerated');

  assert.equal(theme.elements[2].type, 'rectangle');
});

test('normalizeTheme generates a safe id when missing and limits element count', () => {
  const theme = normalizeTheme({ name: '', base: 'nope', elements: Array.from({ length: MAX_ELEMENTS + 20 }, () => ({ type: 'text' })) });
  assert.ok(isSafeId(theme.id));
  assert.ok(theme.id.startsWith('theme-'));
  assert.equal(theme.name, 'Моя тема');
  assert.equal(theme.base, 'neonset', 'emerald and unknown bases fall back to an editable theme');
  assert.equal(theme.elements.length, MAX_ELEMENTS);
  assert.ok(isSafeId(newThemeId()));
  for (const bad of ['../evil', 'A', 'mixedCase', 'with space', 'a/b', '', null, 'a'.repeat(49)]) {
    assert.equal(isSafeId(bad), false, `accepted ${bad}`);
  }
});

test('safeThemeImage accepts only https and small base64 images', () => {
  assert.equal(safeThemeImage(DATA_PNG), DATA_PNG);
  assert.equal(safeThemeImage(' data:image/png;base64, iVBORw0KGgo= '), DATA_PNG);
  assert.equal(safeThemeImage('https://example.com/a.png'), 'https://example.com/a.png');
  for (const bad of [
    'javascript:alert(1)', 'http://example.com/a.png', 'file:///C:/a.png', 'themes/emerald.jpg',
    'data:image/svg+xml;base64,PHN2Zz4=', 'data:text/html;base64,PGh0bWw+',
    `data:image/png;base64,${'A'.repeat(MAX_IMAGE_DATA_CHARS)}`, '', null, undefined,
  ]) {
    assert.equal(safeThemeImage(bad), '', `accepted ${String(bad).slice(0, 60)}`);
  }
});

test('image budget drops images that no longer fit', () => {
  // Три картинки по 2 млн символов: первые две влезают в общий лимит, третья уже нет.
  const src = `data:image/png;base64,${'A'.repeat(2_000_000 - 22)}`;
  const theme = normalizeTheme({
    id: 'theme-budget',
    elements: [
      { type: 'image', style: { src } },
      { type: 'image', style: { src } },
      { type: 'image', style: { src } },
    ],
  });
  assert.equal(theme.elements[0].style.src.length, 2_000_000);
  assert.equal(theme.elements[1].style.src.length, 2_000_000);
  assert.equal(theme.elements[2].style.src, '', 'third image exceeds the total budget');
});

test('button action values are validated', () => {
  const base = { id: 'theme-btn', elements: [{ type: 'button', style: {} }] };
  const normalized = (style) => normalizeTheme({ ...base, elements: [{ type: 'button', style }] }).elements[0].style;
  assert.equal(normalized({ action: 'tab', actionValue: 'settings' }).actionValue, 'settings');
  assert.equal(normalized({ action: 'tab', actionValue: 'unknown' }).actionValue, 'home');
  assert.equal(normalized({ action: 'url', actionValue: 'javascript:alert(1)' }).actionValue, '');
  assert.equal(normalized({ action: 'url', actionValue: 'https://fenixcraft.ru' }).actionValue, 'https://fenixcraft.ru/');
  assert.equal(normalized({ action: 'launch', actionValue: 'ignored' }).actionValue, '');
  assert.equal(normalized({ action: 'evil', actionValue: 'home' }).action, 'none');
  assert.equal(normalized({ color: '#zzz', bg: 'red' }).bg, '#10b981');
  assert.ok(ACTION_TYPES.includes('url'));
});

test('elementBox anchors and offsets resolve as expected', () => {
  const el = (anchor, x = 0, y = 0) => ({ anchor, x, y, width: 200, height: 100 });
  assert.deepEqual(elementBox(el('top-left', 10, 20)), { left: 10, top: 20, width: 200, height: 100 });
  assert.deepEqual(elementBox(el('center', 0, 0)), { left: 540, top: 350, width: 200, height: 100 });
  assert.deepEqual(elementBox(el('center', 10, -10)), { left: 550, top: 340, width: 200, height: 100 });
  assert.deepEqual(elementBox(el('bottom-right', 0, 0)), { left: 1080, top: 700, width: 200, height: 100 });
  assert.deepEqual(elementBox(el('bottom-right', 5, 5)), { left: 1085, top: 705, width: 200, height: 100 });
  assert.deepEqual(elementBox(el('top-right', 0, 0)), { left: 1080, top: 0, width: 200, height: 100 });
  assert.equal(ANCHORS.length, 9);
});

test('constrainElement keeps elements inside the window for every anchor', () => {
  for (const anchor of ANCHORS) {
    for (const [x, y, width, height] of [[-9999, -9999, 300, 200], [9999, 9999, 300, 200], [0, 0, 5000, 5000], [0, 0, 1, 1]]) {
      const constrained = constrainElement({ anchor: anchor.id, x, y, width, height });
      const box = elementBox(constrained);
      assert.ok(box.left >= 0 && box.top >= 0, `${anchor.id} ${x},${y} left=${box.left} top=${box.top}`);
      assert.ok(box.left + box.width <= WINDOW_WIDTH, `${anchor.id} right overflow`);
      assert.ok(box.top + box.height <= WINDOW_HEIGHT, `${anchor.id} bottom overflow`);
      assert.ok(box.width >= 8 && box.height >= 8);
    }
  }
});

test('resolveThemeChoice maps built-in, custom and missing themes', () => {
  const custom = normalizeTheme({ id: 'theme-one', name: 'Своя', base: 'copper', elements: [] });
  assert.deepEqual(resolveThemeChoice('lava', [custom]), { base: 'lava', custom: null, value: 'lava' });
  assert.deepEqual(resolveThemeChoice('nope', [custom]), { base: 'emerald', custom: null, value: 'emerald' });
  assert.deepEqual(resolveThemeChoice(customThemeChoice('theme-one'), [custom]), { base: 'copper', custom, value: 'custom:theme-one' });
  assert.deepEqual(resolveThemeChoice('custom:theme-missing', [custom]), { base: 'emerald', custom: null, value: 'emerald' });
});

test('override theme replaces one of the four editable bases and never emerald', () => {
  const replacement = normalizeTheme({ id: 'theme-lava-redo', name: 'Лава 2', base: 'lava', override: true, elements: [] });
  const asEmerald = normalizeTheme({ id: 'theme-emerald-hack', name: 'Слом', base: 'emerald', override: true, elements: [] });
  assert.equal(asEmerald.base, 'neonset');
  assert.equal(asEmerald.override, true);
  const resolved = resolveThemeChoice('lava', [replacement]);
  assert.equal(resolved.base, 'lava');
  assert.equal(resolved.custom.id, 'theme-lava-redo');
  assert.equal(resolved.value, 'lava');
  assert.deepEqual(resolveThemeChoice('emerald', [replacement, asEmerald]), { base: 'emerald', custom: null, value: 'emerald' });
  // Обычная (не override) тема базовую не подменяет.
  const plain = normalizeTheme({ id: 'theme-plain', base: 'lava', elements: [] });
  assert.deepEqual(resolveThemeChoice('lava', [plain]), { base: 'lava', custom: null, value: 'lava' });
});

test('legacy v1 theme is upgraded on normalization', () => {
  const theme = normalizeTheme({ version: 1, id: 'theme-old', name: 'Старая', base: 'amber', elements: [{ id: 'el-old', type: 'text', style: { text: 'Оно' } }] });
  assert.equal(theme.version, 2);
  assert.equal(theme.base, 'amber');
  assert.equal(theme.override, false);
  assert.equal(theme.background.mode, 'base');
  assert.equal(theme.ui.accent, '#f0b23c');
  assert.equal(theme.elements[0].animation.type, 'none');
});

test('background and ui are normalized with safe limits', () => {
  const theme = normalizeTheme({
    id: 'theme-bg',
    base: 'copper',
    background: { mode: 'video', src: 'http://evil.example/a.mp4', color1: 'nope', speed: 999, dim: 999, opacity: 5, blur: 99 },
    ui: { accent: '#abc', navPosition: 'top', navWidth: 9999, replace: 'yes' },
  });
  assert.equal(theme.background.mode, 'video');
  assert.equal(theme.background.src, '', 'only https video is allowed');
  assert.equal(theme.background.color1, '#0b1a14');
  assert.equal(theme.background.speed, 60);
  assert.equal(theme.background.dim, 100);
  assert.equal(theme.background.opacity, 1);
  assert.equal(theme.background.blur, 40);
  assert.equal(theme.ui.accent, '#aabbcc');
  assert.equal(theme.ui.navPosition, 'left');
  assert.equal(theme.ui.navWidth, 360);
  assert.equal(theme.ui.replace, false);

  const https = normalizeTheme({ id: 'theme-vid', background: { mode: 'video', src: 'https://example.com/bg.mp4' } });
  assert.equal(https.background.src, 'https://example.com/bg.mp4');
  const animated = normalizeTheme({ id: 'theme-anim-bg', base: 'lava', background: { mode: 'animated', color1: '#000', color2: '#fff', speed: 4 } });
  assert.equal(animated.background.mode, 'animated');
  assert.equal(animated.background.color1, '#000000');
  assert.equal(animated.background.speed, 4);
  assert.equal(animated.ui.accent, '#ff5a1f', 'ui defaults follow the chosen base');
});

test('element animations are normalized and buttons support launcher and theme actions', () => {
  const theme = normalizeTheme({
    id: 'theme-anims',
    elements: [
      { type: 'text', animation: { type: 'slide-up', duration: 999, delay: -5, loop: true } },
      { type: 'rectangle', animation: { type: 'teleport' } },
      { type: 'button', style: { action: 'theme', actionValue: 'custom:theme-one' } },
      { type: 'button', style: { action: 'theme', actionValue: 'emerald' } },
      { type: 'button', style: { action: 'theme', actionValue: 'custom:../bad' } },
      { type: 'button', style: { action: 'settings', actionValue: 'theme' } },
      { type: 'button', style: { action: 'settings', actionValue: 'nope' } },
      { type: 'button', style: { action: 'copy-ip', actionValue: '' } },
      { type: 'button', style: { action: 'copy-ip', actionValue: 'mc.example.org' } },
    ],
  });
  assert.deepEqual(theme.elements[0].animation, { type: 'slide-up', duration: 30, delay: 0, loop: true });
  assert.deepEqual(theme.elements[1].animation, { type: 'none', duration: 1.2, delay: 0, loop: false });
  assert.equal(theme.elements[2].style.actionValue, 'custom:theme-one');
  assert.equal(theme.elements[3].style.actionValue, 'neonset', 'emerald is not selectable from the editor');
  assert.equal(theme.elements[4].style.actionValue, 'neonset');
  assert.equal(theme.elements[5].style.actionValue, 'theme');
  assert.equal(theme.elements[6].style.actionValue, 'perf');
  assert.equal(theme.elements[7].style.actionValue, 'play.fenixcraft.ru');
  assert.equal(theme.elements[8].style.actionValue, 'mc.example.org');
  for (const action of ['news', 'updates', 'twitch', 'folder', 'fullscreen', 'minimize', 'close']) {
    assert.equal(normalizeTheme({ elements: [{ type: 'button', style: { action } }] }).elements[0].style.action, action);
    assert.ok(ACTION_TYPES.includes(action));
  }
});

test('createElement creates valid defaults for every element type', () => {
  for (const type of ELEMENT_TYPES) {
    const element = createElement(type, 3);
    assert.equal(element.type, type);
    assert.ok(isSafeId(element.id));
    const normalized = normalizeTheme({ id: 'theme-x', elements: [element] }).elements[0];
    assert.deepEqual(normalized, element, `${type} defaults must already be normalized`);
    const box = elementBox(element);
    assert.ok(box.left >= 0 && box.top >= 0 && box.left + box.width <= WINDOW_WIDTH && box.top + box.height <= WINDOW_HEIGHT);
  }
  assert.ok(BASE_THEMES.includes('amber'));
});

test('cloneTheme makes an independent copy', () => {
  const theme = normalizeTheme({ id: 'theme-c', elements: [{ type: 'rectangle', style: { color: '#123456' } }] });
  const copy = cloneTheme(theme);
  copy.elements[0].style.color = '#ffffff';
  copy.name = 'Другая';
  assert.equal(theme.elements[0].style.color, '#123456');
  assert.equal(theme.name, 'Моя тема');
});
