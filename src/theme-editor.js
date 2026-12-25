/** Графический редактор пользовательских тем: сцена 1344×756, перетаскивание, свойства и слои. */
import { byId } from './core.js';
import { openGlassModal } from './modal.js';
import { escapeHtml, safeLinkUrl } from './utils.js';
import {
  ACTION_LABELS, ACTION_TYPES, ANCHORS, ANIMATION_LABELS, ANIMATION_TYPES, BACKGROUND_MODES, EDITABLE_BASES,
  MAX_THEME_IMAGE_CHARS, NAV_POSITIONS, SETTINGS_SECTIONS, TAB_LABELS, TABS, TYPE_LABELS,
  WINDOW_HEIGHT, WINDOW_WIDTH, cloneTheme, constrainElement, createElement, customThemeChoice, elementBox,
  newThemeId, normalizeTheme, renderThemeLayer, safeThemeImage,
} from './theme-engine.js';

const BASE_LABELS = { neonset: 'Неонзакат', copper: 'Медный цех', lava: 'Лава', amber: 'Янтарь' };
const BACKGROUND_LABELS = { base: 'Базовая тема', image: 'Картинка', video: 'Видео', gradient: 'Градиент', animated: 'Анимированный градиент' };
const MAX_UPLOAD_BYTES = 1_700_000;
const NUMERIC_STYLE = {
  rectangle: { radius: [0, 400], borderWidth: [0, 20], blur: [0, 40], shadow: [0, 60] },
  image: { radius: [0, 400] },
  text: { fontSize: [8, 160] },
  button: { radius: [0, 200], borderWidth: [0, 10], fontSize: [10, 48], glow: [0, 60] },
};
const COLOR_STYLE = {
  rectangle: ['color', 'borderColor'],
  image: [],
  text: ['color'],
  button: ['bg', 'hoverBg', 'color', 'borderColor'],
};
const CHOICE_STYLE = {
  image: { fit: ['cover', 'contain', 'fill'] },
  text: { fontWeight: [400, 500, 600, 700, 800, 900], align: ['left', 'center', 'right'] },
  button: { fontWeight: [500, 600, 700, 800, 900] },
};
const GEOMETRY_KEYS = ['x', 'y', 'width', 'height'];

let cleanup = null;

function field(label, control) {
  return `<label class="te-field"><span>${escapeHtml(label)}</span>${control}</label>`;
}

function numberInput(key, label, min, max, value, step = 1, attr = 'data-te-prop') {
  return field(label, `<input class="te-input" type="number" ${attr}="${key}" value="${escapeHtml(value)}" min="${min}" max="${max}" step="${step}" />`);
}

function selectInput(key, label, value, options, attr = 'data-te-prop') {
  const html = options.map(([optionValue, optionLabel]) => `<option value="${escapeHtml(optionValue)}" ${String(optionValue) === String(value) ? 'selected' : ''}>${escapeHtml(optionLabel)}</option>`).join('');
  return field(label, `<select class="te-input te-select" ${attr}="${key}">${html}</select>`);
}

function colorInput(key, label, value, attr = 'data-te-prop') {
  return field(label, `<input class="te-color" type="color" ${attr}="${key}" value="${escapeHtml(value)}" />`);
}

function layerName(element) {
  return element.name || TYPE_LABELS[element.type] || 'Элемент';
}

function defaultActionValue(action, themeChoices = []) {
  if (action === 'tab') return 'home';
  if (action === 'theme') return themeChoices[0] || EDITABLE_BASES[0];
  if (action === 'settings') return Object.keys(SETTINGS_SECTIONS)[0];
  if (action === 'copy-ip') return 'play.fenixcraft.ru';
  return '';
}

