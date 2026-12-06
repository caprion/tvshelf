const form = document.querySelector('#filters');
const results = document.querySelector('#results');
const status = document.querySelector('#status');
const previous = document.querySelector('#previous');
const next = document.querySelector('#next');
const historyList = document.querySelector('#history');
const genreSelect = document.querySelector('#genre');
const tasteLine = document.querySelector('#taste-line');

let view = 'picked-movie';
let page = 1;
let total = 0;
let requestNumber = 0;
let supported = new Set();  // the services this household actually has

function text(tag, value, className) {
  const element = document.createElement(tag);
  element.textContent = value;
  if (className) element.className = className;
  return element;
}

async function loadQueueCount() {
  try {
    const response = await fetch('/api/watchlist');
    const data = await response.json();
    document.querySelector('#queue-count').textContent = data.results.length ? `(${data.results.length})` : '';
  } catch (error) {
    /* the count is a nicety */
  }
}

async function loadSubscriptions() {
  try {
    const response = await fetch('/api/subscriptions');
    const data = await response.json();
    supported = new Set(data.results || []);
    const select = document.querySelector('#provider');
    const current = select.value;
    select.innerHTML = '<option value="">All services</option>';
    for (const name of supported) {
      const option = document.createElement('option');
      option.value = name;
      option.textContent = name;
      select.append(option);
    }
    select.value = current;
  } catch (error) {
    /* the buttons fall back to no services */
  }
}

async function loadTaste() {
  try {
    const response = await fetch('/api/taste');
    const data = await response.json();
    if (data.cold) {
      tasteLine.textContent = 'No taste signal yet — like or mark something watched and this page starts to learn.';
      return;
    }
    const genres = (data.genres || []).slice(0, 4).map(([genre]) => genre).join(', ');
    tasteLine.textContent = `${data.liked} liked · ${data.seen} watched · ${data.disliked} rejected` +
      (genres ? ` — leaning towards ${genres}` : '');
  } catch (error) {
    tasteLine.textContent = 'Taste profile unavailable.';
  }
}

function renderGenreOptions(genres) {
  const seen = new Set(genres);
  genreSelect.innerHTML = '<option value="">All genres</option>';
  [...seen].sort().forEach(genre => {
    const option = document.createElement('option');
    option.value = genre;
    option.textContent = genre;
    genreSelect.append(option);
  });
}

function card(movie) {
  const article = document.createElement('article');
  if (movie.poster) {
    const poster = document.createElement('img');
    poster.src = `https://image.tmdb.org/t/p/w342${movie.poster}`;
    poster.alt = '';
    poster.loading = 'lazy';
    article.append(poster);
  }
  const body = document.createElement('div');
  body.className = 'body';
  body.append(text('h2', movie.title));
  const bits = [movie.year, movie.language === 'hi' ? 'Hindi' : 'English'];
  if (movie.rating) bits.push(`${Number(movie.rating).toFixed(1)}/10`);
  if (movie.votes) bits.push(`${Number(movie.votes).toLocaleString()} votes`);
  if (movie.seasons) bits.push(`${movie.seasons} season${movie.seasons > 1 ? 's' : ''}`);
  if (movie.episodes && movie.type === 'tv') bits.push(`${movie.episodes} episodes`);
  body.append(text('p', bits.join(' · '), 'meta'));
  if (movie.genres && movie.genres.length) body.append(text('p', movie.genres.join(', '), 'meta'));
  if (movie.reason) body.append(text('p', movie.reason, 'reason'));
  if (movie.overview) body.append(text('p', movie.overview.slice(0, 220), 'why'));

  const row = document.createElement('div');
  row.className = 'row';
  for (const [value, label] of [[1, 'Like'], [-1, 'Not for me']]) {
    const button = text('button', movie.user_rating === value ? `${label} ✓` : label);
    button.setAttribute('aria-pressed', String(movie.user_rating === value));
    button.addEventListener('click', async () => {
      button.disabled = true;
      try {
        await post('/api/preference', {id: movie.tmdb_id, type: movie.type, rating: value});
        await load();
      } catch (error) {
        status.textContent = error.message;
        button.disabled = false;
      }
    });
    row.append(button);
  }
  body.append(row);

  const queueButton = text('button', movie.queued ? 'In queue ✓' : 'Watch later');
  queueButton.setAttribute('aria-pressed', String(!!movie.queued));
  queueButton.addEventListener('click', async () => {
    queueButton.disabled = true;
    try {
      await post('/api/watchlist', {tmdb_id: movie.tmdb_id, type: movie.type, queued: !movie.queued});
      await load();
      await loadQueueCount();
    } catch (error) {
      status.textContent = error.message;
      queueButton.disabled = false;
    }
  });
  body.append(queueButton);

  const watched = text('button', movie.watched ? 'Watched · Undo' : 'Mark watched');
  watched.setAttribute('aria-pressed', String(!!movie.watched));
  watched.addEventListener('click', async () => {
    watched.disabled = true;
    try {
      await post('/api/watched', {id: movie.tmdb_id, type: movie.type, watched: !movie.watched});
      await load();
      await loadHistory();
    } catch (error) {
      status.textContent = error.message;
      watched.disabled = false;
    }
  });
  body.append(watched);

  const providers = (movie.providers || []).filter(name => supported.has(name));
  for (const provider of providers) {
    const button = text('button', `Open ${provider} on TV`);
    button.addEventListener('click', async () => {
      button.disabled = true;
      status.textContent = `Opening ${movie.title} on ${provider}…`;
      try {
        await post('/api/open', {id: movie.tmdb_id, type: movie.type, provider});
        status.textContent = `Opened ${movie.title} on ${provider}. Choose play with the remote.`;
      } catch (error) {
        status.textContent = error.message;
      } finally {
        button.disabled = false;
      }
    });
    body.append(button);
  }
  article.append(body);
  return article;
}

