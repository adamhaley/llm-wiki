// n8n Code node "Build digest" in "LLM Wiki Daily Digest".
// Maps `wiki_tool.py digest` JSON (the SSH node's stdout) and today's and
// tomorrow's Google Calendar events (this node's input, one item per event)
// onto the generic Send Digest Email shape (n8n/digest-email/README.md).
// Presentation lives in that sub-workflow; this node only decides what to say.

const run = $('Read vault digest').first().json;
if (run.code !== 0) throw new Error(`Digest failed (exit ${run.code}): ${run.stdout || run.stderr}`);
const d = JSON.parse(run.stdout);

const VAULT = 'wiki';
const STALE_DAYS = 14;
const QUIET_DAYS = 7;
const TODO_MAX_CHARS = 220;

const obsidian = path => `obsidian://open?vault=${VAULT}&file=${encodeURIComponent(path.replace(/\.md$/, ''))}`;
const clip = text => (text.length > TODO_MAX_CHARS ? text.slice(0, TODO_MAX_CHARS).replace(/\s+\S*$/, '') + '…' : text);
const plural = (n, word) => `${n} ${word}${n !== 1 ? 's' : ''}`;
const statusTone = { 'in-progress': 'blue', ready: 'green', planned: 'grey' };

function activityBadge(lastActivity) {
  if (!lastActivity) return { text: 'No activity logged', tone: 'neutral' };
  const days = Math.round((new Date(d.date) - new Date(lastActivity)) / 86400000);
  const text = days === 0 ? 'Active today' : `${days}d since last activity`;
  return { text, tone: days >= STALE_DAYS ? 'bad' : days >= QUIET_DAYS ? 'warn' : 'good' };
}

// ── Calendar: today and tomorrow ──────────────────────────────────────────
// "Get events" runs once per calendar listed in the "Calendars" node, which
// gives each calendar's label ('' for the main one). It continues on error,
// so a failed calendar arrives as an item with `error`, not a failed run.

const TZ = 'America/Los_Angeles';
const calendarLabels = Object.fromEntries($('Calendars').first().json.calendars.map(c => [c.id, c.label]));
const ymd = date => date.toLocaleDateString('en-CA', { timeZone: TZ });
const todayYmd = ymd(new Date());
const tomorrowYmd = ymd(new Date(Date.now() + 86400000));
const eventItems = $input.all().map(i => i.json);
const calendarFailed = eventItems.some(e => e.error);

const events = eventItems
  .filter(e => e.start && e.status !== 'cancelled')
  .filter(e => !(e.attendees ?? []).some(a => a.self && a.responseStatus === 'declined'))
  .map(e => {
    const allDay = Boolean(e.start.date);
    const start = allDay ? null : new Date(e.start.dateTime);
    const label = calendarLabels[e.organizer?.email] ?? '';
    return {
      // Bills first, then other all-day events, then timed events by start time
      rank: label === 'Bills' ? 0 : allDay ? 1 : 2,
      start,
      // All-day events end the day after their last day (Google's exclusive end)
      days: allDay
        ? [todayYmd, tomorrowYmd].filter(day => e.start.date <= day && day < e.end.date)
        : [ymd(start) < todayYmd ? todayYmd : ymd(start)],
      item: {
        text: [allDay ? null : start.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', timeZone: TZ }), e.summary || '(No title)', e.location]
          .filter(Boolean).join(' · '),
        href: e.htmlLink,
        tags: [...(allDay ? [{ text: 'All day', tone: 'amber' }] : []), ...(label ? [label] : [])],
      },
    };
  });

function eventsOn(day) {
  const list = events
    .filter(e => e.days.includes(day))
    .sort((a, b) => a.rank - b.rank || (a.start ?? 0) - (b.start ?? 0))
    .map(e => e.item);
  return list.length ? list : ['Nothing on the calendar'];
}

const dayLabel = (prefix, day) => `${prefix} · ${new Date(`${day}T12:00:00`).toLocaleDateString('en-US', { weekday: 'long', month: 'short', day: 'numeric' })}`;
const calendarCard = {
  title: 'Calendar',
  groups: [
    ...(calendarFailed ? [{ items: [{ text: 'Couldn\'t read every calendar: check the Google Calendar credential in n8n.', tags: [{ text: 'Error', tone: 'amber' }] }] }] : []),
    { label: dayLabel('Today', todayYmd), items: eventsOn(todayYmd) },
    { label: dayLabel('Tomorrow', tomorrowYmd), items: eventsOn(tomorrowYmd) },
  ],
};

const planItem = (plan, slug) => ({ text: plan.title, href: obsidian(plan.path), tags: slug ? [slug] : [{ text: plan.status, tone: statusTone[plan.status] }] });
const plansWith = status => d.projects.flatMap(p => p.plans.filter(x => x.status === status).map(x => planItem(x, p.slug)));

const todoCount = d.projects.reduce((n, p) => n + p.todos.length, 0) + d.unsorted_todos.length;
const planCount = d.projects.reduce((n, p) => n + p.plans.length, 0);
const inProgress = plansWith('in-progress');

const needsYou = {
  title: 'Needs you',
  groups: [
    { label: 'Pickup questions (answer with an A: line under them, or vault answer ...)', items: (d.pickup_questions || []).map(q => ({ text: `❓ ${q.question}`, tags: [{ text: q.item.slice(0, 60), tone: 'amber' }] })) },
    { label: 'Pickup list', items: d.pickup },
    { label: 'Research that failed (set status: queued to retry)', items: d.research.failed.map(r => ({ text: r.title, href: obsidian(r.path) })) },
    { label: 'Plans ready to run', items: plansWith('ready') },
    { label: 'Plans in progress', items: inProgress },
  ],
};

const today = new Date(`${d.date}T12:00:00`).toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' });

return [{
  json: {
    title: 'Daily Digest',
    subject: `Daily Digest: ${plural(todoCount, 'to-do')}, ${inProgress.length} plans in progress · ${today}`,
    subtitle: `${plural(todoCount, 'open to-do')} · ${plural(planCount, 'open plan')} · ${plural(d.projects.length, 'project')} · ${today}`,
    sections: [
      { tone: 'attention', cards: needsYou.groups.some(g => g.items.length) ? [needsYou] : [] },
      { cards: [calendarCard] },
      {
        heading: 'New research',
        cards: d.research.answered.length
          ? [{ title: plural(d.research.answered.length, 'answered question'), groups: [{ items: d.research.answered.map(r => ({ text: r.title, href: obsidian(r.path) })) }] }]
          : [],
      },
      {
        heading: 'Projects, most recently active first',
        cards: [
          ...d.projects.map(p => ({
            title: p.slug,
            badge: activityBadge(p.last_activity),
            tags: [plural(p.todos.length, 'to-do'), plural(p.plans.length, 'open plan')],
            groups: [
              { label: 'Plans', items: p.plans.map(x => planItem(x)) },
              { label: 'To-dos', items: p.todos.map(clip) },
            ],
          })),
          ...(d.unsorted_todos.length ? [{ title: 'No project', groups: [{ items: d.unsorted_todos.map(clip) }] }] : []),
        ],
      },
    ],
    footer: 'From the second brain (wiki/todo.md, project plans, research) and Google Calendar · LLM Wiki Daily Digest in n8n',
  },
}];