function propsHtml(element, themeChoices = []) {
  const { style } = element;
  const animation = element.animation || {};
  const parts = [
    field('Название слоя', `<input class="te-input" type="text" data-te-prop="name" data-te-scope="meta" maxlength="48" autocomplete="off" value="${escapeHtml(element.name)}" />`),
    selectInput('anchor', 'Якорь', element.anchor, ANCHORS.map((anchor) => [anchor.id, anchor.label])),
    `<div class="te-row">${numberInput('x', 'X', -4000, 4000, element.x)}${numberInput('y', 'Y', -4000, 4000, element.y)}</div>`,
    `<div class="te-row">${numberInput('width', 'Ширина', 8, WINDOW_WIDTH, element.width)}${numberInput('height', 'Высота', 8, WINDOW_HEIGHT, element.height)}</div>`,
    numberInput('opacity', 'Прозрачность, %', 0, 100, Math.round(element.opacity * 100)),
    selectInput('animType', 'Анимация', animation.type || 'none', ANIMATION_TYPES.map((type) => [type, ANIMATION_LABELS[type]])),
  ];
  if (animation.type && animation.type !== 'none') {
    parts.push(
      `<div class="te-row">${numberInput('animDuration', 'Длительность, с', 0.1, 30, animation.duration ?? 1.2, 0.1)}${numberInput('animDelay', 'Задержка, с', 0, 10, animation.delay ?? 0, 0.1)}</div>`,
      `<label class="te-checkbox"><input type="checkbox" data-te-prop="animLoop" ${animation.loop ? 'checked' : ''} /><span>Повторять бесконечно</span></label>`,
    );
  }
  if (element.type === 'rectangle') {
    parts.push(
      colorInput('color', 'Цвет заливки', style.color),
      `<div class="te-row">${colorInput('borderColor', 'Цвет рамки', style.borderColor)}${numberInput('borderWidth', 'Толщина рамки', 0, 20, style.borderWidth)}</div>`,
      `<div class="te-row">${numberInput('radius', 'Скругление', 0, 400, style.radius)}${numberInput('blur', 'Размытие фона', 0, 40, style.blur)}</div>`,
      numberInput('shadow', 'Тень', 0, 60, style.shadow),
    );
  } else if (element.type === 'image') {
    const preview = safeThemeImage(style.src);
    parts.push(
      field('Адрес картинки (HTTPS)', `<input class="te-input" type="url" data-te-prop="src" placeholder="https://…" autocomplete="off" value="${escapeHtml(style.src)}" />`),
      `<div class="te-image-preview" id="te-image-preview"></div>`,
      `<label class="te-btn" style="position:relative;overflow:hidden">Загрузить файл<input id="te-image-file" type="file" accept="image/png,image/jpeg,image/webp,image/gif" style="position:absolute;inset:0;opacity:0;cursor:pointer" /></label>`,
      `<p class="te-hint">PNG, JPEG, WebP или GIF до 1,7 МБ. ${preview ? '' : 'Файл или ссылка появятся на сцене после загрузки.'}</p>`,
      selectInput('fit', 'Вписывание', style.fit, [['cover', 'Заполнить с обрезкой'], ['contain', 'Вместить целиком'], ['fill', 'Растянуть']]),
      numberInput('radius', 'Скругление', 0, 400, style.radius),
    );
  } else if (element.type === 'text') {
    parts.push(
      field('Текст', `<textarea class="te-input" data-te-prop="text" maxlength="300" rows="3">${escapeHtml(style.text)}</textarea>`),
      `<div class="te-row">${colorInput('color', 'Цвет', style.color)}${numberInput('fontSize', 'Размер шрифта', 8, 160, style.fontSize)}</div>`,
      `<div class="te-row">${selectInput('fontWeight', 'Насыщенность', style.fontWeight, [[400, 'Обычный'], [500, 'Средний'], [600, 'Полужирный'], [700, 'Жирный'], [800, 'Очень жирный'], [900, 'Максимальный']])}${selectInput('align', 'Выравнивание', style.align, [['left', 'Слева'], ['center', 'По центру'], ['right', 'Справа']])}</div>`,
      `<label class="te-checkbox"><input type="checkbox" data-te-prop="shadow" ${style.shadow ? 'checked' : ''} /><span>Тень текста</span></label>`,
    );
  } else {
    parts.push(
      field('Надпись кнопки', `<input class="te-input" type="text" data-te-prop="label" maxlength="80" autocomplete="off" value="${escapeHtml(style.label)}" />`),
      selectInput('action', 'Действие', style.action, ACTION_TYPES.map((action) => [action, ACTION_LABELS[action]])),
    );
    if (style.action === 'tab') {
      parts.push(selectInput('actionValue', 'Вкладка', style.actionValue, TABS.map((tab) => [tab, TAB_LABELS[tab]])));
    } else if (style.action === 'url') {
      parts.push(field('Ссылка (https://…)', `<input class="te-input" type="url" data-te-prop="actionValue" placeholder="https://…" autocomplete="off" value="${escapeHtml(style.actionValue)}" />`));
    } else if (style.action === 'theme') {
      parts.push(selectInput('actionValue', 'Тема для переключения', style.actionValue, themeChoices));
    } else if (style.action === 'settings') {
      parts.push(selectInput('actionValue', 'Раздел настроек', style.actionValue, Object.entries(SETTINGS_SECTIONS)));
    } else if (style.action === 'copy-ip') {
      parts.push(field('Текст для копирования', `<input class="te-input" type="text" data-te-prop="actionValue" maxlength="128" autocomplete="off" value="${escapeHtml(style.actionValue)}" />`));
    } else {
      const hints = {
        launch: 'Кнопка запустит игру так же, как кнопка «Играть».',
        news: 'Кнопка откроет окно новостей.',
        updates: 'Кнопка откроет окно обновлений лаунчера.',
        twitch: 'Кнопка откроет окно трансляции Twitch.',
        folder: 'Кнопка откроет папку игры в проводнике.',
        fullscreen: 'Кнопка переключит полноэкранный режим.',
        minimize: 'Кнопка свернёт лаунчер.',
        close: 'Кнопка закроет лаунчер.',
        none: 'Кнопка останется на экране, но клик ничего не сделает.',
      };
      parts.push(`<p class="te-hint">${escapeHtml(hints[style.action] || hints.none)}</p>`);
    }
    parts.push(
      `<div class="te-row">${colorInput('bg', 'Фон', style.bg)}${colorInput('hoverBg', 'Фон при наведении', style.hoverBg)}</div>`,
      `<div class="te-row">${colorInput('color', 'Текст', style.color)}${colorInput('borderColor', 'Рамка', style.borderColor)}</div>`,
      `<div class="te-row">${numberInput('borderWidth', 'Толщина рамки', 0, 10, style.borderWidth)}${numberInput('radius', 'Скругление', 0, 200, style.radius)}</div>`,
      `<div class="te-row">${numberInput('fontSize', 'Размер шрифта', 10, 48, style.fontSize)}${selectInput('fontWeight', 'Насыщенность', style.fontWeight, [[500, 'Средний'], [600, 'Полужирный'], [700, 'Жирный'], [800, 'Очень жирный'], [900, 'Максимальный']])}</div>`,
      numberInput('glow', 'Подсветка (свечение)', 0, 60, style.glow ?? 0),
    );
  }
  return parts.join('');
}

