/** Движок кастомных тем: нормализация описания, геометрия и отрисовка слоёв. */
import { safeImageUrl, safeLinkUrl } from './utils.js';

export const WINDOW_WIDTH = 1344;
export const WINDOW_HEIGHT = 756;
export const BASE_THEMES = ['emerald', 'neonset', 'copper', 'lava', 'amber'];
/** Оригинальную изумрудную тему редактор не трогает: переделывать можно только эти четыре. */
export const EDITABLE_BASES = ['neonset', 'copper', 'lava', 'amber'];
export const CUSTOM_PREFIX = 'custom:';
export const TABS = ['home', 'shop', 'settings', 'faq', 'console'];
export const ELEMENT_TYPES = ['rectangle', 'image', 'text', 'button'];
export const ACTION_TYPES = ['none', 'tab', 'url', 'launch', 'theme', 'settings', 'news', 'updates', 'twitch', 'copy-ip', 'folder', 'fullscreen', 'minimize', 'close'];
export const ANIMATION_TYPES = ['none', 'fade', 'slide-up', 'slide-down', 'slide-left', 'slide-right', 'zoom', 'pulse', 'float', 'rotate', 'glow', 'blink', 'shake'];
export const BACKGROUND_MODES = ['base', 'image', 'video', 'gradient', 'animated'];
export const NAV_POSITIONS = ['left', 'right'];
export const MAX_ELEMENTS = 200;
export const MAX_IMAGE_DATA_CHARS = 2_400_000;
export const MAX_THEME_IMAGE_CHARS = 5_000_000;

const SAFE_ID = /^[a-z0-9][a-z0-9-]{1,47}$/;
const MIN_ELEMENT_SIZE = 8;
const MAX_OFFSET = 4000;

export const TYPE_LABELS = {
  rectangle: 'Плашка',
  image: 'Картинка',
  text: 'Текст',
  button: 'Кнопка',
};

export const ACTION_LABELS = {
  none: 'Без действия',
  tab: 'Открыть вкладку',
  url: 'Открыть ссылку',
  launch: 'Запустить игру',
  theme: 'Переключить тему',
  settings: 'Открыть настройки',
  news: 'Открыть новости',
  updates: 'Открыть обновления',
  twitch: 'Открыть Twitch',
  'copy-ip': 'Скопировать IP сервера',
  folder: 'Открыть папку игры',
  fullscreen: 'Во весь экран',
  minimize: 'Свернуть лаунчер',
  close: 'Закрыть лаунчер',
};

export const ANIMATION_LABELS = {
  none: 'Без анимации',
  fade: 'Появление',
  'slide-up': 'Выезд снизу',
  'slide-down': 'Выезд сверху',
  'slide-left': 'Выезд слева',
  'slide-right': 'Выезд справа',
  zoom: 'Увеличение',
  pulse: 'Пульсация',
  float: 'Парение',
  rotate: 'Вращение',
  glow: 'Свечение',
  blink: 'Мигание',
  shake: 'Дрожание',
};

export const TAB_LABELS = {
  home: 'Главная',
  shop: 'Магазин',
  settings: 'Настройки',
  faq: 'FAQ и правила',
  console: 'Консоль',
};

export const SETTINGS_SECTIONS = {
  perf: 'Производительность и экран',
  java: 'Java и аргументы запуска',
  versions: 'Версии и вход на сервер',
  files: 'Папка игры',
  theme: 'Темы оформления',
};

export const ANCHORS = [
  { id: 'top-left', label: 'Сверху слева', ax: 0, ay: 0 },
  { id: 'top-center', label: 'Сверху по центру', ax: 0.5, ay: 0 },
  { id: 'top-right', label: 'Сверху справа', ax: 1, ay: 0 },
  { id: 'middle-left', label: 'Слева по центру', ax: 0, ay: 0.5 },
  { id: 'center', label: 'По центру', ax: 0.5, ay: 0.5 },
  { id: 'middle-right', label: 'Справа по центру', ax: 1, ay: 0.5 },
  { id: 'bottom-left', label: 'Снизу слева', ax: 0, ay: 1 },
  { id: 'bottom-center', label: 'Снизу по центру', ax: 0.5, ay: 1 },
  { id: 'bottom-right', label: 'Снизу справа', ax: 1, ay: 1 },
];

