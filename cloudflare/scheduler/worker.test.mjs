import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { DatabaseSync } from 'node:sqlite'
import test from 'node:test'
import worker from './worker.mjs'

const day = Date.parse('2026-12-16T00:00Z')
const verifySlot = day + 27 * 60000
const trigger = (env, time) => worker.scheduled({ scheduledTime: time }, env)
function fixture(t, live = true) {
  const db = new DatabaseSync(':memory:')
  db.exec(readFileSync(new URL('schema.sql', import.meta.url), 'utf8'))
  t.after(() => db.close())
  const env = {
    DB: {
      prepare(sql) {
        const query = db.prepare(sql)
        return {
          first: () => query.get(),
          bind: (...args) => ({ run: () => ({ meta: query.run(...args) }) }),
        }
      },
    },
    GH_DISPATCH_TOKEN: 'fixture',
  }
  if (live) db.exec("INSERT INTO enabled VALUES ('octopus',0),('ahaIndexSync',0),('ahaIndex2',0)")
  const posts = []
  t.mock.method(Date, 'now', () => day)
  t.mock.method(console, 'log', () => {})
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(options.headers.Authorization, 'Bearer fixture')
    assert.equal(options.method, 'POST')
    const path = new URL(url)
    assert.equal(path.origin, 'https://api.github.com')
    const [, repo, file] = path.pathname.match(/^\/repos\/dooocs\/(\w+)\/actions\/workflows\/([\w.-]+)\/dispatches$/)
    const { ref, inputs } = JSON.parse(options.body)
    assert.equal(ref, 'main')
    posts.push({ repo, file, inputs })
    return Response.json({ workflow_run_id: posts.length })
  })
  return { db, env, posts }
}

test('24 hours match active core verification and site maintenance schedules', async t => {
  const { env, posts, db } = fixture(t)
  const hourly = Array.from({length: 24}, (_, i) => i)
  const feed = [1, 4, 13, 21]
  const times = {}
  const at = (file, hours, minutes) => {
    times[file] = hours.flatMap(h => minutes.map(m => h * 60 + m))
  }
  at('daily_sources.yml', [16], [40])
  at('deal_sources.yml', [23], [17])
  at('feed_collect.yml', feed, [30])
  at('free-resources.yml', [1], [16])
  at('daily.yml', [18], [0])
  at('daily-lifecycle.yml', [10], [35])
  at('verify-daily-deals.yml', [0, 11], [27])
  at('feed-deploy.yml', feed, [50])
  at('google-login-keys.yml', hourly, [13, 43])
  at('https-expiry.yml', [3, 15], [47])
  at('people-avatars.yml', [21], [30])
  at('renew-https.yml', [2], [17])
  for (let minute = 0; minute < 1440; minute++) await trigger(env, day + minute * 60000)
  assert.equal(posts.length, 67)
  for (const [file, expected] of Object.entries(times)) {
    const runs = db.prepare("SELECT slot FROM dispatches WHERE file=? AND state='accepted' AND run_id IS NOT NULL ORDER BY slot").all(file)
    assert.deepEqual(runs.map(r => (r.slot - day / 1000) / 60), expected)
  }
  const expectedInputs = {
    'daily_sources.yml': { write: true },
    'deal_sources.yml': { write_supabase: true },
    'feed_collect.yml': { write_supabase: true, include_disabled: false },
    'daily.yml': { scheduled: true },
    'daily-lifecycle.yml': { scheduled: true },
    'verify-daily-deals.yml': { publish: true },
    'https-expiry.yml': { drill: false },
    'renew-https.yml': { mode: 'auto' },
    'people-avatars.yml': { dry_run: false },
  }
  for (const { file, inputs } of posts) assert.deepEqual(inputs, expectedInputs[file] ?? {})
})

test('paused by default, one safe probe, no dispatch from before activation', async t => {
  const { db, env, posts } = fixture(t, false)
  await trigger(env, day)
  assert.deepEqual(posts, [])
  db.exec("INSERT INTO enabled VALUES ('probe'," + day/1000 + "), ('octopus'," + (day/1000+1) + ")")
  await Promise.all([trigger(env, day + 60000), trigger(env, day + 60000)])
  assert.deepEqual(posts, [{repo:'ahaIndex2', file:'https-expiry.yml', inputs:{drill:true}}])
  assert.equal(worker.fetch, undefined)
})

test('missed ticks recover once within the window, old slots expire', async t => {
  const { env, posts } = fixture(t)
  Date.now.mock.mockImplementation(() => verifySlot)
  await Promise.all([trigger(env, verifySlot + 5*60000), trigger(env, verifySlot + 6*60000)])
  assert.deepEqual(posts.map(x => x.file), ['verify-daily-deals.yml'])
  Date.now.mock.mockImplementation(() => verifySlot + 30*60000)
  await trigger(env, verifySlot + 13*60000)
  assert.equal(posts.length, 1)
})