function themePanelsHtml(draft) {
  const bg = draft.background;
  const ui = draft.ui;
  const themeAttr = 'data-te-theme';
  const bgParts = [
    selectInput('background.mode', 'Фон темы (живой фон)', bg.mode, BACKGROUND_MODES.map((mode) => [mode, BACKGROUND_LABELS[mode]]), themeAttr),
  ];
  if (bg.mode === 'image' || bg.mode === 'video') {
    bgParts.push(field(bg.mode === 'image' ? 'Адрес картинки (HTTPS)' : 'Адрес видео (HTTPS, mp4/webm)', `<input class="te-input" type="url" data-te-theme="background.src" placeholder="https://…" autocomplete="off" value="${escapeHtml(bg.src)}" />`));
  }
  if (bg.mode === 'gradient' || bg.mode === 'animated') {
    bgParts.push(`<div class="te-row">${colorInput('background.color1', 'Цвет 1', bg.color1, themeAttr)}${colorInput('background.color2', 'Цвет 2', bg.color2, themeAttr)}</div>`);
    if (bg.mode === 'animated') bgParts.push(numberInput('background.speed', 'Скорость, с', 0.5, 60, bg.speed, 0.5, themeAttr));
  }
  if (bg.mode !== 'base') {
    bgParts.push(
      `<div class="te-row">${numberInput('background.dim', 'Затемнение, %', 0, 100, bg.dim, 1, themeAttr)}${numberInput('background.opacity', 'Прозрачность, %', 0, 100, Math.round((bg.opacity ?? 1) * 100), 1, themeAttr)}</div>`,
      numberInput('background.blur', 'Размытие', 0, 40, bg.blur, 1, themeAttr),
    );
  }
  const uiParts = [
    `<div class="te-row">${colorInput('ui.accent', 'Акцент', ui.accent, themeAttr)}${colorInput('ui.accent2', 'Акцент 2', ui.accent2, themeAttr)}</div>`,
    `<div class="te-row">${colorInput('ui.highlight', 'Подсветка', ui.highlight, themeAttr)}${numberInput('ui.highlightStrength', 'Сила подсветки', 0, 100, ui.highlightStrength, 1, themeAttr)}</div>`,
    `<div class="te-row">${numberInput('ui.glow', 'Свечение кнопок', 0, 60, ui.glow, 1, themeAttr)}${numberInput('ui.navWidth', 'Ширина меню', 140, 360, ui.navWidth, 1, themeAttr)}</div>`,
    `<div class="te-row">${selectInput('ui.navPosition', 'Сторона меню', ui.navPosition, NAV_POSITIONS.map((pos) => [pos, pos === 'left' ? 'Слева' : 'Справа']), themeAttr)}${numberInput('ui.navOpacity', 'Меню, %', 0, 100, ui.navOpacity, 1, themeAttr)}</div>`,
    `<div class="te-row">${numberInput('ui.panelOpacity', 'Панели, %', 0, 100, ui.panelOpacity, 1, themeAttr)}${numberInput('ui.panelRadius', 'Скругление панелей', 0, 40, ui.panelRadius, 1, themeAttr)}</div>`,
    `<label class="te-checkbox"><input type="checkbox" data-te-theme="ui.replace" ${ui.replace ? 'checked' : ''} /><span>Рисовать лаунчер с нуля: скрыть стандартный интерфейс (останутся фон и ваши элементы)</span></label>`,
  ];
  return `
    <details class="te-group" open><summary>Фон и анимации</summary>${bgParts.join('')}</details>
    <details class="te-group"><summary>Интерфейс и подсветка</summary>${uiParts.join('')}</details>`;
}

function shellHtml() {
  const addButtons = Object.entries(TYPE_LABELS).map(([type, label]) => `<button type="button" class="te-btn" data-te-add="${type}">${escapeHtml(label)}</button>`).join('');
  return `
    <div class="te-root">
      <div class="te-toolbar">
        <select id="te-theme-select" class="te-input te-select" aria-label="Выбранная тема"></select>
        <button type="button" id="te-new" class="te-btn">+ Новая</button>
        <button type="button" id="te-save" class="te-btn te-btn-primary">Сохранить</button>
        <button type="button" id="te-apply" class="te-btn">Применить</button>
        <button type="button" id="te-delete" class="te-btn te-btn-danger">Удалить</button>
        <button type="button" id="te-publish" class="te-btn">Выгрузить на GitHub</button>
        <span id="te-status" class="te-status" role="status"></span>
      </div>
      <div class="te-layout">
        <aside class="te-left">
          <label class="te-field"><span>Название темы</span><input id="te-name" class="te-input" type="text" maxlength="48" autocomplete="off" /></label>
          <label class="te-field"><span>Базовая тема (изумруд не изменяется)</span><select id="te-base" class="te-input te-select"></select></label>
          <label class="te-checkbox"><input type="checkbox" id="te-override" /><span>Заменить эту базовую тему для всех</span></label>
          <div id="te-theme-panels" class="te-theme-panels"></div>
          <div class="te-field"><span>Добавить элемент</span><div class="te-add-grid" id="te-add">${addButtons}</div></div>
          <div class="te-field"><span>Слои (верхние сверху)</span><div id="te-layers" class="te-layer-list"></div></div>
        </aside>
        <div class="te-center">
          <div class="te-stage-area" id="te-stage-area">
            <div class="te-stage" id="te-stage">
              <div class="te-stage-inner theme-editor-stage" id="te-stage-inner">
                <div class="te-stage-layer" id="te-stage-layer"></div>
                <div class="te-selection hidden" id="te-selection">
                  <span class="te-selection-label" id="te-selection-label"></span>
                  <span class="te-handle" data-te-handle="se" title="Потяните, чтобы изменить размер"></span>
                </div>
              </div>
            </div>
          </div>
        </div>
        <aside class="te-props" id="te-props" aria-label="Свойства элемента"></aside>
      </div>
    </div>`;
}