export function isSafeId(value) {
  return typeof value === 'string' && SAFE_ID.test(value);
}

function randomId(prefix) {
  return `${prefix}-${Math.random().toString(36).slice(2, 10)}`;
}

export function newThemeId() {
  return randomId('theme');
}

function newElementId() {
  return randomId('el');
}

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function numberIn(value, fallback, min, max) {
  const number = Number(value);
  return Number.isFinite(number) ? clamp(Math.round(number), min, max) : fallback;
}

function decimalIn(value, fallback, min, max, digits = 1) {
  const number = Number(value);
  if (!Number.isFinite(number)) return fallback;
  const factor = 10 ** digits;
  return clamp(Math.round(number * factor) / factor, min, max);
}

function normalizeHex(value, fallback) {
  let raw = String(value ?? '').trim().toLowerCase();
  if (/^#[0-9a-f]{3}$/.test(raw)) {
    raw = `#${raw.slice(1).split('').map((char) => char + char).join('')}`;
  }
  return /^#[0-9a-f]{6}$/.test(raw) ? raw : fallback;
}

export function safeThemeImage(raw) {
  if (typeof raw !== 'string') return '';
  const value = raw.trim();
  if (!value || value.length > MAX_IMAGE_DATA_CHARS) return '';
  if (value.startsWith('data:')) {
    const compact = value.replace(/\s+/g, '');
    if (compact.length > MAX_IMAGE_DATA_CHARS) return '';
    return /^data:image\/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+$/.test(compact) ? compact : '';
  }
  return safeImageUrl(value, '');
}

function safeBackgroundVideo(raw) {
  if (typeof raw !== 'string') return '';
  const value = safeLinkUrl(raw.trim()) || '';
  return value.startsWith('https://') ? value : '';
}

function actionValue(action, raw) {
  if (action === 'tab') return TABS.includes(raw) ? raw : 'home';
  if (action === 'url') return safeLinkUrl(raw) || '';
  if (action === 'theme') {
    if (typeof raw === 'string' && raw.startsWith(CUSTOM_PREFIX)) {
      const id = raw.slice(CUSTOM_PREFIX.length);
      return isSafeId(id) ? raw : 'neonset';
    }
    // Оригинальный изумруд в редакторе не выбирается даже как цель переключения.
    return EDITABLE_BASES.includes(raw) ? raw : 'neonset';
  }
  if (action === 'settings') {
    return Object.prototype.hasOwnProperty.call(SETTINGS_SECTIONS, raw) ? raw : 'perf';
  }
  if (action === 'copy-ip') {
    const value = typeof raw === 'string' ? raw.trim().slice(0, 128) : '';
    return value || 'play.fenixcraft.ru';
  }
  return '';
}

function normalizeAnimation(input) {
  const source = input && typeof input === 'object' ? input : {};
  return {
    type: ANIMATION_TYPES.includes(source.type) ? source.type : 'none',
    duration: decimalIn(source.duration, 1.2, 0.1, 30, 1),
    delay: decimalIn(source.delay, 0, 0, 10, 1),
    loop: source.loop === true,
  };
}

function normalizeRectStyle(style) {
  return {
    color: normalizeHex(style.color, '#0b1a14'),
    radius: numberIn(style.radius, 18, 0, 400),
    borderColor: normalizeHex(style.borderColor, '#34d399'),
    borderWidth: numberIn(style.borderWidth, 1, 0, 20),
    blur: numberIn(style.blur, 8, 0, 40),
    shadow: numberIn(style.shadow, 24, 0, 60),
  };
}

function normalizeImageStyle(style, budget) {
  let src = safeThemeImage(style.src);
  if (src.length > budget.remaining) src = '';
  else budget.remaining -= src.length;
  return {
    src,
    fit: ['cover', 'contain', 'fill'].includes(style.fit) ? style.fit : 'cover',
    radius: numberIn(style.radius, 16, 0, 400),
  };
}

