import assert from 'node:assert/strict';
import { test } from 'node:test';
import { isMsSignedIn, msErrorText } from '../src/ms-account.js';

test('Microsoft account counts as signed in only with a saved licensed profile', () => {
  assert.equal(isMsSignedIn({ accountType: 'microsoft', msUuid: 'abc' }), true);
  assert.equal(isMsSignedIn({ accountType: 'microsoft', msUuid: '' }), false);
  assert.equal(isMsSignedIn({ accountType: 'ely', msUuid: 'abc' }), false);
  assert.equal(isMsSignedIn({ accountType: 'offline', msUuid: 'abc' }), false);
});

test('Microsoft login errors read like hints under the form', () => {
  assert.equal(msErrorText({ message: 'Код истёк.' }), 'Код истёк.');
  assert.equal(msErrorText({ title: 'Вход не удался' }), 'Вход не удался');
  assert.equal(msErrorText('сетевая ошибка'), 'сетевая ошибка');
});
