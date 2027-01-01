// The review page: ticking pictures, the buttons in the footer and the full-screen viewer.
// The server puts what this needs in data- attributes; see review.html.
// Plain JavaScript, so there is no build step. The types in the comments are checked by `mise run lint`.

/**
 * @template {HTMLElement} [T=HTMLElement]
 * @param {string} selector
 * @param {ParentNode} root
 * @returns {T[]}
 */
const $ = (selector, root = document) => [.../** @type {NodeListOf<T>} */ (root.querySelectorAll(selector))];
const $inputs = /** @type {typeof $<HTMLInputElement>} */ ($);
const $buttons = /** @type {typeof $<HTMLButtonElement>} */ ($);

/** An element that is on every page. @param {string} id */
function byId(id) {
  const element = document.getElementById(id);
  if (!element) throw Error(`#${id} is missing from review.html`);
  return element;
}

/**
 * @template {keyof HTMLElementTagNameMap} K
 * @param {K} tag
 */
const create = (tag, className = '', text = '') =>
  Object.assign(document.createElement(tag), { className, textContent: text });

const { kind, token = '', lastPage } = document.body.dataset;
const inQuarantine = kind === 'quarantine';
const message = byId('message');
const go = $buttons('#go').at(0); // missing when there is nothing to show

// --- remembering ticks that were changed but not sent yet, for when the page is left or reloaded

const CHANGED = 'photo-cull-changed';

/** @param {HTMLInputElement} box */
const boxKey = (box) => [kind, box.closest('.group')?.getAttribute('data-key'), box.dataset.path].join('|');

/** The changed ticks of all tabs, by boxKey. Those from an earlier run of photo-cull don't count. */
function loadChanged() {
  try {
    const saved = JSON.parse(sessionStorage.getItem(CHANGED) ?? '{}');
    if (saved.token === token) return new Map(/** @type {[string, boolean][]} */ (saved.ticks));
  } catch {} // the browser may not allow storage; then ticks last as long as the page
  return new Map();
}

const changed = loadChanged();

function saveChanged() {
  try {
    sessionStorage.setItem(CHANGED, JSON.stringify({ token, ticks: [...changed] }));
  } catch {} // see loadChanged
}

function rememberTicks() {
  for (const box of $inputs('main input')) {
    if (box.checked === box.defaultChecked) changed.delete(boxKey(box));
    else changed.set(boxKey(box), box.checked);
  }
  saveChanged();
}

function forgetTicks() {
  for (const box of $inputs('main input')) changed.delete(boxKey(box));
  saveChanged();
}

for (const box of $inputs('main input')) box.checked = changed.get(boxKey(box)) ?? box.checked;

// --- ticking and the footer

const ticked = () => $inputs('input:checked').map((box) => box.dataset.path);

function refresh() {
  rememberTicks();
  if (kind === 'exact' || kind === 'similar') {
    for (const group of $('.group')) group.classList.toggle('emptied', !$('input:not(:checked)', group).length);
  }
  if (!go) return;
  const count = ticked().length;
  const files = `${count} ${count === 1 ? 'file' : 'files'}`;
  if (inQuarantine) {
    go.disabled = !count;
    go.textContent = count ? `Put back ${files}` : 'Put back';
  } else {
    go.textContent = `${count ? `Remove ${files}` : 'Keep all'} and ${lastPage ? 'finish' : 'go to next page'}`;
  }
}

/**
 * @param {string} url
 * @param {object} body
 * @returns {Promise<any>} what the server answers to this url; see do_POST in review.py
 */
async function post(url, body) {
  const response = await fetch(url, { method: 'POST', headers: { 'X-Token': token }, body: JSON.stringify(body) });
  const answer = await response.json();
  if (!response.ok) throw Object.assign(Error(answer.error), { confirm: answer.confirm });
  return answer;
}

/**
 * Sends a change, then reloads to show what is left. The server may ask for confirmation first.
 * @param {string} url
 * @param {object} body
 */
