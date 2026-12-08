// Hall page (60:404): the review stars under "At a glance". Ratings are kept in this browser only,
// next to the room ratings from the room page ("rx:ratings").

const RATINGS = 'rx:ratings';
const KEY = 'hall:nuss';
const $ = (id) => document.getElementById(id);
const read = () => { try { return JSON.parse(localStorage.getItem(RATINGS) || '{}'); } catch { return {}; } };
const mine = () => read()[KEY] || {};
function save(k, n) {
  const all = read();
  all[KEY] = { ...(all[KEY] || {}), [k]: n };
  try { localStorage.setItem(RATINGS, JSON.stringify(all)); } catch { /* storage blocked: the stars still show */ }
}

for (const row of document.querySelectorAll('.hall-rating')) {
  const k = row.dataset.k;
  const box = row.querySelector('.hstars');
  box.innerHTML = [1, 2, 3, 4, 5].map((n) => `<label class="hstar">
      <input type="radio" name="hall-${k}" value="${n}"${mine()[k] === n ? ' checked' : ''} aria-label="${n} of 5 stars" />
      <img src="/img/star.svg" width="40.85" height="38.9988" alt="" /><span class="hstar-fill"></span></label>`).join('');
  const stars = [...box.querySelectorAll('.hstar')];
  const paint = (n) => stars.forEach((s, i) => s.classList.toggle('on', i < n));
  paint(mine()[k] || 0);
  stars.forEach((s, i) => { s.onmouseenter = () => paint(i + 1); });
  box.onmouseleave = () => paint(mine()[k] || 0);
  box.querySelectorAll('input').forEach((inp) => {
    inp.onchange = () => { save(k, +inp.value); paint(+inp.value); $('reviewNote').textContent = ''; };
  });
}

$('submitReview').onclick = () => {
  if (Object.keys(mine()).length) {
    $('reviewNote').textContent = 'Thanks. Your stars are saved in this browser. Written reviews aren’t part of this prototype yet.';
  } else {
    $('reviewNote').textContent = 'Choose some stars first.';
    document.querySelector('.hall-rating input')?.focus();
  }
};
