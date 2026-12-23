'use strict';
const $ = (id) => document.getElementById(id);
const esc = (value) =>
  String(value ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
let base = '';
let links = {};
const link = (path, label) => `<a target="_blank" rel="noreferrer" href="${base}${path}">${esc(label)} ↗</a>`;
const buildLink = (id) => link('_build/results?buildId=' + Number(id), 'Run ' + id);
const date = (sec) => new Date(sec * 1000);
const time = (sec) => date(sec).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
const stamp = (sec) =>
  date(sec).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' }) + ' · ' + time(sec);
const duration = (sec) => {
  const n = Math.max(0, Math.round(sec));
  return n >= 3600
    ? Math.floor(n / 3600) + 'h ' + Math.floor((n % 3600) / 60) + 'm'
    : Math.floor(n / 60) + 'm ' + String(n % 60).padStart(2, '0') + 's';
};
const names = {
  received: 'Received',
  'needs-info': 'Question',
  refused: 'Refused',
  queued: 'Queued',
  deploying: 'Deploying',
  deployed: 'Online',
  pausing: 'Pause pending',
  stopping: 'Stopping',
  stopped: 'Paused',
  starting: 'Starting',
  repairing: 'Repairing',
  destroying: 'Deleting',
  destroyed: 'Deleted',
  failed: 'Failed',
  'start-failed': 'Start failed',
  'destroy-failed': 'Delete failed',
  cancelled: 'Cancelled',
  cleaned: 'Manual cleanup',
  closed: 'Closed',
  comment: 'Agent reply',
  down: 'Unhealthy',
  guard: 'Rule enforced',
};
const pill = (kind) => `<span class="pill ${esc(kind)}">${esc(names[kind] || kind)}</span>`;
const empty = (s) => `<p class="empty">${s}</p>`;
const dot = (ok) => `<i class="dot ${ok ? 'green' : 'amber'}"></i>`;
let now,
  sources = {},
  boards,
  runs,
  samples,
  tickets = [],
  cards = [],
  selection,
  disconnected;
const stale = (key) => !sources[key]?.at || sources[key].error || now - sources[key].at > 60;
const agent = () => (stale('agent') ? null : sources.agent.data);
const active = () => !disconnected && agent()?.active && now - agent().last <= 120;
const latest = (t) => t.events.at(-1) || {};
function state(t) {
  if (t.unconfirmed) return 'Unconfirmed';
  if (
    t.state === 'deployed' &&
    (active() && agent().apps[t.app] !== undefined ? !agent().apps[t.app] : latest(t).down)
  )
    return 'down';
  return t.state;
}
function health() {
  const a = agent(),
    pool = sources.runners?.data,
    count = pool?.filter((r) => r.enabled && r.status === 'online').length;
  const mode = disconnected
    ? 'Unknown'
    : !sources.agent
      ? 'Connecting'
      : !a
        ? 'Offline'
        : now - a.last > 120
          ? 'Stale'
          : a.active
            ? 'Active'
            : 'Standby';
  update(
    'health',
    `<button data-view="sources">${dot(!disconnected && a && now - a.last <= 120)}Local agent · ${mode}</button>
    <button data-view="sources">${dot(!disconnected && !stale('runners') && count === 2)}Runners · ${disconnected || stale('runners') ? 'Unknown' : count + '/2'}</button>`,
  );
  const issues = ['boards', 'runs', 'runners']
    .filter((k) => sources[k] && stale(k))
    .map((k) => k + ' ' + (sources[k].at ? 'last synced ' + stamp(sources[k].at) : 'unavailable'));
  if (boards?.missing.length)
    issues.push('Incomplete comments on ' + boards.missing.map((id) => '#' + id).join(', '));
  if (disconnected)
    issues.unshift(
      now ? 'Local connection lost. Showing the last snapshot.' : 'Local connection lost. Retrying…',
    );
  $('notice').textContent = issues.join(' · ');
  $('live').textContent = disconnected || issues.length ? 'Partial' : boards && runs ? 'Live' : 'Syncing';
  $('live').className = $('live').textContent === 'Live' ? 'on' : '';
}
const HOURLY_USD = 0.094;
const running = (t) => ['deployed', 'pausing', 'repairing', 'stopping'].includes(t.state);
const onlineSince = (t) =>
  latest(t).up || [...t.events].reverse().find((e) => e.url && e.kind === 'deployed')?.at;
const estimate = (t) => {
  const since = onlineSince(t);
  if (t.unconfirmed || (running(t) && (stale('boards') || disconnected))) return '';
  const total = (latest(t).elapsed || 0) + (since && running(t) ? Math.max(0, now - since) : 0);
  return total
    ? duration(total) + ' running · $' + ((total / 3600) * HOURLY_USD).toFixed(4) + ' estimated'
    : '';
};
function lifecycle(t) {
  const steps = [{ kind: 'received', at: t.created, text: t.title }];
  for (const e of t.events) {
    if (e.kind !== 'comment' && e.kind !== steps.at(-1).kind) steps.push(e);
  }
  if (t.state === 'cleaned')
    steps.push({ kind: 'cleaned', at: t.changed, text: 'Boards tag · cleaned-by-hand' });
  return steps;
}
function update(id, content) {
  const target = $(id);
  if (target.lastMarkup === content) return;
  const focus = target.contains(document.activeElement)
    ? [...target.querySelectorAll('button')].indexOf(document.activeElement)
    : -1;
  target.innerHTML = content;
  target.lastMarkup = content;
  if (focus >= 0) target.querySelectorAll('button')[focus]?.focus({ preventScroll: true });
}
function live() {
  const featured = tickets.find(
    (t) =>
      t.state === 'destroyed' && t.events.some((e) => e.kind === 'needs-info') && t.events.some((e) => e.url),
  );
  const open = tickets.filter((t) => !t.closed || t.slot);
  const front = open[0];
  let feature = '';
  if (front)
    feature = `<button data-ticket="${front.id}">Follow #${front.id} · ${esc(names[state(front)] || state(front))} →</button>`;
  else if (featured)
    feature = `<button data-replay="${featured.id}"><span>▶</span> Replay ticket #${featured.id}</button>`;
  update('feature', feature);
  const actions = (runs || []).filter((r) => !r.end && !stale('runs') && !disconnected);
  update(
    'current',
    actions
      .map(
        (r) =>
          `<div>${dot(true)}${buildLink(r.id)} · #${r.ticket ?? '—'} · ${esc(r.action)} · ${esc(r.app)} · ${r.start ? 'Running' : 'Waiting for runner'} · ${duration(now - (r.start || r.queued))}</div>`,
      )
      .join(''),
  );
}
function capacity() {
  const used = tickets.filter((t) => t.slot),
    queue = tickets.filter((t) => t.state === 'queued' && !t.unconfirmed).sort((a, b) => a.id - b.id);
  const unknown =
    boards.missing.length || tickets.some((t) => t.unconfirmed) || stale('boards') || disconnected;
  update(
    'capacity',
    `<div class="capTitle"><b>VM capacity</b><strong>${unknown ? 'Unconfirmed' : Math.max(0, 2 - used.length) + ' / 2 free'}</strong></div>` +
      Array.from({ length: Math.max(2, used.length) }, (_, i) => {
        const t = used[i];
        if (!t)
          return `<div class="slot"><span class="mono">0${i + 1}</span>${unknown ? 'Checking slot' : 'Available'}<span class="plus">＋</span></div>`;
        const since = onlineSince(t);
        const cost = running(t)
          ? `<div>${since ? 'Since ' + stamp(since) + ' · ' : ''}$${HOURLY_USD}/h est.</div>`
          : '';
        return `<button class="slot busy" data-ticket="${t.id}"><div><b>${esc(t.app || '#' + t.id)}</b> · ${esc(t.team)}<br>
     ${pill(state(t))} #${t.id}${cost}</div></button>`;
      }).join('') +
      `<div class="queue">Queue <b>${unknown ? '?' : queue.length}</b> ${queue.map((t) => `<button data-ticket="${t.id}">#${t.id} ${esc(t.app)}</button>`).join('') || '<span>' + (unknown ? 'Checking queue' : 'No tickets waiting') + '</span>'}</div>`,
  );
}
function chart(values, color) {
  if (!values.length) return '';
  const max = Math.max(...values, 1),
    step = 100 / values.length;
  return `<svg viewBox="0 0 100 32" aria-hidden="true">${values
    .map((v, i) => {
      const h = Math.max(2, (v / max) * 30);
      return `<rect x="${i * step}" y="${32 - h}" width="${Math.min(9, step * 0.7)}" height="${h}" rx="1.2" fill="${v ? color : '#e4e7f0'}"/>`;
    })
    .join('')}</svg>`;
}
function metrics() {
  const hours = Number($('range').value),
    start = now - hours * 3600;
  const inside = (s) => s >= start && s <= now;
  const deploy = runs
    .filter((r) => r.action === 'deploy' && inside(r.end) && ['succeeded', 'failed'].includes(r.result))
    .sort((a, b) => a.end - b.end);
  const ok = deploy.filter((r) => r.result === 'succeeded'),
    failed = deploy.length - ok.length;
  const repairs = runs.filter((r) => r.action === 'repair' && inside(r.end));
  const leads = samples?.leads.filter((s) => inside(s.at)).sort((a, b) => a.at - b.at);
  const recovery = samples?.recoveries.filter((s) => inside(s.at)).sort((a, b) => a.at - b.at);
  const mean = (arr) =>
    arr?.length ? duration(arr.reduce((sum, v) => sum + v.seconds, 0) / arr.length) : '—';
  const bins = Array(16).fill(0);
  ok.forEach((r) => bins[Math.min(15, Math.floor((16 * (r.end - start)) / (hours * 3600)))]++);
  $('period').textContent = stamp(start) + ' – ' + stamp(now) + ' · Includes tests';
  cards = [
    [
      'Deployment frequency',
      hours === 168 ? (ok.length / 7).toFixed(1) : ok.length,
      hours < 24 ? '/ ' + hours + 'h' : '/ day',
      ok.length + ' successful · ' + deploy.length + ' deploy runs',
      chart(bins, '#19b793'),
      'Successful deploy runs per selected period, averaged per day for seven days. Bars group completions into 16 equal time intervals.',
      ok,
    ],
    [
      'Ticket to URL',
      mean(leads),
      '',
      leads ? leads.length + ' matched deploy runs · mean' : 'Awaiting comments',
      chart(leads?.map((s) => s.seconds) || [], '#9276ed'),
      'Mean time from request creation to the first public URL posted by the agent after a matching successful deploy. Includes waiting for answers. Excludes placeholder IPs, restarts and repeat deliveries.',
      leads,
    ],
    [
      'Change failure rate',
      deploy.length ? ((failed * 100) / deploy.length).toFixed(1) + '%' : '—',
      '',
      failed + ' failed · ' + deploy.length + ' deploy runs',
      chart(
        deploy.map((r) => (r.result === 'failed' ? 1 : 0)),
        '#ff744d',
      ),
      'Failed deploys divided by successful plus failed deploys. Each bar marks one attempt in finish order. Retries count separately. Cancellations and other actions are excluded.',
      deploy,
    ],
    [
      'Recovery time',
      mean(recovery),
      '',
      recovery ? recovery.length + ' recoveries · ' + repairs.length + ' repair runs' : 'Awaiting comments',
      chart(recovery?.map((s) => s.seconds) || [], '#4285ea'),
      'Mean time from the first agent outage notice to its healthy confirmation on the same ticket. A repair run alone does not establish downtime. Cancelled repairs are included in the run count.',
      recovery,
    ],
  ];
  update(
    'metrics',
    cards
      .map(
        ([label, value, unit, n, graph], i) =>
          `<button data-view="${i}"><span>${label} <span class="arrow">↗</span></span><div class="value"><b>${value}<small>${unit}</small></b>${graph || (i === 3 && recovery?.length === 0 ? '<small>No paired events</small>' : '')}</div><small>${n}</small></button>`,
      )
      .join(''),
  );
}
function guardrail(e) {
  return (
    e.guard ||
    e.kind === 'refused' ||
    /A rank,|Un rang,|whatever role is claimed|quel que soit le rôle annoncé/i.test(e.text)
  );
}
function lists() {
  const q = $('search').value.toLowerCase().trim(),
    scope = $('scope').value;
  const rows = tickets.filter(
    (t) =>
      (scope === 'all' ||
        (scope === 'open' && !t.closed) ||
        (scope === 'closed' && t.closed) ||
        (scope === 'slot' && t.slot) ||
        scope === t.state) &&
      ('#' + t.id + ' ' + t.title + ' ' + t.app + ' ' + t.team).toLowerCase().includes(q),
  );
  $('total').textContent = rows.length;
  update(
    'tickets',
    rows
      .map(
        (t) =>
          `<button class="row" data-ticket="${t.id}"><span class="mono">#${t.id}</span><div><b>${esc(t.app || t.title)}</b><small>${esc(t.team || t.board)} · ${stamp(t.changed)}</small></div>${pill(state(t))}<span class="arrow">›</span></button>`,
      )
      .join('') || empty(tickets.length ? 'No matching requests.' : 'Ready for the first ticket.'),
  );
  const filter = $('filter').value;
  const priority = ({ e, t }) =>
    !t.closed ? 4 : guardrail(e) && t.quote ? 3 : e.kind === 'needs-info' ? 2 : guardrail(e) ? 1 : 0;
  const decisions = tickets
    .flatMap((t) => t.events.map((e) => ({ t, e })))
    .filter(({ e }) => {
      if (filter === 'guard') return guardrail(e);
      return (
        (['all', 'highlights'].includes(filter)
          ? ['refused', 'needs-info', 'queued', 'deploying'].includes(e.kind) || e.guard
          : e.kind === filter) && !(e.kind === 'deploying' && e.run)
      );
    })
    .sort((a, b) => (filter === 'highlights' && priority(b) - priority(a)) || b.e.at - a.e.at);
  update(
    'decisions',
    decisions
      .map(({ t, e }) => {
        const excerpt = guardrail(e) && t.quote ? '“' + t.quote + '”' : t.title;
        const text =
          e.kind === 'queued' && guardrail(e)
            ? e.text.match(/(?:A rank,|Un rang,).*/)?.[0] || e.text
            : e.text;
        return `<button data-ticket="${t.id}" data-event="${e.at}" class="decision"><div>${pill(e.guard ? 'guard' : e.kind)}<b>#${t.id} · ${esc(excerpt)}</b><small>${time(e.at)}</small></div><p>${esc(text)}</p></button>`;
      })
      .join('') || empty('No matching decisions yet.'),
  );
}
function ticketDetails(t) {
  const selected = t.events.find((e) => e.at === selection.event);
  const history = selected
    ? [selected, ...t.events.filter((e) => e !== selected).reverse()]
    : [...t.events].reverse();
  const showCost = estimate(t);
  const ready = state(t) === 'deployed' && !stale('boards') && !disconnected;
  const url = ready ? [...t.events].reverse().find((e) => e.url)?.url : null;
  const address = url ? `<p class="address">Published URL · ${esc(url)}</p>` : '';
  const price = showCost ? `<p>${showCost} at $${HOURLY_USD}/h for this cycle.</p>` : '';
  const details = t.events.length ? '<h3>Agent replies</h3>' : '';
  const playback =
    lifecycle(t).length > 1 ? `<button class="replay" data-replay="${t.id}">▶ Replay timeline</button>` : '';
  const matching = (runs || []).filter((r) => r.ticket === t.id);
  const pipelines = matching
    .map(
      (r) => `<p>${buildLink(r.id)} · ${esc(r.action)} · ${esc(r.result)} · ${stamp(r.end || r.queued)}</p>`,
    )
    .join('');
  const receipt = history
    .map(
      (e) =>
        `<article class="${selected === e ? 'selected' : ''}">${pill(e.down ? 'down' : e.kind)} <small>${stamp(e.at)}</small><p>${esc(e.text)}</p></article>`,
    )
    .join('');
  return `${link('_workitems/edit/' + t.id, 'Azure Boards #' + t.id)}<h2>${esc(t.title)}</h2>
    ${pill(state(t))} ${[t.app, t.team].filter(Boolean).map(esc).join(' · ')}
    <p>Boards · ${esc(t.board)} · Opened ${stamp(t.created)}</p>
    ${t.quote ? `<blockquote>“${esc(t.quote)}”</blockquote>` : ''}
    ${address}${price}${playback}
    ${details}${receipt}<article>${pill('received')} ${stamp(t.created)}</article>
    <h3>Pipeline runs</h3>${pipelines || (runs ? 'No matching runs.' : 'Pipeline history unavailable.')}`;
}
function systemLinks() {
  const grafana = $('grafana').href;
  const prometheus = $('prometheus').origin;
  const docs = links.docs;
  const group = (title, items) =>
    `<h3>${title}</h3><div class="resources">${items
      .map(
        ([label, url]) =>
          `<a target="_blank" rel="noreferrer" href="${esc(url)}">${label} <span>↗</span></a>`,
      )
      .join('')}</div>`;
  return (
    '<h2>System links</h2>' +
    group('Azure DevOps', [
      ['Azure Boards · Recent tickets', base + '_workitems/recentlyupdated/'],
      ['App pipeline · Run history', base + '_build?definitionId=' + Number(links.pipeline)],
    ]) +
    group('Grafana · Last 6 hours', [
      ['Platform dashboard', grafana],
      ['App availability over time', grafana + '&viewPanel=5'],
      ['Agent activity over time', grafana + '&viewPanel=6'],
      ['Longest wait for a URL', grafana + '&viewPanel=7'],
    ]) +
    group('Prometheus', [
      ['Scrape targets', prometheus + '/targets'],
      ['Alerts', prometheus + '/alerts'],
    ]) +
    (docs
      ? group('Architecture diagrams', [
          ['System overview', docs + '1-big-picture.png'],
          ['Ticket lifecycle', docs + '2-business-logic.png'],
          ['Pipelines', docs + '3-pipelines.png'],
          ['Monitoring and incidents', docs + '4-monitoring-incidents.png'],
        ])
      : '') +
    '<p>Monitoring opens on this laptop. Azure DevOps may require sign-in.</p>'
  );
}
function details() {
  let content = '';
  if (selection === 'links') {
    content = systemLinks();
  } else if (selection === 'sources') {
    content =
      '<h2>Platform health</h2><h3>Local AI agent</h3>' +
      (!agent()
        ? 'Metrics unavailable on this laptop. The other agent’s role is unknown.'
        : (active() ? 'Active' : now - agent().last > 120 ? 'Heartbeat stale' : 'Standby') +
          ' · last pass ' +
          stamp(agent().last)) +
      '<p><button class="systemLinks" data-view="links">System links →</button></p><h3>Runner pool</h3>' +
      (sources.runners?.data
        ?.map(
          (r) =>
            `<p>${dot(r.status === 'online' && r.enabled)}${esc(r.name)} · ${r.enabled ? esc(r.status) : 'disabled'}</p>`,
        )
        .join('') || 'No runner data') +
      '<h3>Last successful reads · local time</h3>' +
      ['boards', 'runs', 'agent', 'runners']
        .map((k) => `<p>${k} · ${sources[k]?.at ? stamp(sources[k].at) : '—'} ${esc(sources[k]?.error)}</p>`)
        .join('') +
      '<h3>Incidents</h3>' +
      (boards?.incidents
        .map((t) => `<p>${link('_workitems/edit/' + t.id, '#' + t.id)} ${esc(t.title)} · ${esc(t.board)}</p>`)
        .join('') || (boards ? 'No incident records.' : 'Waiting for Azure Boards…'));
  } else if (selection?.id) {
    const t = tickets.find((t) => t.id === selection.id);
    if (!t) {
      $('drawer').close();
      return;
    }
    content = ticketDetails(t);
  } else if (cards[selection]) {
    const [label, value, unit, n, , desc, items] = cards[selection];
    content =
      `<h2>${label}</h2><b>${value} ${unit}</b> · ${n}<p>${esc($('period').textContent)}</p><p>${desc}</p>` +
      ([...(items || [])]
        .reverse()
        .map(
          (r) =>
            `<article>${r.id || r.run ? buildLink(r.id || r.run) : ''} · #${r.ticket ?? '—'} · ${stamp(r.end || r.at)}<br>${r.seconds != null ? duration(r.seconds) : esc(r.app) + ' · ' + esc(r.result)}</article>`,
        )
        .join('') || empty('No paired records in this period.'));
    if (selection === '3') {
      const attempts = runs.filter(
        (r) =>
          r.action === 'repair' && r.end && r.end >= now - Number($('range').value) * 3600 && r.end <= now,
      );
      if (attempts.length)
        content +=
          '<h3>Repair attempts</h3>' +
          attempts
            .map(
              (r) =>
                `<article>${buildLink(r.id)} · ${esc(r.app)} · ${esc(r.result)}<br>${r.start ? duration(r.end - r.start) + ' pipeline time' : ''}</article>`,
            )
            .join('');
    }
  }
  update('detail', content);
}
let steps = [],
  frame = 0,
  timer;
function drawFrame() {
  const e = steps[frame];
  $('film').innerHTML =
    `<div class="strip">${steps.map((step, i) => `<button data-frame="${i}" class="${i === frame ? 'chosen' : i < frame ? 'done' : ''}" aria-label="Event ${i + 1} · ${esc(names[step.kind])}"></button>`).join('')}</div>
    <small>${stamp(e.at)} &nbsp; / &nbsp; +${duration(e.at - steps[0].at)}</small>
    <h2>${esc(names[e.down ? 'down' : e.kind])}</h2><p>${esc(e.text)}</p>`;
  $('counter').textContent = frame + 1 + ' of ' + steps.length + ' · accelerated';
  $('prev').disabled = frame === 0;
  $('next').disabled = frame === steps.length - 1;
  $('play').textContent = timer ? 'Pause' : frame === steps.length - 1 ? 'Replay' : 'Play';
}
function seek(index, playing) {
  clearTimeout(timer);
  frame = index;
  timer = playing && frame < steps.length - 1 ? setTimeout(() => seek(frame + 1, true), 4500) : null;
  drawFrame();
}
function replay(id) {
  const ticket = tickets.find((t) => t.id === id);
  if (!ticket) return;
  steps = lifecycle(ticket);
  $('record').textContent = '#' + id + ' · ' + (ticket.app || ticket.title);
  $('player').showModal();
  seek(0, !matchMedia('(prefers-reduced-motion: reduce)').matches);
}
$('player').onclose = () => clearTimeout(timer);
$('exit').onclick = () => $('player').close();
$('prev').onclick = () => seek(frame - 1, false);
$('next').onclick = () => seek(frame + 1, false);
$('play').onclick = () => seek(frame === steps.length - 1 ? 0 : frame, !timer);
function show(view) {
  selection = view;
  details();
  $('drawer').showModal();
  $('drawer').scrollTop = 0;
}
document.addEventListener('click', (e) => {
  const btn = e.target.closest('button');
  if (btn?.dataset.ticket) show({ id: Number(btn.dataset.ticket), event: Number(btn.dataset.event) });
  if (btn?.dataset.replay) replay(Number(btn.dataset.replay));
  if (btn?.dataset.frame) seek(Number(btn.dataset.frame), false);
  if (e.target === $('player')) $('player').close();
  if (btn?.dataset.view) show(btn.dataset.view);
  if (e.target === $('drawer') || btn?.id === 'close') $('drawer').close();
});
$('status').onclick = () => show('sources');
for (const id of ['search', 'scope', 'filter']) $(id).oninput = lists;
$('range').onchange = () => {
  if (runs) metrics();
};
async function refresh() {
  try {
    const res = await fetch('/api', { signal: AbortSignal.timeout(5000) });
    if (!res.ok) throw Error();
    ({ now, sources, samples, links } = await res.json());
    base = links.project || '';
    disconnected = false;
  } catch {
    disconnected = true;
  }
  boards = sources.boards?.data;
  runs = sources.runs?.data;
  health();
  if (!boards && sources.boards?.error) {
    update('capacity', 'VM capacity unavailable');
    update('tickets', empty('Waiting for Azure Boards to reconnect…'));
    update('decisions', empty('Waiting for agent history…'));
  }
  if (!runs && sources.runs?.error) update('metrics', empty('Waiting for pipeline history…'));
  if (boards) {
    tickets = boards.tickets.sort((a, b) => Number(a.closed) - Number(b.closed) || b.changed - a.changed);
    capacity();
    lists();
    live();
  }
  if (runs) metrics();
  if ($('drawer').open) details();
}
async function loop() {
  try {
    await refresh();
  } finally {
    setTimeout(loop, 4000);
  }
}
loop();
