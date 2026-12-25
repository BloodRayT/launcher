/** 3D-модель персонажа в правой панели (skinview3d из src/vendor). */
import { isSkinSize } from './utils.js';

export const DEFAULT_SKIN = 'skins/ice-boy.png';

/** @param {File} file PNG со скином @returns {Promise<string>} data URL, если это текстура скина */
export function readSkinFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('Файл не прочитан.'));
    reader.onload = () => {
      if (!String(reader.result).startsWith('data:image/png')) {
        reject(new Error('Это не PNG-картинка.'));
        return;
      }
      const image = new Image();
      image.onerror = () => reject(new Error('Это не PNG-картинка.'));
      image.onload = () => (isSkinSize(image.width, image.height)
        ? resolve(reader.result)
        : reject(new Error(`Картинка ${image.width}×${image.height}, а скин Minecraft — 64×64 или 64×32.`)));
      image.src = reader.result;
    };
    reader.readAsDataURL(file);
  });
}

const POSES = Object.freeze({
  idle: (lib) => new lib.IdleAnimation(),
  wave: (lib) => new lib.WaveAnimation(),
  walk: (lib) => new lib.WalkingAnimation(),
});

/**
 * @param {{ canvas: HTMLCanvasElement, fallback: HTMLElement }} elements
 * @returns {null | { setSkin(src: string): Promise<void>, setPose(name: string): void, setName(name: string): void }}
 *   null, если WebGL или библиотека недоступны: тогда показывается подсказка.
 */
export function createSkinStage({ canvas, fallback }) {
  const lib = window.skinview3d;
  const stage = canvas.parentElement;
  let viewer;
  try {
    viewer = new lib.SkinViewer({ canvas, width: stage.clientWidth || 240, height: stage.clientHeight || 300 });
  } catch {
    fallback.classList.remove('hidden');
    return null;
  }
  viewer.fov = 38;
  window.__viewer = viewer; // отладочный хук: состояние сцены для проб/тестов
  let motion = true;
  // В теме «Янтарь» сцена персонажа — «кабинет» stage.png (300 px): модель вписана целиком
  // с именем над головой и не вращается автоматически (персонаж стоит анфас, как в макете).
  const fitZoom = () => {
    const amber = document.documentElement.dataset.theme === 'amber';
    viewer.zoom = amber ? 0.74 : 0.7;
    viewer.autoRotate = !amber && motion;
    // REF: персонаж стоит на ~14 px ниже относительно фона stage — смещение камеры
    // и цели вместе (без наклона), иначе персонаж «висит» выше подиума.
    const y = amber ? 3.1 : 0;
    viewer.camera.position.setY(y);
    if (viewer.controls.target) viewer.controls.target.setY(y);
  };
  fitZoom();
  new MutationObserver(fitZoom).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  viewer.autoRotateSpeed = 0.55;
  viewer.controls.enableZoom = false;
  viewer.controls.enablePan = false;
  viewer.animation = POSES.idle(lib);

  new ResizeObserver(() => viewer.setSize(stage.clientWidth, stage.clientHeight)).observe(stage);
  // Свёрнутое окно не должно тратить видеокарту на анимацию.
  document.addEventListener('visibilitychange', () => {
    viewer.renderPaused = document.hidden;
  });

  return {
    async setSkin(src) {
      await viewer.loadSkin(src, { model: 'auto-detect' });
    },
    /** @param {string | null} src плащ 64×32 или null, чтобы снять */
    async setCape(src) {
      if (src) await viewer.loadCape(src);
      else viewer.loadCape(null);
    },
    /** Без анимаций персонаж стоит на месте, но его по-прежнему можно вращать мышью. */
    setMotion(on) {
      motion = on;
      viewer.autoRotate = on && document.documentElement.dataset.theme !== 'amber';
      if (viewer.animation) viewer.animation.paused = !on;
    },
    setPose(name) {
      viewer.animation = (POSES[name] ?? POSES.idle)(lib);
      viewer.animation.paused = !motion;
    },
    setName(name) {
      if (!name) {
        viewer.nameTag = null;
        return;
      }
      // Серифный шрифт и LINEAR-фильтр: имя на макете — гладкий жирный сериф без «ступенек».
      // paint() бандла каждый раз создаёт НОВУЮ текстуру с NEAREST-фильтрами — фильтруем обёрткой прототипа.
      const NTO = lib.NameTagObject;
      if (!NTO.prototype.__smoothPainted) {
        const origPaint = NTO.prototype.paint;
        NTO.prototype.paint = function (...paintArgs) {
          origPaint.apply(this, paintArgs);
          const map = this.textMaterial && this.textMaterial.map;
          if (!map) return;
          map.magFilter = 1004; // THREE.LinearFilter
          map.minFilter = 1008; // THREE.LinearMipmapLinearFilter
          map.generateMipmaps = true;
          map.needsUpdate = true;
        };
        NTO.prototype.__smoothPainted = true;
      }
      const tag = new NTO(name, {
        font: 'bold 48px "Times New Roman", Times, serif',
        backgroundStyle: 'rgba(0,0,0,0)',
        textStyle: '#e9d8ba',
      });
      // На макете имя — гладкий DOM-сериф: WebGL-текстура при минификации даёт «ступеньки»,
      // поэтому в amber показываем текстовый оверлей, а WebGL-тег прячем.
      let ov = document.getElementById('stage-name-overlay');
      if (!ov) {
        ov = document.createElement('div');
        ov.id = 'stage-name-overlay';
        ov.style.position = 'fixed';
        ov.style.left = '1102px';
        ov.style.top = '318px';
        document.body.appendChild(ov);
      }
      ov.textContent = name;
      const applyNametagTheme = () => {
        const amber = document.documentElement.getAttribute('data-theme') === 'amber';
        // observer может держать замыкание на устаревшем tag — берём текущий viewer.nameTag
        const nt = viewer.nameTag;
        if (nt) nt.visible = !amber;
        ov.style.display = amber ? 'block' : 'none';
      };
      applyNametagTheme();
      if (!document.documentElement.__nametagObs) {
        document.documentElement.__nametagObs = true;
        new MutationObserver(applyNametagTheme).observe(document.documentElement, {
          attributes: true,
          attributeFilter: ['data-theme'],
        });
      }
      viewer.nameTag = tag;
    },
  };
}
