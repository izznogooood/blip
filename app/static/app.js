(() => {
  // Show air dates in the browser's time zone. The server renders the UTC date as a fallback.
  const formatter = new Intl.DateTimeFormat('en-GB', {
    weekday: 'short', day: 'numeric', month: 'short', year: 'numeric',
  });
  for (const element of document.querySelectorAll('time[data-local-date]')) {
    const date = new Date(element.dateTime);
    if (Number.isNaN(date.getTime())) continue;
    const parts = Object.fromEntries(formatter.formatToParts(date).map(({ type, value }) => [type, value]));
    element.textContent = `${parts.weekday} ${parts.day} ${parts.month} ${parts.year}`;
  }
})();

(() => {
  const badges = document.querySelectorAll('[data-downloads-badge]');
  if (!badges.length) return;

  const refreshInterval = 60_000;
  let nextRefresh = 0;
  let timer;
  let refreshing = false;

  function renderCount({ state, count }) {
    const label = count === 1 ? '1 import issue' : `${count} import issues`;
    const display = state === 'unavailable' ? '?' : `${count}${state === 'partial' ? '+' : ''}`;
    const description = {
      ready: label,
      partial: `At least ${label}. Some queues are unavailable.`,
      unavailable: 'Import issue count unavailable.',
    }[state];

    for (const badge of badges) {
      badge.firstElementChild.textContent = display;
      badge.lastElementChild.textContent = description;
      badge.title = description;
    }
  }

  function scheduleRefresh() {
    clearTimeout(timer);
    if (!document.hidden && !refreshing) {
      timer = setTimeout(refresh, Math.max(0, nextRefresh - Date.now()));
    }
  }

  async function refresh() {
    if (document.hidden || refreshing) return;
    refreshing = true;
    nextRefresh = Date.now() + refreshInterval;
    try {
      const response = await fetch('/downloads/count');
      if (!response.ok) throw new Error('Could not load the import issue count');
      const retryAfter = Number(response.headers.get('Retry-After'));
      if (retryAfter > 0) nextRefresh = Date.now() + retryAfter * 1000;
      renderCount(await response.json());
    } catch {
      renderCount({ state: 'unavailable', count: null });
    } finally {
      refreshing = false;
      scheduleRefresh();
    }
  }

  if (!document.currentScript.hasAttribute('data-downloads-pending')) {
    nextRefresh = Date.now() + refreshInterval;
  }
  document.addEventListener('visibilitychange', scheduleRefresh);
  scheduleRefresh();
})();