function normalizeTextStyle(style) {
  return {
    text: typeof style.text === 'string' ? style.text.slice(0, 300) : 'Текст',
    color: normalizeHex(style.color, '#ffffff'),
    fontSize: numberIn(style.fontSize, 36, 8, 160),
    fontWeight: [400, 500, 600, 700, 800, 900].includes(Number(style.fontWeight)) ? Number(style.fontWeight) : 700,
    align: ['left', 'center', 'right'].includes(style.align) ? style.align : 'left',
    shadow: typeof style.shadow === 'boolean' ? style.shadow : true,
  };
}

function normalizeButtonStyle(style) {
  const action = ACTION_TYPES.includes(style.action) ? style.action : 'none';
  return {
    label: typeof style.label === 'string' ? style.label.slice(0, 80) : 'Кнопка',
    bg: normalizeHex(style.bg, '#10b981'),
    hoverBg: normalizeHex(style.hoverBg, '#34d399'),
    color: normalizeHex(style.color, '#04140f'),
    borderColor: normalizeHex(style.borderColor, '#34d399'),
    borderWidth: numberIn(style.borderWidth, 1, 0, 10),
    radius: numberIn(style.radius, 12, 0, 200),
    fontSize: numberIn(style.fontSize, 16, 10, 48),
    fontWeight: [500, 600, 700, 800, 900].includes(Number(style.fontWeight)) ? Number(style.fontWeight) : 800,
    glow: numberIn(style.glow, 0, 0, 60),
    action,
    actionValue: actionValue(action, style.actionValue),
  };
}

function normalizeBackground(input, budget) {
  const source = input && typeof input === 'object' ? input : {};
  const mode = BACKGROUND_MODES.includes(source.mode) ? source.mode : 'base';
  let src = '';
  if (mode === 'image') {
    src = safeThemeImage(source.src);
    if (src.length > budget.remaining) src = '';
    else budget.remaining -= src.length;
  } else if (mode === 'video') {
    src = safeBackgroundVideo(source.src);
  }
  return {
    mode,
    src,
    color1: normalizeHex(source.color1, '#0b1a14'),
    color2: normalizeHex(source.color2, '#10b981'),
    speed: decimalIn(source.speed, 8, 0.5, 60, 1),
    dim: numberIn(source.dim, 35, 0, 100),
    opacity: decimalIn(source.opacity, 1, 0, 1),
    blur: numberIn(source.blur, 0, 0, 40),
  };
}

const BASE_UI_DEFAULTS = {
  emerald: { accent: '#10b981', accent2: '#34d399' },
  neonset: { accent: '#2fe3a4', accent2: '#5cf2b0' },
  copper: { accent: '#f97316', accent2: '#fbbf24' },
  lava: { accent: '#ff5a1f', accent2: '#ff7a18' },
  amber: { accent: '#f0b23c', accent2: '#ffd77a' },
};

function normalizeUi(input, base = 'neonset') {
  const source = input && typeof input === 'object' ? input : {};
  const defaults = BASE_UI_DEFAULTS[base] || BASE_UI_DEFAULTS.neonset;
  const accent = normalizeHex(source.accent, defaults.accent);
  const accent2 = normalizeHex(source.accent2, defaults.accent2);
  return {
    accent,
    accent2,
    highlight: normalizeHex(source.highlight, accent2),
    highlightStrength: numberIn(source.highlightStrength, 45, 0, 100),
    glow: numberIn(source.glow, 18, 0, 60),
    navWidth: numberIn(source.navWidth, 224, 140, 360),
    navPosition: NAV_POSITIONS.includes(source.navPosition) ? source.navPosition : 'left',
    navOpacity: numberIn(source.navOpacity, 100, 0, 100),
    panelOpacity: numberIn(source.panelOpacity, 100, 0, 100),
    panelRadius: numberIn(source.panelRadius, 24, 0, 40),
    replace: source.replace === true,
  };
}

