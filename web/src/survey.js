// "Help us improve" resident survey (Figma 105:233): a dialog over the room page with the room filled
// in, then a "Thank you" state. Reports stay in this browser (localStorage); there is no server yet.

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const REPORTS = 'rx:reports';
const MAX_BYTES = 10 * 1024 * 1024;

const KNOW = ['I live here now', 'I lived here before', "I've visited"];
const WRONG = ['Fireplace, radiator or column', 'Windows', 'Door', 'Shape or size', 'Closet', 'Room type', 'Sunlight', 'Something else'];
const NOTHING = 'Nothing. It looks right';

const option = (type, name, label) =>
  `<label class="option"><input type="${type}" name="${name}" value="${esc(label)}" /><span>${esc(label)}</span></label>`;

const fmtSize = (b) => (b >= 1024 * 1024 ? `${(b / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`);

export function initSurvey({ getRoom, onAnother }) {
  const dialog = $('survey');
  const form = $('surveyForm');
  const sent = $('surveySent');
  const photoIn = $('photoIn');
  let roomKey = null;
  let photoUrl = null;

  $('knowOpts').innerHTML = KNOW.map((l) => option('radio', 'know', l)).join('');
  $('wrongOpts').innerHTML = [...WRONG, NOTHING].map((l) => option('checkbox', 'wrong', l)).join('');

  // "Nothing. It looks right" can't go with anything else.
  $('wrongOpts').addEventListener('change', (ev) => {
    if (!ev.target.checked) return;
    const boxes = [...form.querySelectorAll('input[name="wrong"]')];
    if (ev.target.value === NOTHING) boxes.forEach((b) => { if (b !== ev.target) b.checked = false; });
    else boxes.find((b) => b.value === NOTHING).checked = false;
  });
  form.addEventListener('change', () => { $('surveyError').hidden = true; });
  $('surveyText').addEventListener('input', () => { $('surveyError').hidden = true; });

  function clearPhoto() {
    if (photoUrl) URL.revokeObjectURL(photoUrl);
    photoUrl = null;
    photoIn.value = '';
    $('photoFile').hidden = true;
    $('photoDrop').hidden = false;
    const thumb = $('photoThumb');
    thumb.className = '';
    thumb.src = '/img/icon-image.svg';
  }

  photoIn.addEventListener('change', () => {
    const f = photoIn.files[0];
    $('photoError').hidden = true;
    if (!f) return;
    if (!/^image\/(jpeg|png)$/.test(f.type) || f.size > MAX_BYTES) {
      $('photoError').textContent = f.size > MAX_BYTES ? 'That photo is over 10 MB. Choose a smaller one.' : 'Choose a JPG or PNG photo.';
      $('photoError').hidden = false;
      photoIn.value = '';
      return;
    }
    $('photoName').textContent = f.name;
    $('photoSize').textContent = fmtSize(f.size);
    photoUrl = URL.createObjectURL(f);
    const thumb = $('photoThumb');
    thumb.onload = () => { thumb.className = 'photo'; };
    thumb.src = photoUrl;
    $('photoDrop').hidden = true;
    $('photoFile').hidden = false;
    $('photoRemove').focus();
  });
  $('photoRemove').onclick = () => { clearPhoto(); photoIn.focus(); };
  const drop = $('photoDrop');
  ['dragenter', 'dragover'].forEach((t) => drop.addEventListener(t, () => drop.classList.add('drag')));
  ['dragleave', 'drop'].forEach((t) => drop.addEventListener(t, () => drop.classList.remove('drag')));

  function reset() {
    form.reset();
    clearPhoto();
    $('surveyError').hidden = true;
    $('photoError').hidden = true;
    form.hidden = false;
    sent.hidden = true;
  }

  form.addEventListener('submit', (ev) => {
    ev.preventDefault();
    const r = getRoom();
    const know = form.querySelector('input[name="know"]:checked')?.value || null;
    const wrong = [...form.querySelectorAll('input[name="wrong"]:checked')].map((b) => b.value);
    const text = $('surveyText').value.trim();
    const photo = photoIn.files[0];
    if (!know && !wrong.length && !text && !photo) {
      $('surveyError').hidden = false;
      form.querySelector('input[name="know"]').focus();
      return;
    }
    let all = [];
    try { all = JSON.parse(localStorage.getItem(REPORTS) || '[]'); } catch { /* start a new list */ }
    all.push({
      hall: r.hall, room: r.room, know, wrong, text,
      photo: photo ? { name: photo.name, bytes: photo.size } : null,
      sent: new Date().toISOString(),
    });
    try { localStorage.setItem(REPORTS, JSON.stringify(all)); } catch { /* storage full: the thank-you still shows */ }
    $('sentText').textContent = `Your report for ${r.short} ${r.room} is in. We will use it to correct this room and many others.`;
    form.hidden = true;
    sent.hidden = false;
    $('sentTitle').focus();
    clearPhoto();
    form.reset();
    roomKey = null;
  });

  dialog.addEventListener('click', (ev) => {
    if (ev.target.closest('[data-close]')) dialog.close();
    else if (ev.target === dialog) dialog.close(); // a click on the dimmed page around it
  });
  $('anotherBtn').onclick = () => { dialog.close(); onAnother?.(); };

  return {
    open() {
      const r = getRoom();
      const key = `${r.hall}/${r.room}`;
      if (key !== roomKey || !sent.hidden) reset(); // a half-filled report stays while you look at the same room
      roomKey = key;
      $('surveyRoom').textContent = `${r.hallName}  ·  ${r.floor}  ·  Room ${r.room}`;
      dialog.showModal();
      dialog.scrollTop = 0;
    },
  };
}
