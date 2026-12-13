/** Вход по лицензии Microsoft (Mojang): код устройства с экрана, страница Microsoft в браузере. */

const byId = (id) => document.getElementById(id);

/** @param {{ accountType?: string, msUuid?: string }} config @returns {boolean} вошёл ли игрок по лицензии */
export function isMsSignedIn(config) {
  return config.accountType === 'microsoft' && Boolean(config.msUuid);
}

/** @param {{ code?: string, title?: string, message?: string }} error @returns {string} короткая подпись под формой */
export function msErrorText(error) {
  return error?.message || error?.title || String(error);
}

/** Форма видна, пока игрок не вошёл; после входа — его ник и кнопка «Выйти». */
export function renderMsBox(config) {
  const signedIn = isMsSignedIn(config);
  byId('ms-login-box').classList.toggle('hidden', signedIn);
  byId('ms-signed').classList.toggle('hidden', !signedIn);
  byId('ms-signed-name').textContent = config.msUsername || '';
}

/**
 * @param {{ invoke: (command: string, args?: object) => Promise<any>,
 *           listen: ((event: string, handler: (e: { payload: any }) => void) => Promise<any>) | null,
 *           openUrl: (url: string) => Promise<void>,
 *           onChange: (config: object) => void, notify: (text: string) => void }} hooks
 */
export function bindMsAccount({ invoke, listen, openUrl, onChange, notify }) {
  let verificationUri = '';
  const deviceBox = byId('ms-device');

  function hideDevice() {
    deviceBox.classList.add('hidden');
    byId('btn-ms-login').disabled = false;
  }

  // Результат приходит событием: вход в браузере может занять время.
  listen?.('ms:login-done', (event) => {
    hideDevice();
    onChange(event.payload);
    notify(`Вход выполнен: ${event.payload.msUsername}`);
  });
  listen?.('ms:login-failed', (event) => {
    hideDevice();
    notify(msErrorText(event.payload));
  });

  byId('btn-ms-login').addEventListener('click', async () => {
    const button = byId('btn-ms-login');
    button.disabled = true;
    try {
      const available = await invoke('ms_login_available');
      if (!available) {
        notify('Вход через Microsoft ещё не настроен в этой сборке лаунчера');
        return;
      }
      const device = await invoke('ms_login_start');
      verificationUri = device.verificationUri;
      byId('ms-code').textContent = device.userCode;
      byId('ms-uri').textContent = device.verificationUri;
      deviceBox.classList.remove('hidden');
    } catch (error) {
      notify(msErrorText(error));
    } finally {
      if (deviceBox.classList.contains('hidden')) button.disabled = false;
    }
  });

  byId('btn-ms-open').addEventListener('click', () => {
    if (verificationUri) openUrl(verificationUri);
  });

  byId('btn-ms-cancel').addEventListener('click', async () => {
    try {
      await invoke('ms_login_cancel');
    } catch {
      // Отмена уже могла завершиться сама — это не ошибка для игрока.
    }
    hideDevice();
  });

  byId('btn-ms-logout').addEventListener('click', async () => {
    try {
      onChange(await invoke('ms_logout'));
      notify('Вы вышли из Microsoft');
    } catch (error) {
      notify(msErrorText(error));
    }
  });
}
