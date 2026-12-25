'use strict';
/* Santé (static/js/sante.js) : ce que le téléphone envoie, et quand il se tait. */
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const SRC = fs.readFileSync(path.join(__dirname, '../../static/js/sante.js'), 'utf8');

function lancer({ compte = 'moi', stock = {}, natif = true, plugin = true, chemin = '/accueil', statut = 200, rep = {}, lire } = {}) {
  const envois = [], lectures = [], toasts = [];
  const localStorage = {
    getItem: (k) => (k in stock ? stock[k] : null),
    setItem: (k, v) => { stock[k] = String(v); },
    removeItem: (k) => { delete stock[k]; },
  };
  const Sante = { lire: lire || ((o) => { lectures.push(o); return Promise.resolve({ pas: [{ date: 'd', pas: 1 }], exercices: [] }); }) };
  const window = {
    Capacitor: natif ? { isNativePlatform: () => true, Plugins: plugin ? { Sante } : {} } : undefined,
    showToast: (m) => toasts.push(m),
  };
  const document = {
    currentScript: { getAttribute: () => compte }, getElementById: () => null,
    addEventListener() {}, querySelectorAll: () => [],
  };
  const fetch = (url, o) => {
    envois.push({ url, corps: JSON.parse(o.body) });
    return Promise.resolve({ ok: statut === 200, status: statut, json: () => Promise.resolve(rep) });
  };
  vm.runInNewContext(SRC, { window, document, localStorage, fetch, location: { pathname: chemin }, Date, JSON, Promise, Number, String, Error });
  return new Promise((ok) => setTimeout(() => ok({ envois, lectures, toasts, stock }), 5));
}

module.exports = ({ test, assert }) => {
  test('santé : rien sur le web, ni sans le module, ni avant la connexion', async () => {
    for (const cas of [{ natif: false }, { plugin: false }, { stock: {} }]) {
      const r = await lancer({ stock: { sante_compte: 'moi' }, ...cas });
      assert.equal(r.envois.length + r.lectures.length, 0);
    }
  });

  test('santé : un autre compte sur le même téléphone ne lit rien', async () => {
    const r = await lancer({ compte: 'ami', stock: { sante_compte: 'moi' } });
    assert.equal(r.lectures.length, 0);
    assert.equal(r.envois.length, 0);
  });

  test('santé : connecté, il lit et envoie, puis se tait un quart d’heure', async () => {
    const stock = { sante_compte: 'moi' };
    const r = await lancer({ stock, rep: { nouveaux: 2 } });
    assert.equal(r.envois[0].url, '/sante/synchro');
    assert.deepEqual(r.envois[0].corps, { pas: [{ date: 'd', pas: 1 }], exercices: [], pesees: [] });
    assert.deepEqual({ ...r.lectures[0] }, { jours: 7, poids: false });
    assert.match(r.toasts[0], /2 exercices/);
    assert.equal((await lancer({ stock })).envois.length, 0);
    stock.sante_synchro = String(Date.now() - 16 * 60 * 1000);
    assert.equal((await lancer({ stock })).envois.length, 1);
  });

  test('santé : le poids ne se lit que s’il a été accepté', async () => {
    const r = await lancer({ stock: { sante_compte: 'moi', sante_poids: '1' } });
    assert.equal(r.lectures[0].poids, true);
  });

  test('santé : rien pendant la saisie de séance', async () => {
    const r = await lancer({ stock: { sante_compte: 'moi' }, chemin: '/seance/Push' });
    assert.equal(r.lectures.length, 0);
  });

  test('santé : accord retiré ailleurs (409), le téléphone oublie', async () => {
    const r = await lancer({ stock: { sante_compte: 'moi' }, statut: 409 });
    assert.equal(r.stock.sante_compte, undefined);
  });

  test('santé : un échec ne bloque pas le prochain essai', async () => {
    const r = await lancer({ stock: { sante_compte: 'moi' }, lire: () => Promise.reject(new Error('x')) });
    assert.equal(r.stock.sante_compte, 'moi');
    assert.equal(r.stock.sante_synchro, undefined);
  });
};