async function act(url, body) {
  for (const button of $buttons('footer button')) button.disabled = true;
  message.textContent = 'Working…';
  try {
    const { moved, failed } = await post(url, body);
    if (failed.length) alert(`Moved ${moved}. Could not move:\n${failed.join('\n')}`);
    if (url !== '/undo') forgetTicks(); // they were sent; an undo leaves this page's ticks waiting
    scrollTo(0, 0);
    location.reload();
  } catch (/** @type {any} */ error) {
    if (error.confirm && confirm(error.message)) {
      await act(url, { ...body, remove_all: true });
      return;
    }
    message.textContent = error.confirm ? 'Nothing moved.' : error.message;
    for (const button of $buttons('footer button')) button.disabled = false;
    refresh();
  }
}

addEventListener('change', refresh);
refresh();

go?.addEventListener('click', () => {
  if (inQuarantine) act('/restore', { ticked: ticked() });
  else act('/move', { keys: $('.group').map((group) => group.dataset.key), ticked: ticked() });
});
document.getElementById('untick')?.addEventListener('click', () => {
  for (const box of $inputs('input:checked')) box.checked = false;
  refresh();
});
document.getElementById('undo')?.addEventListener('click', () => act('/undo', {}));

/**
 * Opens something outside the browser.
 * @param {string} url
 * @param {object} body
 */
const openOutside = (url, body) =>
  post(url, body).catch((error) => {
    message.textContent = error.message;
  });
for (const button of $('.open')) {
  button.addEventListener('click', () => openOutside('/open', { path: button.dataset.path }));
}
document.getElementById('open-quarantine')?.addEventListener('click', () => openOutside('/open-quarantine', {}));

// --- Google Photos: a page can't run anything on another site, so the user has to paste the script there

const copyScript = /** @type {HTMLButtonElement} */ (byId('google-copy'));
const googleStatus = byId('google-status');
const onMac = navigator.userAgent.includes('Mac');
const inFirefox = navigator.userAgent.includes('Firefox');
const inSafari = onMac && !inFirefox && !navigator.userAgent.includes('Chrome');
byId('console-keys').textContent =
  (onMac ? 'Option+Command+' : 'Ctrl+Shift+') + (inFirefox ? 'K' : inSafari ? 'C' : 'J');
byId('safari-help').hidden = !inSafari;
let script = '';

$buttons('#google-photos')[0]?.addEventListener('click', async (event) => {
  const opener = /** @type {HTMLButtonElement} */ (event.currentTarget);
  /** @type {HTMLDialogElement} */ (byId('google')).showModal();
  opener.disabled = true; // until this is done, also if the dialog is closed
  copyScript.disabled = true;
  googleStatus.textContent = 'Reading the files in quarantine. With many videos this can take a few minutes…';
  try {
    const { files, kept, elsewhere, ...answer } = await post('/google-photos', {});
    script = answer.script;
    copyScript.disabled = !files;
    googleStatus.textContent = [
      `Files to look for: ${files}.`,
      kept && `Left out because your folder still has an identical copy: ${kept}.`,
      elsewhere && `Left out because they came from a folder you didn't scan this time: ${elsewhere}.`,
    ]
      .filter(Boolean)
      .join(' ');
  } catch (/** @type {any} */ error) {
    googleStatus.textContent = error.message;
  }
  opener.disabled = false;
});
copyScript.addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(script);
  } catch {
    googleStatus.textContent =
      'The browser did not allow copying the script. Allow it, or open this page in another browser.';
    return;
  }
  open('https://photos.google.com/', '_blank', 'noopener,noreferrer');
});

// --- the full-screen viewer

const viewer = /** @type {HTMLDialogElement} */ (byId('viewer'));
const grid = byId('grid');
const groups = $('.group');
let current = 0;

/** @param {HTMLElement} figure */
const fullSize = (figure) => `/full/${figure.dataset.id}`;