export function normalizeElement(input, budget = { remaining: MAX_THEME_IMAGE_CHARS }) {
  const source = input && typeof input === 'object' ? input : {};
  const type = ELEMENT_TYPES.includes(source.type) ? source.type : 'rectangle';
  const style = source.style && typeof source.style === 'object' ? source.style : {};
  const anchor = ANCHORS.some((item) => item.id === source.anchor) ? source.anchor : 'top-left';
  let normalizedStyle;
  if (type === 'image') normalizedStyle = normalizeImageStyle(style, budget);
  else if (type === 'text') normalizedStyle = normalizeTextStyle(style);
  else if (type === 'button') normalizedStyle = normalizeButtonStyle(style);
  else normalizedStyle = normalizeRectStyle(style);
  return {
    id: isSafeId(source.id) ? source.id : newElementId(),
    type,
    name: typeof source.name === 'string' && source.name.trim() ? source.name.trim().slice(0, 48) : TYPE_LABELS[type],
    anchor,
    x: numberIn(source.x, 0, -MAX_OFFSET, MAX_OFFSET),
    y: numberIn(source.y, 0, -MAX_OFFSET, MAX_OFFSET),
    width: numberIn(source.width, 240, MIN_ELEMENT_SIZE, WINDOW_WIDTH),
    height: numberIn(source.height, 120, MIN_ELEMENT_SIZE, WINDOW_HEIGHT),
    opacity: Number.isFinite(Number(source.opacity)) ? clamp(Math.round(Number(source.opacity) * 100) / 100, 0, 1) : 1,
    animation: normalizeAnimation(source.animation),
    style: normalizedStyle,
  };
}

export function normalizeTheme(input, fallbackId) {
  const source = input && typeof input === 'object' ? input : {};
  const id = isSafeId(source.id) ? source.id : (isSafeId(fallbackId) ? fallbackId : newThemeId());
  const name = typeof source.name === 'string' && source.name.trim() ? source.name.trim().slice(0, 48) : 'Моя тема';
  // Изумрудную тему переделывать нельзя: базой может быть только одна из четырёх остальных.
  const base = EDITABLE_BASES.includes(source.base) ? source.base : 'neonset';
  const budget = { remaining: MAX_THEME_IMAGE_CHARS };
  const seen = new Set();
  const elements = [];
  for (const raw of Array.isArray(source.elements) ? source.elements.slice(0, MAX_ELEMENTS) : []) {
    const element = normalizeElement(raw, budget);
    if (seen.has(element.id)) element.id = newElementId();
    seen.add(element.id);
    elements.push(element);
  }
  return {
    version: 2,
    id,
    name,
    base,
    override: source.override === true,
    background: normalizeBackground(source.background, budget),
    ui: normalizeUi(source.ui, base),
    elements,
  };
}

export function cloneTheme(theme) {
  return {
    version: theme.version,
    id: theme.id,
    name: theme.name,
    base: theme.base,
    override: theme.override === true,
    background: { ...(theme.background || {}) },
    ui: { ...(theme.ui || {}) },
    elements: theme.elements.map((element) => ({
      ...element,
      animation: { ...(element.animation || {}) },
      style: { ...element.style },
    })),
  };
}

export function customThemeChoice(id) {
  return `${CUSTOM_PREFIX}${id}`;
}

export function resolveThemeChoice(choice, customThemes = []) {
  const list = Array.isArray(customThemes) ? customThemes : [];
  if (typeof choice === 'string' && choice.startsWith(CUSTOM_PREFIX)) {
    const id = choice.slice(CUSTOM_PREFIX.length);
    const custom = list.find((theme) => theme && theme.id === id);
    if (custom) {
      return {
        base: EDITABLE_BASES.includes(custom.base) ? custom.base : 'neonset',
        custom,
        value: customThemeChoice(custom.id),
      };
    }
  }
  const known = BASE_THEMES.includes(choice) ? choice : 'emerald';
  if (EDITABLE_BASES.includes(known)) {
    // Опубликованная тема с галочкой «Заменить базовую» переодевает одну из 4 тем.
    const replacement = list.find((theme) => theme && theme.override === true && theme.base === known && theme.id !== 'emerald');
    if (replacement) return { base: known, custom: replacement, value: known };
  }
  return { base: known, custom: null, value: known };
}

function anchorAxes(anchor) {
  return ANCHORS.find((item) => item.id === anchor) || ANCHORS[0];
}

export function elementBox(element, containerWidth = WINDOW_WIDTH, containerHeight = WINDOW_HEIGHT) {
  const { ax, ay } = anchorAxes(element.anchor);
  return {
    left: Math.round((containerWidth - element.width) * ax + element.x),
    top: Math.round((containerHeight - element.height) * ay + element.y),
    width: element.width,
    height: element.height,
  };
}