async function post(path, payload) {
  const response = await fetch(path, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload)
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || 'Request failed');
  return data;
}

async function load() {
  const request = ++requestNumber;
  status.textContent = 'Loading…';
  const query = new URLSearchParams(new FormData(form));
  query.set('page', page);
  let data;
  try {
    if (view === 'picked-movie' || view === 'picked-tv') {
      const kind = view === 'picked-movie' ? 'movie' : 'tv';
      const response = await fetch(`/api/recommendations?type=${kind}&limit=60`);
      if (!response.ok) throw new Error(`Request failed (${response.status})`);
      data = await response.json();
      data.results = data.results.filter(item => {
        const q = (query.get('q') || '').toLowerCase();
        const language = query.get('language');
        const genre = query.get('genre');
        const provider = query.get('provider');
        if (q && !item.title.toLowerCase().includes(q)) return false;
        if (language && item.language !== language) return false;
        if (genre && !(item.genres || []).includes(genre)) return false;
        if (provider && !(item.providers || []).includes(provider)) return false;
        return true;
      });
      total = data.results.length;
    } else if (view === 'history') {
      const response = await fetch('/api/history');
      if (!response.ok) throw new Error(`Request failed (${response.status})`);
      data = await response.json();
      total = data.results.length;
    } else if (view === 'queue') {
      const response = await fetch('/api/watchlist');
      if (!response.ok) throw new Error(`Request failed (${response.status})`);
      data = await response.json();
      const kind = query.get('type');
      if (kind === 'movie' || kind === 'tv') {
        data.results = data.results.filter(item => item.type === kind);
      }
      total = data.results.length;
    } else if (view === 'underrated') {
      const response = await fetch('/api/movies?gems=1&for_you=1');
      data = await response.json();
      total = data.total;
    } else {
      const response = await fetch(`/api/movies?${query}`);
      if (!response.ok) throw new Error(`Request failed (${response.status})`);
      data = await response.json();
      total = data.total;
    }
  } catch (error) {
    status.textContent = `Could not load: ${error.message}`;
    return;
  }
  if (request !== requestNumber) return;
  results.replaceChildren();
  const items = ['picked-movie', 'picked-tv', 'queue', 'history'].includes(view)
    ? data.results
    : data.results.slice((page - 1) * 48, page * 48);
  if (view === 'history') {
    for (const item of items) {
      const entry = document.createElement('article');
      const body = document.createElement('div');
      body.className = 'body';
      body.append(text('h2', item.title || 'Unknown title'));
      body.append(text('p', [item.source, item.started_at].filter(Boolean).join(' · '), 'meta'));
      if (item.detail) body.append(text('p', item.detail, 'why'));
      entry.append(body);
      results.append(entry);
    }
  } else {
    for (const movie of items) results.append(card(movie));
  }
  const genres = new Set();
  for (const movie of data.results || []) (movie.genres || []).forEach(g => genres.add(g));
  renderGenreOptions(genres);
  const labels = {
    'picked-movie': 'picked for you',
    'picked-tv': 'picked for you',
    'underrated': 'underrated',
    'catalogue': 'in your catalogue',
    'queue': 'in your queue',
    'history': 'watched',
  };
  const empty = {
    'picked-movie': 'Nothing here yet. Like a few titles and the recommender will have something to say.',
    'picked-tv': 'Nothing here yet. Like a few titles and the recommender will have something to say.',
    'underrated': 'No underrated titles yet.',
    'catalogue': 'Nothing matches those filters.',
    'queue': 'Your queue is empty. Press "Watch later" on anything you want to come back to.',
    'history': 'No watch history yet. Mark something watched, or import your history.',
  };
  status.textContent = total
    ? `${total.toLocaleString()} ${view === 'history' ? 'entries' : 'titles'} — ${labels[view] || view}`
    : empty[view] || 'Nothing here yet.';
  document.querySelector('#page').textContent = `Page ${page}`;
  previous.disabled = page <= 1;
  next.disabled = page * 48 >= total;
}