test('network ambiguity is not replayed, concurrent tasks still run', async t => {
  const { env, posts, db } = fixture(t)
  const time = day + (3 * 60 + 47) * 60000
  Date.now.mock.mockImplementation(() => time)
  db.exec('UPDATE enabled SET since=' + time / 1000)
  db.exec("INSERT INTO enabled VALUES ('probe'," + time / 1000 + ")")
  fetch.mock.mockImplementationOnce(async () => { throw Error('lost response') })
  await assert.rejects(trigger(env, time))
  await trigger(env, time)
  assert.equal(posts.length, 1)
  assert.equal(db.prepare("SELECT count(*) AS n FROM dispatches WHERE state='unknown'").get().n, 1)
})

test('rate limiting waits for Retry-After and accepts a legacy 204', async t => {
  const { env, db } = fixture(t)
  Date.now.mock.mockImplementation(() => verifySlot)
  fetch.mock.mockImplementationOnce(async () => new Response(null, { status:429, headers:{'retry-after':'120'} }))
  await assert.rejects(trigger(env, verifySlot))
  await trigger(env, verifySlot + 60000)
  assert.equal(fetch.mock.callCount(), 1)
  fetch.mock.mockImplementationOnce(async () => new Response(null, { status:204 }))
  await trigger(env, verifySlot + 120000)
  const row = db.prepare('SELECT * FROM dispatches').get()
  assert.equal(row.state, 'accepted')
  assert.equal(row.attempts, 2)
})

test('each rejection is recorded, invalid authorization is never retried blindly', async t => {
  const { db, env } = fixture(t)
  Date.now.mock.mockImplementation(() => verifySlot)
  fetch.mock.mockImplementation(async () => new Response(null,{status:401}))
  await assert.rejects(trigger(env, verifySlot))
  await trigger(env, verifySlot+60000)
  assert.equal(fetch.mock.callCount(), 1)
  assert.equal(db.prepare("SELECT status FROM dispatches WHERE state='rejected'").get().status, 401)
})

test('redirects do not forward the credential or register success', async t => {
  const { db, env } = fixture(t)
  Date.now.mock.mockImplementation(() => verifySlot)
  fetch.mock.mockImplementation(async () => Response.redirect('https://example.org/'))
  await assert.rejects(trigger(env, verifySlot))
  assert.equal(fetch.mock.calls[0].arguments[1].redirect, 'manual')
  assert.equal(db.prepare('SELECT state FROM dispatches').get().state, 'rejected')
})

test('shutdowns schedules stay paused until enabled in D1, then dispatch on Beijing schedule', async t => {
  const { db, env, posts } = fixture(t)
  db.exec("INSERT INTO enabled VALUES ('shutdowns', 0)")
  for (let minute = 0; minute < 1440; minute++) await trigger(env, day + minute * 60000)
  assert.equal(posts.length, 70)
  const collectRuns = db.prepare("SELECT slot FROM dispatches WHERE file='shutdown_sources.yml' AND state='accepted' ORDER BY slot").all()
  const verifyRuns = db.prepare("SELECT slot FROM dispatches WHERE file='verify-daily-shutdowns.yml' AND state='accepted' ORDER BY slot").all()
  assert.deepEqual(collectRuns.map(r => (r.slot - day / 1000) / 60), [23 * 60 + 37])
  assert.deepEqual(verifyRuns.map(r => (r.slot - day / 1000) / 60), [47, 11 * 60 + 47])
  const shutdownPosts = posts.filter(p => p.file.includes('shutdown'))
  assert.deepEqual(shutdownPosts.map(p => ({ repo: p.repo, file: p.file, inputs: p.inputs })), [
    { repo: 'ahaIndexSync', file: 'verify-daily-shutdowns.yml', inputs: {} },
    { repo: 'ahaIndexSync', file: 'verify-daily-shutdowns.yml', inputs: {} },
    { repo: 'octopus', file: 'shutdown_sources.yml', inputs: { write_supabase: true } },
  ])
})

test('weekly-people workflow dispatches on Sunday 22:25 UTC (Monday 06:25 Beijing) only', async t => {
  const { env, posts } = fixture(t)
  const sundaySlot = Date.parse('2026-12-20T22:25Z')
  Date.now.mock.mockImplementation(() => sundaySlot)
  await trigger(env, sundaySlot)
  assert.deepEqual(posts, [
    { repo: 'ahaIndexSync', file: 'weekly-people.yml', inputs: { publish: true } },
  ])

  const mondaySlot = Date.parse('2026-12-21T22:25Z')
  Date.now.mock.mockImplementation(() => mondaySlot)
  await trigger(env, mondaySlot)
  assert.equal(posts.length, 1)
})

test('track-radar schedule stays paused until enabled in D1, then dispatches at 02:15 Beijing', async t => {
  const { db, env, posts } = fixture(t)
  db.exec("INSERT INTO enabled VALUES ('track-radar', 0)")
  for (let minute = 0; minute < 1440; minute++) await trigger(env, day + minute * 60000)
  assert.equal(posts.length, 68)
  const radarRuns = db.prepare("SELECT slot FROM dispatches WHERE file='track-radar.yml' AND state='accepted' ORDER BY slot").all()
  assert.deepEqual(radarRuns.map(r => (r.slot - day / 1000) / 60), [18 * 60 + 15])
  const radarPosts = posts.filter(p => p.file === 'track-radar.yml')
  assert.deepEqual(radarPosts, [
    { repo: 'ahaIndexSync', file: 'track-radar.yml', inputs: { scheduled: true, write_supabase: true } },
  ])
})