function createSession(options) {
  const saved = new Map((options.themes || []).map((theme) => {
    const normalized = normalizeTheme(theme);
    return [normalized.id, cloneTheme(normalized)];
  }));
  const activeId = typeof options.activeTheme === 'string' && options.activeTheme.startsWith('custom:')
    ? options.activeTheme.slice('custom:'.length) : '';
  let draft;
  let dirty = false;
  if (activeId && saved.has(activeId)) {
    draft = cloneTheme(saved.get(activeId));
  } else if (saved.size > 0) {
    draft = cloneTheme(saved.values().next().value);
  } else {
    draft = normalizeTheme({ id: newThemeId(), name: 'Новая тема', base: EDITABLE_BASES[0], elements: [] });
    dirty = true;
  }
  let selectedId = null;
  let scale = 0.5;
  let drag = null;
  let disposed = false;
  let busy = false;
  let notice = null;
  let els = null;
  let resizeObserver = null;

  const isSaved = () => saved.has(draft.id);
  const selectedElement = () => draft.elements.find((element) => element.id === selectedId) || null;
  const themeChoices = () => [
    ...EDITABLE_BASES.map((base) => [base, `Базовая: ${BASE_LABELS[base] || base}`]),
    ...[...saved.values()]
      .filter((theme) => !(theme.override && EDITABLE_BASES.includes(theme.base)))
      .map((theme) => [customThemeChoice(theme.id), theme.name]),
  ];

  function updateStageBackground() {
    const base = EDITABLE_BASES.includes(draft.base) ? draft.base : EDITABLE_BASES[0];
    const image = new URL(`themes/${base}.jpg`, document.baseURI).href;
    els.stageInner.style.backgroundImage = `linear-gradient(rgba(2, 8, 6, 0.28), rgba(2, 8, 6, 0.28)), url("${image}")`;
    els.stageInner.style.backgroundSize = 'cover';
    els.stageInner.style.backgroundPosition = 'center';
  }

  function renderThemePanels() {
    els.themePanels.innerHTML = themePanelsHtml(draft);
  }

  function updateToolbar() {
    const options = [];
    if (!isSaved()) options.push(`<option value="__draft">${escapeHtml(draft.name || 'Новая тема')} (не сохранена)</option>`);
    for (const theme of saved.values()) options.push(`<option value="${escapeHtml(theme.id)}">${escapeHtml(theme.name)}</option>`);
    els.themeSelect.innerHTML = options.join('');
    els.themeSelect.value = isSaved() ? draft.id : '__draft';
    els.saveBtn.disabled = busy || (!dirty && isSaved());
    els.applyBtn.disabled = busy;
    els.deleteBtn.disabled = busy || !isSaved();
    els.newBtn.disabled = busy;
    let text = dirty ? 'Есть несохранённые изменения' : 'Сохранено';
    let tone = dirty ? 'is-dirty' : '';
    if (notice) {
      text = notice.text;
      tone = notice.tone === 'error' ? 'is-error' : '';
    }
    els.status.textContent = text;
    els.status.className = `te-status ${tone}`.trim();
  }

  function markDirty() {
    const shouldRefresh = !dirty || Boolean(notice);
    dirty = true;
    notice = null;
    if (shouldRefresh) updateToolbar();
  }

  function setNotice(text, tone = '') {
    notice = text ? { text, tone } : null;
    updateToolbar();
  }

  function renderBasics() {
    els.nameInput.value = draft.name;
    els.baseSelect.value = EDITABLE_BASES.includes(draft.base) ? draft.base : EDITABLE_BASES[0];
    els.override.checked = draft.override === true;
    els.nameInput.disabled = busy;
    els.baseSelect.disabled = busy;
    els.override.disabled = busy;
  }

  function renderLayers() {
    const rows = draft.elements.map((element, index) => ({ element, index })).reverse();
    if (rows.length === 0) {
      els.layers.innerHTML = '<p class="te-hint">Элементов пока нет. Добавьте прямоугольник, картинку, текст или кнопку.</p>';
      return;
    }
    els.layers.innerHTML = rows.map(({ element, index }) => `
      <div class="te-layer ${element.id === selectedId ? 'is-selected' : ''}" data-te-layer="${escapeHtml(element.id)}">
        <button type="button" class="te-layer-select" data-te-select="${escapeHtml(element.id)}" title="Выбрать слой">
          <span class="te-layer-type"></span><span class="te-layer-name">${escapeHtml(layerName(element))}</span>
        </button>
        <button type="button" class="te-layer-move" data-te-move="up" data-te-id="${escapeHtml(element.id)}" ${index === draft.elements.length - 1 ? 'disabled' : ''} aria-label="Выше" title="Выше">↑</button>
        <button type="button" class="te-layer-move" data-te-move="down" data-te-id="${escapeHtml(element.id)}" ${index === 0 ? 'disabled' : ''} aria-label="Ниже" title="Ниже">↓</button>
      </div>`).join('');
  }

  function updateSelection() {
    const element = selectedElement();
    if (!element) {
      els.selection.classList.add('hidden');
      return;
    }
    const box = elementBox(element);
    els.selection.classList.remove('hidden');
    els.selection.style.left = `${box.left}px`;
    els.selection.style.top = `${box.top}px`;
    els.selection.style.width = `${box.width}px`;
    els.selection.style.height = `${box.height}px`;
    els.selectionLabel.textContent = layerName(element);
  }

  function renderStage() {
    renderThemeLayer(els.stageLayer, normalizeTheme(draft), { interactive: false });
    els.stageInner.classList.toggle('is-replace-preview', draft.ui?.replace === true);
    updateSelection();
  }

  function syncImagePreview() {
    const element = selectedElement();
    const preview = byId('te-image-preview');
    if (!preview || !element || element.type !== 'image') return;
    const safe = safeThemeImage(element.style.src);
    preview.style.backgroundImage = safe ? `url("${safe.replace(/["\\]/g, '\\$&')}")` : '';
  }

  function renderProps() {
    const element = selectedElement();
    if (!element) {
      els.props.innerHTML = '<p class="te-hint">Выберите элемент на сцене или в списке слоёв, чтобы изменить его свойства. Перетаскивайте элементы мышью, размер меняйте за правый нижний угол.</p>';
      return;
    }
    els.props.innerHTML = propsHtml(element, themeChoices());
    syncImagePreview();
  }

  function renderAll() {
    updateStageBackground();
    renderBasics();
    renderThemePanels();
    updateToolbar();
    renderLayers();
    renderStage();
    renderProps();
  }

  function updateLayerLabel(element) {
    const nameNode = els.layers.querySelector(`[data-te-layer="${element.id}"] .te-layer-name`);
    if (nameNode) nameNode.textContent = layerName(element);
  }

  function selectElement(id) {
    const exists = id && draft.elements.some((element) => element.id === id);
    selectedId = exists ? id : null;
    renderLayers();
    renderProps();
    updateSelection();
  }

  function updateStageGeometry(element) {
    const box = elementBox(element);
    const node = els.stageLayer.querySelector(`[data-ft-id="${element.id}"]`);
    if (node) {
      node.style.left = `${box.left}px`;
      node.style.top = `${box.top}px`;
      node.style.width = `${box.width}px`;
      node.style.height = `${box.height}px`;
    }
    els.selection.style.left = `${box.left}px`;
    els.selection.style.top = `${box.top}px`;
    els.selection.style.width = `${box.width}px`;
    els.selection.style.height = `${box.height}px`;
  }

  function syncGeometryInputs(element, force) {
    for (const key of GEOMETRY_KEYS) {
      const input = els.props.querySelector(`[data-te-prop="${key}"]`);
      if (!input) continue;
      if (force || document.activeElement !== input) input.value = String(element[key]);
    }
  }

  function fitStage() {
    const width = els.stageArea.clientWidth - 16;
    const height = els.stageArea.clientHeight - 16;
    if (width <= 0 || height <= 0) return;
    scale = Math.max(0.15, Math.min(width / WINDOW_WIDTH, height / WINDOW_HEIGHT));
    els.stage.style.width = `${Math.round(WINDOW_WIDTH * scale)}px`;
    els.stage.style.height = `${Math.round(WINDOW_HEIGHT * scale)}px`;
    els.stageInner.style.transform = `scale(${scale})`;
  }

  function moveLayer(id, direction) {
    const index = draft.elements.findIndex((element) => element.id === id);
    const target = index + direction;
    if (index < 0 || target < 0 || target >= draft.elements.length) return;
    [draft.elements[index], draft.elements[target]] = [draft.elements[target], draft.elements[index]];
    markDirty();
    renderLayers();
    renderStage();
  }

  function addElement(type) {
    const element = constrainElement(createElement(type, draft.elements.length));
    draft.elements.push(element);
    selectedId = element.id;
    markDirty();
    renderLayers();
    renderStage();
    renderProps();
  }

  function validateDraft() {
    if (!draft.name.trim()) return 'Введите название темы.';
    let imageChars = 0;
    const bg = draft.background;
    if (bg.mode === 'image') {
      const raw = String(bg.src || '').trim();
      if (!raw) return 'Укажите адрес картинки фона (HTTPS) или выберите другой фон.';
      const safe = safeThemeImage(raw);
      if (!safe) return 'Картинка фона должна быть HTTPS-ссылкой.';
      if (safe.startsWith('data:')) imageChars += safe.length;
    }
    if (bg.mode === 'video' && !/^https:\/\/\S+$/i.test(String(bg.src || '').trim())) {
      return 'Видео фона должно быть HTTPS-ссылкой.';
    }
    for (const element of draft.elements) {
      if (element.type === 'image') {
        const raw = String(element.style.src || '').trim();
        if (!raw) continue;
        const safe = safeThemeImage(raw);
        if (!safe) return 'Картинка должна быть HTTPS-ссылкой или загруженным файлом PNG, JPEG, WebP или GIF до 1,7 МБ.';
        if (safe.startsWith('data:')) imageChars += safe.length;
      }
      if (imageChars > MAX_THEME_IMAGE_CHARS) return 'Суммарный размер загруженных картинок слишком большой. Уменьшите изображения.';
      if (element.type === 'button' && element.style.action === 'url' && !safeLinkUrl(String(element.style.actionValue || '').trim())) {
        return 'Укажите ссылку кнопки, начинающуюся с https:// или http://.';
      }
    }
    return '';
  }

  async function saveCurrent() {
    if (busy) return null;
    const error = validateDraft();
    if (error) {
      setNotice(error, 'error');
      return null;
    }
    const normalized = normalizeTheme(draft);
    busy = true;
    updateToolbar();
    try {
      const savedTheme = options.onSave ? await options.onSave(cloneTheme(normalized)) : normalized;
      const result = normalizeTheme(savedTheme ?? normalized);
      let uploadError = '';
      if (options.onUpload) {
        try {
          await options.onUpload(cloneTheme(result));
        } catch (err) {
          uploadError = String(err);
        }
      }
      saved.set(result.id, cloneTheme(result));
      draft = cloneTheme(result);
      dirty = false;
      notice = null;
      busy = false;
      renderAll();
      if (uploadError) setNotice(`Тема сохранена локально, но не на сервер: ${uploadError}`, 'error');
      return result;
    } catch (err) {
      busy = false;
      setNotice(`Не удалось сохранить: ${String(err)}`, 'error');
      return null;
    }
  }

  async function applyCurrent() {
    if (busy) return;
    let theme = draft;
    if (dirty || !isSaved()) {
      theme = await saveCurrent();
      if (!theme) return;
    }
    try {
      const applied = options.onApply ? await options.onApply(theme.id) : true;
      if (applied === false) setNotice('Тему не удалось применить: настройки не сохранились.', 'error');
      else setNotice('Тема применена.', '');
    } catch (err) {
      setNotice(`Не удалось применить: ${String(err)}`, 'error');
    }
  }

  async function publishCurrent() {
    if (busy) return;
    if (!options.onPublish) {
      setNotice('Публикация не настроена.', 'error');
      return;
    }
    if (dirty || !isSaved()) {
      const theme = await saveCurrent();
      if (!theme) return;
    }
    busy = true;
    notice = { text: 'Выгружаем темы на GitHub…', tone: '' };
    updateToolbar();
    try {
      const result = await options.onPublish([...saved.values()].map(cloneTheme));
      const published = Array.isArray(result?.published) ? result.published.length : saved.size;
      busy = false;
      setNotice(`Тем выгружено на GitHub: ${published}. Они появятся у всех игроков в следующей сборке лаунчера.`, '');
    } catch (err) {
      busy = false;
      setNotice(`Не удалось выгрузить: ${String(err)}`, 'error');
    }
  }

  async function deleteCurrent() {
    if (busy || !isSaved()) return;
    if (!window.confirm(`Удалить тему «${draft.name}»? Это действие нельзя отменить.`)) return;
    busy = true;
    updateToolbar();
    try {
      await options.onDelete?.(draft.id);
      saved.delete(draft.id);
      const next = saved.values().next().value;
      if (next) {
        draft = cloneTheme(next);
        dirty = false;
      } else {
        draft = normalizeTheme({ id: newThemeId(), name: 'Новая тема', base: draft.base, elements: [] });
        dirty = true;
      }
      selectedId = null;
      notice = null;
      busy = false;
      renderAll();
    } catch (err) {
      busy = false;
      setNotice(`Не удалось удалить: ${String(err)}`, 'error');
    }
  }

  function handleImageFile(file) {
    if (!file) return;
    if (!/^image\/(png|jpeg|webp|gif)$/.test(file.type)) {
      setNotice('Поддерживаются только PNG, JPEG, WebP и GIF.', 'error');
      return;
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      setNotice('Файл больше 1,7 МБ. Уменьшите изображение.', 'error');
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const element = selectedElement();
      if (!element || element.type !== 'image') return;
      element.style.src = String(reader.result || '');
      markDirty();
      renderStage();
      renderProps();
    };
    reader.onerror = () => setNotice('Не удалось прочитать файл.', 'error');
    reader.readAsDataURL(file);
  }

  function onPropEvent(event) {
    const input = event.target;
    if (!(input instanceof HTMLElement)) return;
    if (input.id === 'te-image-file') {
      if (event.type === 'change') handleImageFile(input.files?.[0]);
      return;
    }
    const key = input.dataset?.teProp;
    const element = selectedElement();
    if (!key || !element) return;
    if (input.dataset.teScope === 'meta') {
      if (key === 'name') {
        element.name = input.value.slice(0, 48);
        markDirty();
        updateLayerLabel(element);
        updateSelection();
      }
      return;
    }
    const type = element.type;
    const style = element.style;

    if (key === 'animType') {
      if (!element.animation) element.animation = { type: 'none', duration: 1.2, delay: 0, loop: false };
      element.animation.type = ANIMATION_TYPES.includes(input.value) ? input.value : 'none';
      markDirty();
      renderStage();
      renderProps();
      return;
    }
    if (key === 'animDuration' || key === 'animDelay') {
      if (input.value === '' || !Number.isFinite(Number(input.value))) return;
      if (!element.animation) element.animation = { type: 'none', duration: 1.2, delay: 0, loop: false };
      const isDuration = key === 'animDuration';
      const value = Number(input.value);
      element.animation[isDuration ? 'duration' : 'delay'] = isDuration
        ? Math.min(30, Math.max(0.1, Math.round(value * 10) / 10))
        : Math.min(10, Math.max(0, Math.round(value * 10) / 10));
      markDirty();
      renderStage();
      return;
    }
    if (key === 'animLoop') {
      if (!element.animation) element.animation = { type: 'none', duration: 1.2, delay: 0, loop: false };
      element.animation.loop = Boolean(input.checked);
      markDirty();
      renderStage();
      return;
    }
    if (key === 'anchor') {
      element.anchor = input.value;
      Object.assign(element, constrainElement(element));
      markDirty();
      renderStage();
      syncGeometryInputs(element, true);
      return;
    }
    if (GEOMETRY_KEYS.includes(key)) {
      if (input.value === '' || !Number.isFinite(Number(input.value))) {
        if (event.type === 'change') syncGeometryInputs(element, true);
        return;
      }
      element[key] = Math.round(Number(input.value));
      Object.assign(element, constrainElement(element));
      markDirty();
      updateStageGeometry(element);
      syncGeometryInputs(element, event.type === 'change');
      return;
    }
    if (key === 'opacity') {
      if (input.value === '' || !Number.isFinite(Number(input.value))) return;
      element.opacity = Math.min(100, Math.max(0, Number(input.value))) / 100;
      markDirty();
      renderStage();
      return;
    }
    if (key === 'action') {
      style.action = ACTION_TYPES.includes(input.value) ? input.value : 'none';
      style.actionValue = defaultActionValue(style.action, themeChoices().map(([value]) => value));
      markDirty();
      renderStage();
      renderProps();
      return;
    }
    if (key === 'actionValue') {
      style.actionValue = input.value;
      markDirty();
      return;
    }
    if (key === 'src' && type === 'image') {
      style.src = input.value;
      markDirty();
      renderStage();
      syncImagePreview();
      return;
    }
    if (key === 'text' && type === 'text') {
      style.text = input.value.slice(0, 300);
      markDirty();
      renderStage();
      return;
    }
    if (key === 'label' && type === 'button') {
      style.label = input.value.slice(0, 80);
      markDirty();
      renderStage();
      return;
    }
    if (key === 'shadow' && type === 'text') {
      style.shadow = Boolean(input.checked);
      markDirty();
      renderStage();
      return;
    }
    const numeric = NUMERIC_STYLE[type]?.[key];
    if (numeric) {
      if (input.value === '' || !Number.isFinite(Number(input.value))) return;
      style[key] = Math.min(numeric[1], Math.max(numeric[0], Math.round(Number(input.value))));
      markDirty();
      renderStage();
      return;
    }
    if (COLOR_STYLE[type]?.includes(key)) {
      style[key] = input.value;
      markDirty();
      renderStage();
      return;
    }
    const allowed = CHOICE_STYLE[type]?.[key];
    if (allowed) {
      style[key] = allowed.includes(input.value) ? input.value : allowed[0];
      markDirty();
      renderStage();
    }
  }

  function onThemeEvent(event) {
    const input = event.target;
    if (!(input instanceof HTMLElement)) return;
    const key = input.dataset?.teTheme;
    if (!key) return;
    const [, fieldName] = key.split('.');
    if (key.startsWith('background.')) {
      if (key === 'background.mode') {
        draft.background.mode = BACKGROUND_MODES.includes(input.value) ? input.value : 'base';
        markDirty();
        renderThemePanels();
      } else if (key === 'background.src') {
        draft.background.src = input.value.slice(0, 2048);
        markDirty();
      } else if (key === 'background.color1' || key === 'background.color2') {
        draft.background[fieldName] = input.value;
        markDirty();
      } else if (key === 'background.speed') {
        if (input.value === '' || !Number.isFinite(Number(input.value))) return;
        draft.background.speed = Math.min(60, Math.max(0.5, Number(input.value)));
        markDirty();
      } else if (key === 'background.dim') {
        if (input.value === '' || !Number.isFinite(Number(input.value))) return;
        draft.background.dim = Math.min(100, Math.max(0, Math.round(Number(input.value))));
        markDirty();
      } else if (key === 'background.opacity') {
        if (input.value === '' || !Number.isFinite(Number(input.value))) return;
        draft.background.opacity = Math.min(100, Math.max(0, Number(input.value))) / 100;
        markDirty();
      } else if (key === 'background.blur') {
        if (input.value === '' || !Number.isFinite(Number(input.value))) return;
        draft.background.blur = Math.min(40, Math.max(0, Math.round(Number(input.value))));
        markDirty();
      } else {
        return;
      }
      renderStage();
      return;
    }
    if (key.startsWith('ui.')) {
      const ui = draft.ui;
      if (fieldName === 'accent' || fieldName === 'accent2' || fieldName === 'highlight') {
        ui[fieldName] = input.value;
        markDirty();
      } else if (fieldName === 'replace') {
        ui.replace = Boolean(input.checked);
        markDirty();
      } else if (fieldName === 'navPosition') {
        if (!NAV_POSITIONS.includes(input.value)) return;
        ui.navPosition = input.value;
        markDirty();
      } else if (fieldName === 'highlightStrength') {
        if (input.value === '' || !Number.isFinite(Number(input.value))) return;
        ui.highlightStrength = Math.min(100, Math.max(0, Math.round(Number(input.value))));
        markDirty();
      } else if (fieldName === 'glow') {
        if (input.value === '' || !Number.isFinite(Number(input.value))) return;
        ui.glow = Math.min(60, Math.max(0, Math.round(Number(input.value))));
        markDirty();
      } else if (fieldName === 'navWidth') {
        if (input.value === '' || !Number.isFinite(Number(input.value))) return;
        ui.navWidth = Math.min(360, Math.max(140, Math.round(Number(input.value))));
        markDirty();
      } else if (fieldName === 'navOpacity' || fieldName === 'panelOpacity') {
        if (input.value === '' || !Number.isFinite(Number(input.value))) return;
        ui[fieldName] = Math.min(100, Math.max(0, Math.round(Number(input.value))));
        markDirty();
      } else if (fieldName === 'panelRadius') {
        if (input.value === '' || !Number.isFinite(Number(input.value))) return;
        ui.panelRadius = Math.min(40, Math.max(0, Math.round(Number(input.value))));
        markDirty();
      } else {
        return;
      }
      renderStage();
    }
  }

  function onWindowPointerMove(event) {
    if (!drag) return;
    const dx = (event.clientX - drag.startX) / scale;
    const dy = (event.clientY - drag.startY) / scale;
    if (!drag.moved) {
      if (Math.abs(dx) < 1.5 && Math.abs(dy) < 1.5) return;
      drag.moved = true;
    }
    const element = drag.element;
    if (drag.mode === 'drag') {
      element.x = Math.round(drag.x + dx);
      element.y = Math.round(drag.y + dy);
    } else {
      element.width = Math.round(drag.width + dx);
      element.height = Math.round(drag.height + dy);
    }
    Object.assign(element, constrainElement(element));
    markDirty();
    updateStageGeometry(element);
    syncGeometryInputs(element, false);
  }

  function onWindowPointerUp() {
    if (!drag) return;
    const { element, moved } = drag;
    drag = null;
    if (moved) {
      syncGeometryInputs(element, true);
      renderLayers();
    }
  }

  function onStagePointerDown(event) {
    if (event.button !== 0) return;
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    const handle = target.closest('[data-te-handle]');
    const node = target.closest('[data-ft-id]');
    let element = null;
    if (handle) {
      element = selectedElement();
      if (!element) return;
      drag = { mode: 'resize', element, startX: event.clientX, startY: event.clientY, width: element.width, height: element.height, moved: false };
    } else if (node) {
      selectElement(node.dataset.ftId);
      element = selectedElement();
      if (!element) return;
      drag = { mode: 'drag', element, startX: event.clientX, startY: event.clientY, x: element.x, y: element.y, moved: false };
    } else {
      if (selectedId) selectElement(null);
      return;
    }
    event.preventDefault();
  }

  function confirmDiscard() {
    return !dirty || window.confirm('Несохранённые изменения темы будут потеряны. Закрыть редактор?');
  }

  function onKeydownCapture(event) {
    if (event.key !== 'Escape') return;
    if (!confirmDiscard()) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }

  function onClickCapture(event) {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    if (!target.closest('#btn-glass-close') && target.id !== 'glass-modal') return;
    if (!confirmDiscard()) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }

  function teardown() {
    if (disposed) return;
    disposed = true;
    resizeObserver?.disconnect();
    window.removeEventListener('pointermove', onWindowPointerMove);
    window.removeEventListener('pointerup', onWindowPointerUp);
    window.removeEventListener('pointercancel', onWindowPointerUp);
    document.removeEventListener('keydown', onKeydownCapture, true);
    document.removeEventListener('click', onClickCapture, true);
    drag = null;
  }

  function mount() {
    els = {
      root: document.querySelector('#glass-modal-body .te-root'),
      themeSelect: byId('te-theme-select'),
      newBtn: byId('te-new'),
      saveBtn: byId('te-save'),
      applyBtn: byId('te-apply'),
      deleteBtn: byId('te-delete'),
      publishBtn: byId('te-publish'),
      status: byId('te-status'),
      nameInput: byId('te-name'),
      baseSelect: byId('te-base'),
      override: byId('te-override'),
      themePanels: byId('te-theme-panels'),
      add: byId('te-add'),
      layers: byId('te-layers'),
      stageArea: byId('te-stage-area'),
      stage: byId('te-stage'),
      stageInner: byId('te-stage-inner'),
      stageLayer: byId('te-stage-layer'),
      selection: byId('te-selection'),
      selectionLabel: byId('te-selection-label'),
      props: byId('te-props'),
    };
    if (!els.root) return;

    els.baseSelect.innerHTML = EDITABLE_BASES.map((base) => `<option value="${base}">${escapeHtml(BASE_LABELS[base] || base)}</option>`).join('');

    els.themeSelect.addEventListener('change', () => {
      const value = els.themeSelect.value;
      if (value === '__draft' || value === draft.id) return;
      if (dirty && !window.confirm('Несохранённые изменения будут потеряны. Продолжить?')) {
        els.themeSelect.value = isSaved() ? draft.id : '__draft';
        return;
      }
      const theme = saved.get(value);
      if (!theme) return;
      draft = cloneTheme(theme);
      dirty = false;
      selectedId = null;
      notice = null;
      renderAll();
    });
    els.newBtn.addEventListener('click', () => {
      if (busy) return;
      if (dirty && !window.confirm('Несохранённые изменения будут потеряны. Создать новую тему?')) return;
      draft = normalizeTheme({ id: newThemeId(), name: 'Новая тема', base: EDITABLE_BASES.includes(draft.base) ? draft.base : EDITABLE_BASES[0], elements: [] });
      dirty = true;
      selectedId = null;
      notice = null;
      renderAll();
    });
    els.saveBtn.addEventListener('click', () => { saveCurrent(); });
    els.applyBtn.addEventListener('click', () => { applyCurrent(); });
    els.deleteBtn.addEventListener('click', () => { deleteCurrent(); });
    els.publishBtn.addEventListener('click', () => { publishCurrent(); });
    els.override.addEventListener('change', () => {
      draft.override = els.override.checked;
      markDirty();
    });
    els.nameInput.addEventListener('input', () => {
      draft.name = els.nameInput.value.slice(0, 48);
      markDirty();
      updateToolbar();
    });
    els.nameInput.addEventListener('change', () => {
      draft.name = els.nameInput.value.trim().slice(0, 48) || 'Моя тема';
      els.nameInput.value = draft.name;
      markDirty();
      updateToolbar();
    });
    els.baseSelect.addEventListener('change', () => {
      draft.base = EDITABLE_BASES.includes(els.baseSelect.value) ? els.baseSelect.value : EDITABLE_BASES[0];
      markDirty();
      updateStageBackground();
      renderStage();
    });
    els.add.addEventListener('click', (event) => {
      const button = event.target.closest?.('[data-te-add]');
      if (!button || busy) return;
      addElement(button.dataset.teAdd);
    });
    els.layers.addEventListener('click', (event) => {
      const selectButton = event.target.closest?.('[data-te-select]');
      if (selectButton) {
        selectElement(selectButton.dataset.teSelect);
        return;
      }
      const moveButton = event.target.closest?.('[data-te-move]');
      if (moveButton && !moveButton.disabled) moveLayer(moveButton.dataset.teId, moveButton.dataset.teMove === 'up' ? 1 : -1);
    });
    els.props.addEventListener('input', onPropEvent);
    els.props.addEventListener('change', onPropEvent);
    els.themePanels.addEventListener('input', onThemeEvent);
    els.themePanels.addEventListener('change', onThemeEvent);
    els.stage.addEventListener('pointerdown', onStagePointerDown);
    window.addEventListener('pointermove', onWindowPointerMove);
    window.addEventListener('pointerup', onWindowPointerUp);
    window.addEventListener('pointercancel', onWindowPointerUp);
    document.addEventListener('keydown', onKeydownCapture, true);
    document.addEventListener('click', onClickCapture, true);
    resizeObserver = new ResizeObserver(() => fitStage());
    resizeObserver.observe(els.stageArea);

    renderAll();
    fitStage();
    requestAnimationFrame(fitStage);
  }

  return { html: shellHtml(), mount, teardown };
}

/** Открывает редактор в широком стеклянном окне. Возвращает false, если окно не открылось. */
export function openThemeEditor(options = {}) {
  cleanup?.();
  const session = createSession(options);
  cleanup = session.teardown;
  openGlassModal({ title: 'Редактор тем', html: session.html, wide: true, kind: 'theme-editor', onClose: session.teardown });
  session.mount();
  return true;
}
