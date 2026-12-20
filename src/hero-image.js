/** Картинка баннера в hero: абсолютный URL и запасная картинка, если баннер сборки не загрузился. */

let requestId = 0;

/**
 * @param {HTMLElement} hero
 * @param {string} banner абсолютный URL баннера сборки
 * @param {string} fallback абсолютный URL запасной картинки
 * @param {{ createImage?: () => HTMLImageElement }} [options]
 */
export function setHeroImage(hero, banner, fallback, { createImage = () => new Image() } = {}) {
  const request = ++requestId;
  hero.style.setProperty('--hero-image', `url("${banner}")`);
  if (banner === fallback) return;
  const probe = createImage();
  probe.onerror = () => {
    // Пока картинка грузилась, сборку могли переключить — не перетираем новый баннер.
    if (request === requestId) hero.style.setProperty('--hero-image', `url("${fallback}")`);
  };
  probe.src = banner;
}