function clearGrid() {
  for (const video of grid.querySelectorAll('video')) {
    video.removeAttribute('src'); // stops the download
    video.load();
  }
  grid.replaceChildren();
  grid.classList.remove('zoomed');
}

function showPosition() {
  const emptied = groups[current].classList.contains('emptied') ? ' - removing all of them' : '';
  byId('position').textContent = `${current + 1} of ${groups.length}${emptied}`;
}

/**
 * One picture with its keep/remove button, which works the checkbox on the page behind.
 * @param {HTMLElement} figure
 * @param {number} number
 */
function makeCell(figure, number) {
  const { info, video } = figure.dataset;
  const cell = create('div', 'cell');
  const picture = create('div', 'picture');
  const button = create('button', '', 'Stays');
  const media = create(video ? 'video' : 'img');
  if (video) Object.assign(media, { controls: true, muted: true });
  else Object.assign(media, { alt: info, draggable: false });
  media.src = fullSize(figure);
  picture.append(media);
  cell.append(picture, button, create('div', '', info));

  const box = figure.querySelector('input');
  if (!box) {
    button.disabled = true; // a better shot, shown for comparison only
    return cell;
  }
  const [off, on] = inQuarantine ? ['Leave', 'Put back'] : ['Keep', 'Remove'];
  const update = () => {
    cell.classList.toggle('ticked', box.checked);
    button.textContent = `${number}: ${box.checked ? on : off}`;
  };
  button.addEventListener('click', () => {
    box.checked = !box.checked;
    refresh();
    update();
    showPosition();
  });
  update();
  return cell;
}

/** @param {number} index */
function show(index) {
  if (index < 0) return;
  if (index >= groups.length) {
    viewer.close();
    return;
  }
  current = index;
  clearGrid();
  const figures = $('figure', groups[index]);
  const columns = figures.length < 4 ? figures.length : Math.ceil(Math.sqrt(figures.length));
  grid.style.gridTemplateColumns = `repeat(${columns}, minmax(0, 1fr))`;
  grid.append(...figures.map((figure, i) => makeCell(figure, i + 1)));
  showPosition();
  if (groups[index + 1]) {
    for (const figure of $('figure', groups[index + 1])) {
      if (!figure.dataset.video) new Image().src = fullSize(figure); // ready for when it's wanted
    }
  }
}

/** Zooms every picture around the spot the mouse points at in one of them. @param {MouseEvent} event */
function aimZoom(event) {
  const picture = /** @type {Element} */ (event.target).closest('.picture');
  if (!picture) return;
  const area = picture.getBoundingClientRect();
  const x = ((event.clientX - area.left) / area.width) * 100;
  const y = ((event.clientY - area.top) / area.height) * 100;
  for (const image of $('img', grid)) image.style.transformOrigin = `${x}% ${y}%`;
}

groups.forEach((group, i) => {
  group.querySelector('.compare')?.addEventListener('click', () => {
    viewer.showModal();
    show(i);
  });
});
byId('previous').addEventListener('click', () => show(current - 1));
byId('next').addEventListener('click', () => show(current + 1));
byId('close').addEventListener('click', () => viewer.close());
viewer.addEventListener('close', () => {
  clearGrid();
  groups[current].scrollIntoView({ block: 'center' });
});
grid.addEventListener('click', (event) => {
  if (!(event.target instanceof HTMLImageElement)) return;
  grid.classList.toggle('zoomed');
  aimZoom(event);
});
grid.addEventListener('mousemove', (event) => {
  if (grid.classList.contains('zoomed')) aimZoom(event);
});
viewer.addEventListener('keydown', (event) => {
  if (event.ctrlKey || event.altKey || event.metaKey || event.target instanceof HTMLVideoElement) return;
  if (event.key === 'ArrowRight') show(current + 1);
  else if (event.key === 'ArrowLeft') show(current - 1);
  else if (/^[1-9]$/.test(event.key)) $('.cell button', grid)[Number(event.key) - 1]?.click();
  else return;
  event.preventDefault();
});
