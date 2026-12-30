// UTC. Only these workflow files on main may receive the scheduler credential.
const site = 'ahaIndex2', sync = 'ahaIndexSync', collect = 'octopus'
const feedHours = [1, 4, 13, 21]
const tasks = [
  [collect, 'daily_sources.yml', [40], [16], { write: true }],
  [collect, 'deal_sources.yml', [17], [23], { write_supabase: true }],
  [collect, 'feed_collect.yml', [30], feedHours, { write_supabase: true, include_disabled: false }],
  [collect, 'shutdown_sources.yml', [37], [23], { write_supabase: true }, 'shutdowns'],
  [sync, 'free-resources.yml', [16], [1]],
  [sync, 'daily.yml', [0], [18], { scheduled: true }],
  [sync, 'daily-lifecycle.yml', [35], [10], { scheduled: true }],
  [sync, 'track-radar.yml', [15], [18], { scheduled: true, write_supabase: true }, 'track-radar'],
  [sync, 'verify-daily-deals.yml', [27], [0, 11], { publish: true }],
  [sync, 'verify-daily-shutdowns.yml', [47], [0, 11], {}, 'shutdowns'],
  [sync, 'weekly-people.yml', [25], [22], { publish: true }, null, [0]],
  [site, 'feed-deploy.yml', [50], feedHours],
  [site, 'google-login-keys.yml', [13, 43], null],
  [site, 'https-expiry.yml', [47], [3, 15], { drill: false }],
  [site, 'people-avatars.yml', [30], [21], { dry_run: false }],
  [site, 'renew-https.yml', [17], [2], { mode: 'auto' }],
]

// Keep the HTTPS drill separate from production. Enabling "probe" once in
// D1 gives it a single slot. No dynamic targets, inputs or HTTP handler.
function due(slot) {
  const date = new Date(slot * 1000)
  return tasks.filter(([, , minutes, hours, , , days]) =>
    minutes.includes(date.getUTCMinutes()) &&
    (!hours || hours.includes(date.getUTCHours())) &&
    (!days || days.includes(date.getUTCDay())))
}

const windowSeconds = 600

async function dispatch(env, slot, [repo, file, , , inputs = {}, gate = null], now, probe = false) {
  const { DB, GH_DISPATCH_TOKEN } = env
  if (!GH_DISPATCH_TOKEN) throw new Error('Missing GH_DISPATCH_TOKEN')
  const target = probe ? 'probe' : repo
  // Unique claims serialize overlapping ticks. Retry only explicit rate-limit
  // refusals. A lost POST response does not prove GitHub rejected the run.
  const claim = await DB.prepare(`
    INSERT INTO dispatches(slot,repo,file,state)
    SELECT ?,repo,?,'sending' FROM enabled
      WHERE repo=? AND since<=?
        AND (? IS NULL OR EXISTS (SELECT 1 FROM enabled WHERE repo=? AND since<=?))
    ON CONFLICT(slot,repo,file) DO UPDATE SET
      state='sending', attempts=attempts+1, updated=unixepoch(), retry_at=NULL
      WHERE state='limited' AND retry_at<=? AND attempts<3
  `).bind(slot, file, target, slot, gate, gate, slot, now).run()
  if (!claim.meta.changes) return

  let state = 'unknown', status = null, runId = null, retryAt = null
  try {
    const response = await fetch('https://api.github.com/repos/dooocs/' + repo +
      '/actions/workflows/' + file + '/dispatches', {
      method: 'POST',
      redirect: 'manual',
      headers: {
        Accept: 'application/vnd.github+json',
        'Content-Type': 'application/json',
        'User-Agent': 'amazingindex-scheduler',
        'X-GitHub-Api-Version': '2026-03-10',
        Authorization: 'Bearer ' + GH_DISPATCH_TOKEN,
      },
      body: JSON.stringify({ ref: 'main', inputs }),
      signal: AbortSignal.timeout(15000),
    })
    status = response.status
    if (response.ok) {
      state = 'accepted'
      const data = await response.json().catch(() => null)
      if (data?.workflow_run_id) runId = String(data.workflow_run_id)
    } else if (status === 429 || (status === 403 &&
        (response.headers.has('retry-after') || response.headers.get('x-ratelimit-remaining') === '0'))) {
      state = 'limited'
      retryAt = Math.max(now + Math.max(60, Number(response.headers.get('retry-after')) || 0),
        response.headers.get('x-ratelimit-remaining') === '0' ?
          Number(response.headers.get('x-ratelimit-reset')) || 0 : 0)
    } else if (status < 500) {
      state = 'rejected'
    }
  } catch {
    // Log no tokens, request headers, exception details or GitHub response bodies.
  }

  await DB.prepare(`UPDATE dispatches SET state=?,status=?,run_id=?,retry_at=?,updated=unixepoch()
    WHERE slot=? AND repo=? AND file=?`).bind(state, status, runId, retryAt, slot, target, file).run()
  console.log({ slot, target, file, state, status, runId })
  if (state !== 'accepted') throw new Error([target, file, slot, state, status].join(' '))
}

async function scheduled(controller, env) {
  const tick = Math.floor(controller.scheduledTime / 60000) * 60
  const now = Math.max(tick, Math.floor(Date.now() / 1000))
  const jobs = []
  // Include missed ticks, even across UTC midnight. Never backfill stale days.
  for (let slot = tick; slot >= now - windowSeconds; slot -= 60) {
    for (const task of due(slot)) jobs.push([slot, task])
  }
  const probe = await env.DB.prepare("SELECT since FROM enabled WHERE repo='probe'").first()
  if (probe && probe.since <= tick && probe.since >= now - windowSeconds) {
    jobs.push([probe.since, [site, 'https-expiry.yml', null, null, { drill: true }], true])
  }

  const results = await Promise.allSettled(jobs.map(([slot, task, probe]) =>
    dispatch(env, slot, task, now, probe)))
  if (tick % 86400 === 0) {
    await env.DB.prepare('DELETE FROM dispatches WHERE slot < ?').bind(tick - 90 * 86400).run()
  }
  const failed = results.filter(result => result.status === 'rejected')
  if (failed.length) throw new AggregateError(failed.map(result => result.reason), 'Dispatch failed')
}

export default { scheduled }