/** Сдвигает отступ так, чтобы элемент целиком оставался в пределах окна. */
export function constrainElement(element, containerWidth = WINDOW_WIDTH, containerHeight = WINDOW_HEIGHT) {
  const width = clamp(Math.round(Number(element.width) || MIN_ELEMENT_SIZE), MIN_ELEMENT_SIZE, containerWidth);
  const height = clamp(Math.round(Number(element.height) || MIN_ELEMENT_SIZE), MIN_ELEMENT_SIZE, containerHeight);
  const { ax, ay } = anchorAxes(element.anchor);
  const baseX = (containerWidth - width) * ax;
  const baseY = (containerHeight - height) * ay;
  const minX = Math.round(-baseX);
  const maxX = Math.round(containerWidth - width - baseX);
  const minY = Math.round(-baseY);
  const maxY = Math.round(containerHeight - height - baseY);
  return {
    ...element,
    width,
    height,
    x: clamp(Math.round(Number(element.x) || 0), minX, maxX),
    y: clamp(Math.round(Number(element.y) || 0), minY, maxY),
  };
}

/** Новый элемент с осмысленными значениями по умолчанию. */
export function createElement(type, index = 0) {
  const offset = (index % 5) * 24;
  const raw = {
    id: newElementId(),
    type: ELEMENT_TYPES.includes(type) ? type : 'rectangle',
    x: 80 + offset,
    y: 90 + offset,
  };
  if (type === 'image') {
    raw.width = 320;
    raw.height = 200;
    raw.style = { src: '', fit: 'cover', radius: 16 };
  } else if (type === 'text') {
    raw.width = 360;
    raw.height = 56;
    raw.style = { text: 'Заголовок', color: '#ffffff', fontSize: 36, fontWeight: 800, align: 'left', shadow: true };
  } else if (type === 'button') {
    raw.width = 220;
    raw.height = 50;
    raw.style = { label: 'Кнопка', bg: '#10b981', hoverBg: '#34d399', color: '#04140f', borderColor: '#34d399', borderWidth: 1, radius: 12, fontSize: 16, fontWeight: 800, glow: 0, action: 'tab', actionValue: 'home' };
  } else {
    raw.width = 360;
    raw.height = 160;
    raw.style = { color: '#0b1a14', radius: 18, borderColor: '#34d399', borderWidth: 1, blur: 8, shadow: 24 };
  }
  return constrainElement(normalizeElement(raw));
}

