// Pasted into the browser console on photos.google.com. Looks up the fingerprints below and, only when you click,
// moves the matches to Google's trash. Uses Google Photos' undocumented web requests, as worked out by
// https://github.com/xob0t/Google-Photos-Toolkit (MIT), so it may stop working if Google changes them.
(() => {
  /** @type {string[]} */
  const HASHES = [
    /*HASHES*/
  ];
  /** @type {Record<string, string>} */
  const G = Reflect.get(window, 'WIZ_global_data') ?? {}; // what Google's page knows about the signed-in account
  const SAVED = 'photo-cull-trashed',
    BATCH = 50;
  if (location.hostname !== 'photos.google.com' || !G.SNlM0e) return alert('Open photos.google.com and sign in first.');
  document.getElementById('photo-cull')?.remove();

  /** @typedef {{ key: string, time: number }} Item */

  /** @param {number} ms */
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  /**
   * @template T
   * @param {T[]} a
   * @param {number} n
   */
  const chunks = (a, n) => Array.from({ length: Math.ceil(a.length / n) }, (_, i) => a.slice(i * n, i * n + n));
  /** @type {() => string[]} */
  const saved = () => JSON.parse(localStorage.getItem(SAVED) || '[]');
  /** @param {string[]} keys */
  const save = (keys) => localStorage.setItem(SAVED, JSON.stringify([...new Set(keys)]));

  /**
   * Google's answers are nested lists without names, so they can't be typed.
   * @param {string} id
   * @param {unknown[]} data
   * @returns {Promise<any>}
   */
  async function rpc(id, data) {
    const query = new URLSearchParams({
      rpcids: id,
      'source-path': location.pathname,
      'f.sid': G.FdrFJe,
      bl: G.cfb2h,
      pageId: 'none',
      rt: 'c',
    });
    const body = new URLSearchParams({
      'f.req': JSON.stringify([[[id, JSON.stringify(data), null, 'generic']]]),
      at: G.SNlM0e,
    });
    for (let attempt = 1; ; attempt++) {
      try {
        const res = await fetch(`https://photos.google.com${G.eptZe}data/batchexecute?${query}`, {
          method: 'POST',
          credentials: 'include',
          body,
        });
        if (!res.ok) throw Error(`Google answered ${res.status}`);
        const line = (await res.text()).split('\n').find((l) => l.includes('wrb.fr'));
        const payload = line && JSON.parse(line)[0][2];
        if (!payload) throw Error('Google sent an answer this script does not understand');
        return JSON.parse(payload);
      } catch (e) {
        if (attempt === 3) throw e;
        await wait(2000 * attempt);
      }
    }
  }

  async function trashKeys() {
    /** @type {Set<string>} */
    const keys = new Set();
    let page = null;
    do {
      const r = await rpc('zy0IHe', [page]);
      for (const item of r[0] || []) keys.add(item[3]);
      page = r[1];
    } while (page);
    return keys;
  }

  /** @type {Item[] | null} */
  let found = null; // in the library and not yet in the trash

  async function check() {
    found = null;
    const wanted = new Set(HASHES);
    /** @type {Map<string, number>} */
    const hits = new Map();
    for (const [i, part] of chunks(HASHES, 100).entries()) {
      say(`Looking up ${Math.min((i + 1) * 100, HASHES.length)} of ${HASHES.length}...`);
      for (const [hash, item] of (await rpc('swbisb', [part, null, 3, 0]))[0] || []) {
        if (wanted.has(hash) && item?.[3]) hits.set(item[3], item[2]); // ignore anything that was not asked for
      }
      await wait(300);
    }
    say('Checking the trash...');
    const trashed = await trashKeys();
    found = [...hits].filter(([key]) => !trashed.has(key)).map(([key, time]) => ({ key, time }));
    say(
      `${HASHES.length} files looked up. ${found.length} are in your library, ${hits.size - found.length} already in the trash, ` +
        `${HASHES.length - hits.size} not found. Nothing was changed.`,
    );
  }

  /** @param {number} limit */
  async function trash(limit) {
    if (!found) return;
    const todo = found.slice(0, limit);
    if (
      !todo.length ||
      !confirm(
        `Move ${todo.length} items to Google Photos' trash?\n\nPhones that back up to this account may delete their copies too.`,
      )
    )
      return;
    let sent = 0;
    for (const part of chunks(todo, BATCH)) {
      const keys = part.map((x) => x.key);
      save([...saved(), ...keys]); // noted first, so "Put back" also covers a batch that fails halfway
      await rpc('XwAOJf', [null, 1, keys, 3]);
      sent += keys.length;
      found = found.slice(keys.length);
      say(`Moved ${sent} of ${todo.length}...`);
      await wait(1000);
    }
    say('Confirming with Google...');
    await wait(2000);
    const now = await trashKeys(),
      ok = todo.filter((x) => now.has(x.key)).length;
    say(
      `${ok} of ${todo.length} confirmed in the trash. ${found.length} left to do.` +
        (todo.length <= 10 ? `\nTaken on: ${todo.map((x) => new Date(x.time).toLocaleDateString()).join(', ')}` : ''),
    );
  }

  async function putBack() {
    const now = await trashKeys(),
      keys = saved().filter((k) => now.has(k));
    if (!keys.length) return say('Nothing from this tool is in the trash.');
    if (!confirm(`Restore the ${keys.length} items this tool moved to the trash?`)) return;
    let done = 0;
    for (const part of chunks(keys, BATCH)) {
      await rpc('XwAOJf', [null, 3, part, 2]);
      done += part.length;
      say(`Restored ${done} of ${keys.length}...`);
      await wait(1000);
    }
    found = null;
    say(`Restored ${keys.length} items.`);
  }

  // built without innerHTML, which Google's page blocks
  /**
   * @template {keyof HTMLElementTagNameMap} K
   * @param {K} tag
   * @param {string} text
   */
  const el = (tag, text, style = '') => Object.assign(document.createElement(tag), { textContent: text, style });
  const box = el(
    'div',
    '',
    'position:fixed;right:20px;bottom:20px;z-index:99999;width:360px;padding:16px;background:#fff;color:#222;' +
      'border:2px solid #444;border-radius:8px;font:14px/1.5 system-ui;box-shadow:0 4px 20px #0006',
  );
  box.id = 'photo-cull';
  const status = el('p', 'Start with "Check". It changes nothing.', 'white-space:pre-line;margin:8px 0');
  status.id = 'photo-cull-status';
  /** @param {string} t */
  const say = (t) => {
    status.textContent = t;
  };
  /** @type {{ b: HTMLButtonElement, enabled: () => boolean }[]} */
  const buttons = [];
  /**
   * @param {string} text
   * @param {() => unknown} run
   * @param {() => boolean} enabled
   */
  const button = (text, run, enabled) => {
    const b = el('button', text, 'margin:4px 6px 0 0;padding:6px 12px;font:inherit');
    b.onclick = async () => {
      buttons.forEach((x) => {
        x.b.disabled = true;
      });
      try {
        await run();
      } catch (/** @type {any} */ e) {
        found = null;
        say(`Stopped: ${e.message}. Click Check to see where things stand.`);
      }
      update();
    };
    buttons.push({ b, enabled });
    box.append(b);
  };
  const update = () =>
    buttons.forEach((x) => {
      x.b.disabled = !x.enabled();
    });
  box.append(el('b', `photo-cull: ${G.oPEP7c || 'this account'}`), status);
  button('Check', check, () => true);
  button(
    'Trash 10',
    () => trash(10),
    () => !!found?.length,
  );
  button(
    'Trash all',
    () => trash(Infinity),
    () => !!found?.length && saved().length > 0,
  ); // only after a trial of 10
  button('Put back', putBack, () => saved().length > 0);
  button(
    'Close',
    () => box.remove(),
    () => true,
  );
  update();
  document.body.append(box);
})();