async function loadHistory() {
  try {
    const response = await fetch('/api/history');
    const data = await response.json();
    historyList.replaceChildren();
    for (const item of data.results) {
      const label = [item.title || 'Unknown title', item.source, item.started_at]
        .filter(Boolean).join(' · ');
      historyList.append(text('li', label));
    }
    if (!data.results.length) historyList.append(text('li', 'No watch history recorded yet.'));
  } catch (error) {
    historyList.replaceChildren(text('li', `Could not load history: ${error.message}`));
  }
}

function showView(name) {
  const button = document.querySelector(`#tabs button[data-view="${name}"]`);
  if (!button) return;
  // The two recommendation rows are about one media type each; say so in the
  // filter, so the type box never contradicts what is on screen.
  const typeSelect = document.querySelector('#filters select[name="type"]');
  if (name === 'picked-movie') typeSelect.value = 'movie';
  if (name === 'picked-tv') typeSelect.value = 'tv';
  document.querySelectorAll('#tabs button').forEach(other => other.classList.remove('active'));
  button.classList.add('active');
  view = name;
  page = 1;
  if (location.hash.slice(1) !== name) history.replaceState(null, '', `#${name}`);
  load();
}

document.querySelector('#tabs').addEventListener('click', event => {
  const button = event.target.closest('button');
  if (!button) return;
  showView(button.dataset.view);
});

window.addEventListener('hashchange', () => showView(location.hash.slice(1) || 'picked-movie'));

// The filters live in the URL, so a filtered view can be shared or bookmarked:
//   /?type=tv#catalogue
function readFiltersFromUrl() {
  const params = new URLSearchParams(location.search);
  for (const [name, value] of params.entries()) {
    const field = form.querySelector(`[name="${name}"]`);
    if (field && value) field.value = value;
  }
}

function writeFiltersToUrl() {
  const params = new URLSearchParams();
  for (const [name, value] of new FormData(form).entries()) {
    if (value && value !== 'all') params.set(name, value);
  }
  const query = params.toString();
  history.replaceState(null, '', `${location.pathname}${query ? '?' + query : ''}${location.hash}`);
}

form.addEventListener('submit', event => {
  event.preventDefault();
  page = 1;
  writeFiltersToUrl();
  load();
});
previous.addEventListener('click', () => { if (page > 1) { page--; load(); } });
next.addEventListener('click', () => { if (page * 48 < total) { page++; load(); } });

readFiltersFromUrl();
showView(location.hash.slice(1) || 'picked-movie');
loadSubscriptions();
loadHistory();
loadTaste();
loadQueueCount();
