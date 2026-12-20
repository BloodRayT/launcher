// Превращает темы, опубликованные из редактора (published-themes/*.json), в модуль фронтенда.
// Запускается перед сборкой лаунчера, чтобы темы попали в релиз для всех игроков.
import { existsSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';

const sourceDir = new URL('../published-themes/', import.meta.url);
const target = new URL('../src/bundled-themes.js', import.meta.url);

let themes = [];
let skipped = 0;
if (existsSync(sourceDir)) {
  const files = readdirSync(sourceDir).filter((name) => name.endsWith('.json')).sort();
  for (const file of files) {
    try {
      const theme = JSON.parse(readFileSync(new URL(file, sourceDir), 'utf8'));
      if (theme && typeof theme === 'object' && typeof theme.id === 'string' && theme.id !== 'emerald') {
        themes.push(theme);
      } else {
        skipped += 1;
      }
    } catch {
      skipped += 1;
    }
  }
}

const output = `// Файл создаётся scripts/bundle-themes.mjs из published-themes/*.json — не редактируйте вручную.\nexport const BUNDLED_THEMES = ${JSON.stringify(themes, null, 2)};\n`;
writeFileSync(target, output, 'utf8');
console.log(`Тем для сборки: ${themes.length}${skipped ? `, пропущено битых: ${skipped}` : ''}`);
