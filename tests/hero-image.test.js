import assert from 'node:assert/strict';
import { test } from 'node:test';
import { setHeroImage } from '../src/hero-image.js';

function fakeHero() {
  const props = new Map();
  return {
    props,
    style: { setProperty: (name, value) => props.set(name, value) },
  };
}

test('setHeroImage сразу ставит баннер сборки', () => {
  const hero = fakeHero();
  let probe;
  setHeroImage(hero, 'http://host/banners/a.webp', 'http://host/baner.webp', {
    createImage: () => { probe = {}; return probe; },
  });
  assert.equal(hero.props.get('--hero-image'), 'url("http://host/banners/a.webp")');
  assert.equal(probe.src, 'http://host/banners/a.webp');
});

test('setHeroImage при ошибке загрузки возвращает запасной baner.webp', () => {
  const hero = fakeHero();
  let probe;
  setHeroImage(hero, 'http://host/banners/missing.webp', 'http://host/baner.webp', {
    createImage: () => { probe = {}; return probe; },
  });
  probe.onerror();
  assert.equal(hero.props.get('--hero-image'), 'url("http://host/baner.webp")');
});

test('setHeroImage не перетирает новый баннер старой ошибкой', () => {
  const hero = fakeHero();
  const probes = [];
  const createImage = () => { const probe = {}; probes.push(probe); return probe; };
  setHeroImage(hero, 'http://host/banners/first.webp', 'http://host/baner.webp', { createImage });
  setHeroImage(hero, 'http://host/banners/second.webp', 'http://host/baner.webp', { createImage });
  probes[0].onerror();
  assert.equal(hero.props.get('--hero-image'), 'url("http://host/banners/second.webp")');
  probes[1].onerror();
  assert.equal(hero.props.get('--hero-image'), 'url("http://host/baner.webp")');
});

test('setHeroImage не проверяет запасную картинку повторно', () => {
  const hero = fakeHero();
  let created = 0;
  setHeroImage(hero, 'http://host/baner.webp', 'http://host/baner.webp', {
    createImage: () => { created += 1; return {}; },
  });
  assert.equal(created, 0);
  assert.equal(hero.props.get('--hero-image'), 'url("http://host/baner.webp")');
});