function escapeCssUrl(value) {
  return String(value).replace(/["\\]/g, '\\$&');
}

/** Фон темы: картинка, видео, градиент или анимированный градиент поверх базовой темы. */
export function createBackgroundNode(theme) {
  const background = theme.background || {};
  const mode = BACKGROUND_MODES.includes(background.mode) ? background.mode : 'base';
  if (mode === 'base') return null;
  if ((mode === 'image' || mode === 'video') && !background.src) return null;
  const wrap = document.createElement('div');
  wrap.className = `ft-bg ft-bg-${mode}`;
  wrap.setAttribute('aria-hidden', 'true');
  wrap.style.opacity = String(background.opacity ?? 1);
  let media;
  if (mode === 'video') {
    media = document.createElement('video');
    media.className = 'ft-bg-media';
    media.src = background.src;
    media.muted = true;
    media.loop = true;
    media.playsInline = true;
    media.autoplay = true;
    media.preload = 'auto';
    media.disablePictureInPicture = true;
  } else {
    media = document.createElement('div');
    media.className = 'ft-bg-media';
    if (mode === 'image') {
      media.style.backgroundImage = `url("${escapeCssUrl(background.src)}")`;
      media.style.backgroundSize = 'cover';
      media.style.backgroundPosition = 'center';
    } else {
      media.style.backgroundImage = `linear-gradient(135deg, ${background.color1}, ${background.color2})`;
      if (mode === 'animated') {
        wrap.classList.add('ft-bg-animated');
        wrap.style.setProperty('--ft-bg-speed', `${background.speed}s`);
        media.style.backgroundSize = '400% 400%';
      }
    }
  }
  if (background.blur > 0) media.style.filter = `blur(${background.blur}px)`;
  wrap.append(media);
  if (background.dim > 0) {
    const dim = document.createElement('div');
    dim.className = 'ft-bg-dim';
    dim.style.background = `rgba(0, 0, 0, ${background.dim / 100})`;
    wrap.append(dim);
  }
  return wrap;
}

export function createElementNode(element, { interactive = true } = {}) {
  const { type, style } = element;
  const node = document.createElement(type === 'button' ? 'button' : 'div');
  node.className = `ft-el ft-${type}`;
  node.dataset.ftId = element.id;
  node.draggable = false;
  const box = elementBox(element);
  node.style.left = `${box.left}px`;
  node.style.top = `${box.top}px`;
  node.style.width = `${box.width}px`;
  node.style.height = `${box.height}px`;
  node.style.opacity = String(element.opacity);

  const animation = element.animation || {};
  if (ANIMATION_TYPES.includes(animation.type) && animation.type !== 'none') {
    node.classList.add('ft-anim', `ft-anim-${animation.type}`);
    node.style.setProperty('--ft-anim-duration', `${animation.duration ?? 1.2}s`);
    node.style.setProperty('--ft-anim-delay', `${animation.delay ?? 0}s`);
    node.style.animationIterationCount = animation.loop ? 'infinite' : '1';
  }

  if (type === 'rectangle') {
    node.style.backgroundColor = style.color;
    node.style.borderRadius = `${style.radius}px`;
    node.style.border = style.borderWidth > 0 ? `${style.borderWidth}px solid ${style.borderColor}` : 'none';
    if (style.blur > 0) {
      node.style.backdropFilter = `blur(${style.blur}px)`;
      node.style.webkitBackdropFilter = `blur(${style.blur}px)`;
    }
    if (style.shadow > 0) node.style.boxShadow = `0 ${Math.round(style.shadow / 2)}px ${style.shadow}px rgba(0, 0, 0, 0.55)`;
  } else if (type === 'image') {
    node.style.borderRadius = `${style.radius}px`;
    if (style.src) {
      node.dataset.hasSrc = '1';
      node.style.backgroundImage = `url("${escapeCssUrl(style.src)}")`;
    }
    node.style.backgroundSize = style.fit === 'fill' ? '100% 100%' : style.fit;
  } else if (type === 'text') {
    node.textContent = style.text;
    node.style.color = style.color;
    node.style.fontSize = `${style.fontSize}px`;
    node.style.fontWeight = String(style.fontWeight);
    node.style.textAlign = style.align;
    if (style.shadow) node.style.textShadow = '0 2px 8px rgba(0, 0, 0, 0.65)';
  } else {
    node.type = 'button';
    node.textContent = style.label;
    node.style.backgroundColor = style.bg;
    node.style.color = style.color;
    node.style.border = style.borderWidth > 0 ? `${style.borderWidth}px solid ${style.borderColor}` : 'none';
    node.style.borderRadius = `${style.radius}px`;
    node.style.fontSize = `${style.fontSize}px`;
    node.style.fontWeight = String(style.fontWeight);
    node.style.setProperty('--ft-hover-bg', style.hoverBg);
    node.style.setProperty('--ft-glow', `${style.glow || 0}px`);
    node.style.setProperty('--ft-glow-color', style.borderColor);
    node.dataset.themeAction = style.action;
    node.dataset.themeValue = style.actionValue;
    node.tabIndex = interactive ? 0 : -1;
    node.setAttribute('aria-label', style.label || 'Кнопка');
  }
  return node;
}

/** Рисует фон темы в отдельный контейнер под интерфейсом; без фона контейнер скрывается. */
export function renderThemeBackground(container, theme) {
  if (!container) return;
  const background = theme ? createBackgroundNode(theme) : null;
  if (background) {
    container.replaceChildren(background);
    container.classList.remove('hidden');
  } else {
    container.replaceChildren();
    container.classList.add('hidden');
  }
}

export function renderThemeLayer(container, theme, options = {}) {
  if (!container) return;
  const fragment = document.createDocumentFragment();
  const background = options.background === false ? null : createBackgroundNode(theme);
  if (background) fragment.append(background);
  for (const element of theme.elements) fragment.append(createElementNode(element, options));
  container.replaceChildren(fragment);
}
