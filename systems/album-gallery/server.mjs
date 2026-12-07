/**
 * Production server for album-gallery.
 *
 * Serves the Vite build output (app/dist) and the DEPLOYMENTS published by the
 * main backend. See documentation/specs/albums-enhancement-spec.md.
 *
 * ── What a deployment is ─────────────────────────────────────────────────────
 * A directory the backend writes at
 *
 *   <CATALOGS_ROOT>/<catalog-dir>/cache/Deployments/<slug>/
 *     albums.json       the manifest: which album folders this deployment shows
 *     deployment.json   name, description, whether a password is required
 *     .auth.json        the scrypt hash and password epoch, mode 0600 — NEVER served
 *     00001 -> ../../Albums/00001      relative symlinks into the catalog cache
 *
 * Creating one touches no container: this process is started once and simply
 * finds a new directory on the next request. That is the whole reason the
 * design works without letting the backend drive podman.
 *
 * ── Routes ───────────────────────────────────────────────────────────────────
 *   GET  /d/<catalog>/<slug>/                     the SPA
 *   GET  /d/<catalog>/<slug>/albums.json          the manifest        [gated]
 *   GET  /d/<catalog>/<slug>/deployment.json      name + lock state   [partly]
 *   GET  /d/<catalog>/<slug>/albums/<id>/…        images and album.json [gated]
 *   POST /d/<catalog>/<slug>/login                { password }
 *   POST /d/<catalog>/<slug>/logout
 *   *    /d/<catalog>/<slug>/api/v1/…             the player API, for native
 *                                                 apps (player-api.mjs)
 *   GET  /api/v1/galleries                        this server's galleries, for
 *                                                 Airlock TV [local network only]
 *   GET  /health                                  liveness + readiness [open]
 *
 * The CATALOG is in the URL, and it comes first. That is what makes deployment
 * slugs unique per catalog with nothing to scan, and it is what lets this
 * server resolve a request by substitution instead of by building and
 * invalidating an index of every deployment on the machine.
 *
 * Where a deployment is, which of its files may be served, and who may see
 * them, live in gallery-core.mjs, shared with the player API.
 *
 * ── Environment ──────────────────────────────────────────────────────────────
 *   CATALOGS_ROOT          the catalogs root, mounted read-only. Required for
 *                          deployments.
 *   ALBUM_ROOT             legacy: one catalog's cache/Albums, served at the
 *                          server root. Honoured for one release; CATALOGS_ROOT
 *                          wins when both are set.
 *   ALBUM_SESSION_SECRET   HMAC key for password sessions. Wins when set.
 *   ALBUM_STATE_DIR        a small writable folder for what must outlive the
 *                          process. With the secret unset, one is generated
 *                          there ONCE (session-secret, mode 0600) and reused at
 *                          every start, so a restart no longer signs everyone
 *                          out of password-protected deployments. With neither,
 *                          a key is generated per process, loudly.
 *   PORT                   default 3001
 */

import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import {
  CATALOGS_ROOT, SLUG, GALLERY_REVISION, SESSION_SECRET_SOURCE,
  serveFile, send, sendJson, mediaCacheControl,
  readCatalogIndex, knownCatalogs, containedReal, contained,
  deploymentDir, readJson, resolveAsset,
  authorised, checkPassword, makeSession, sessionCookie, readBody,
} from './gallery-core.mjs'
import { handlePlayerApi, handleServerGalleries, PLAYER_API_VERSION } from './player-api.mjs'

const __dirname = path.dirname(fileURLToPath(import.meta.url))

const DIST_DIR = path.resolve(__dirname, 'app/dist')
const PORT = Number(process.env.PORT ?? 3001)

// The pre-deployment world: one catalog's cache/Albums served at the root.
// Kept working for one release so an existing install does not go dark on
// upgrade. CATALOGS_ROOT wins when both are set.
const ALBUM_ROOT = process.env.ALBUM_ROOT ? path.resolve(process.env.ALBUM_ROOT) : null

function appCacheControl(rel) {
  // Vite names every built asset <name>-<hash>.<ext> under assets/. A year,
  // immutable: a new build has new names.
  if (/^assets\/.+-[A-Za-z0-9_-]{6,}\.[a-z0-9]+$/.test(rel)) {
    return 'public, max-age=31536000, immutable'
  }
  return 'public, max-age=86400'
}

// ── The SPA ───────────────────────────────────────────────────────────────────

/**
 * Liveness, and as much of readiness as this server can honestly report.
 *
 * Two different questions, answered in one response on purpose:
 *
 *   the STATUS CODE is liveness   - 200 means this process answered
 *   `serving` is readiness        - false when no deployment could resolve
 *
 * It never returns 503, and that is deliberate. The only way to be unready here
 * is a CATALOGS_ROOT that is unset or not mounted, and no restart re-creates a
 * bind mount: a probe that failed on it would restart this container forever
 * while the real fix is one directory on the host. So the condition is reported
 * in a field a dashboard can colour, and the process stays up - still serving
 * the legacy ALBUM_ROOT if one is set.
 *
 * It names no catalog and no deployment. This route is NOT behind the password
 * gate, and "which galleries exist here" is exactly what section 5.3 withholds
 * from an unauthenticated caller. A COUNT says the mount is working without
 * handing anyone a list of slugs to try.
 */
function healthPayload() {
  const rootState = !CATALOGS_ROOT
    ? 'unset'
    : fs.existsSync(CATALOGS_ROOT) ? 'ok' : 'missing'

  const catalogs = rootState === 'ok' ? knownCatalogs().length : 0
  const serving = rootState === 'ok' || Boolean(ALBUM_ROOT)

  return {
    status: serving ? 'ok' : 'degraded',
    serving,
    catalogs_root: rootState,
    // How many catalogs catalogs.json maps. Zero with a mounted root means the
    // backend has not written the index yet - which looks exactly like "every
    // deployment 404s" from outside, and is worth being able to tell apart.
    catalogs,
    legacy_album_root: Boolean(ALBUM_ROOT),
    revision: GALLERY_REVISION,
    // The player API version this server answers under /d/<c>/<s>/api/v<n>/,
    // so an app - or Publish to server - can tell a server whose image
    // predates it (player-api-spec.md section 11).
    player_api: PLAYER_API_VERSION,
    // environment | kept | process. 'process' means a restart signs everyone out.
    session_secret: SESSION_SECRET_SOURCE,
    uptime_seconds: Math.round(process.uptime()),
    detail:
      rootState === 'missing'
        ? 'CATALOGS_ROOT is set but is not mounted, so no deployment can resolve.'
        : rootState === 'unset' && !ALBUM_ROOT
          ? 'CATALOGS_ROOT is not set, so this server has nothing to serve.'
          : null,
  }
}

/**
 * Serve a file from the Vite build, falling back to index.html.
 *
 * The build uses a RELATIVE base (vite.config.ts), so index.html asks for
 * ./assets/… and the browser resolves that against whatever prefix the
 * deployment is mounted at — /d/family/summer-2019/, /albums/family/summer-2019/
 * behind nginx, or a bucket prefix in a packed bundle. That one setting is what
 * lets the same build serve all three.
 */
function serveApp(urlPath, res, req = null) {
  const rel = urlPath.replace(/^\/+/, '')
  if (rel && !rel.split('/').some((s) => s.startsWith('.'))) {
    const candidate = path.join(DIST_DIR, rel)
    if (contained(DIST_DIR, candidate) && fs.existsSync(candidate)
        && fs.statSync(candidate).isFile()) {
      return serveFile(candidate, res, { 'Cache-Control': appCacheControl(rel) }, req)
    }
  }
  const index = path.join(DIST_DIR, 'index.html')
  if (!fs.existsSync(index)) return send(res, 404, 'Not found')
  // The shell is always checked: it is the one file whose staleness would pin a
  // browser to an old asset manifest. no-cache rather than no-store, so the
  // check is a 304 when nothing changed. The hashed assets are immutable.
  return serveFile(index, res, { 'Cache-Control': 'no-cache' }, req)
}

// ── Request handling ──────────────────────────────────────────────────────────

const server = http.createServer(async (req, res) => {
  const rawUrl = req.url ?? '/'
  const method = req.method ?? 'GET'
  let urlPath
  try {
    urlPath = decodeURIComponent(rawUrl.split('?')[0])
  } catch {
    return send(res, 400, 'Bad request')
  }
  if (urlPath.includes('\0')) return send(res, 400, 'Bad request')

  // ── /health ────────────────────────────────────────────────────────────────
  // Before everything else, because serveApp() would otherwise answer /health
  // with index.html and a 200 - a check that can never fail, which is worse
  // than no check at all.
  //
  // Reached three ways, all of them the same route: :3001/health directly (a
  // container healthcheck), /gallery-health through the gateway (the UI, see
  // systems/gateway/airlock.conf.template), and inside a packed node bundle,
  // where it is the one route that needs no deployment to exist.
  if (urlPath === '/health') {
    if (method !== 'GET') return send(res, 405, 'Method not allowed')
    return sendJson(res, 200, healthPayload(), { 'Cache-Control': 'no-store' })
  }

  // ── /api/v1/galleries ──────────────────────────────────────────────────────
  // The one player API route that belongs to the server rather than to a
  // deployment: Airlock TV, given only this machine's IP, asks here which
  // galleries exist. Local network only (player-api-spec.md section 17).
  if (urlPath === '/api/v1/galleries') return handleServerGalleries(req, res)

  // ── /d/<catalog>/<slug>/… ──────────────────────────────────────────────────
  const dep = urlPath.match(/^\/d\/([^/]+)\/([^/]+)(\/.*)?$/)
  if (dep) {
    const [, catalogSlug, slug, tailRaw] = dep
    const tail = tailRaw ?? ''

    if (!SLUG.test(catalogSlug) || !SLUG.test(slug)) {
      return send(res, 404, 'Not found')
    }

    // A bare /d/<catalog>/<slug> has to become /d/<catalog>/<slug>/ before the
    // page loads, or every relative fetch resolves one level too high. The
    // Location is RELATIVE on purpose: behind nginx the browser is at
    // /albums/<catalog>/<slug> and an absolute /d/… would send it somewhere
    // that does not exist from outside.
    if (tail === '') {
      return send(res, 301, '', 'text/plain', { Location: `${slug}/` })
    }

    // No dot-prefixed component anywhere under a deployment, and no '..'.
    // Checked ONCE, here, before anything decides what kind of request this is
    // - so .auth.json cannot be reached by the asset route, by the SPA
    // fallback, by the player API, or by a route added later that forgets. A
    // flat 404, not the application shell: a dotfile is not a page.
    if (tail.split('/').some((segment) => segment.startsWith('.'))) {
      return send(res, 404, 'Not found')
    }

    const dir = deploymentDir(catalogSlug, slug)
    if (!dir) {
      // Identical answer for "no such catalog", "no such deployment" and
      // "CATALOGS_ROOT is not configured", so the URL space cannot be walked.
      return send(res, 404, 'Not found')
    }

    const meta = readJson(path.join(dir, 'deployment.json')) ?? {}
    if (meta.enabled === false) return send(res, 404, 'Not found')

    const locked = fs.existsSync(path.join(dir, '.auth.json'))
    const ok = authorised(req, catalogSlug, slug)

    // The player API. Its own namespace under the deployment, so the gateway,
    // a bundle's Caddy and the subdomain form all reach it unchanged. Anything
    // under /api/ that it does not answer is a flat 404 - never the SPA shell,
    // which an app would take for a broken response.
    if (tail === '/api' || tail.startsWith('/api/')) {
      return handlePlayerApi(req, res, {
        catalogSlug, slug, dir, meta, locked, ok, tail: tail.slice('/api'.length),
      })
    }

    // POST /login
    if (tail === '/login' && method === 'POST') {
      let password = ''
      try { password = JSON.parse(await readBody(req)).password ?? '' } catch { /* empty */ }
      const result = checkPassword(req, catalogSlug, slug, dir, password)
      if (result.status === 'throttled') {
        return sendJson(res, 429, { error: 'Too many attempts. Try again shortly.' },
                        { 'Retry-After': String(result.wait) })
      }
      if (result.status === 'public') {
        return sendJson(res, 200, { ok: true })   // public; nothing to unlock
      }
      if (result.status === 'wrong') {
        return sendJson(res, 401, { error: 'That password is not right.' })
      }
      const session = makeSession(catalogSlug, slug, result.epoch)
      return sendJson(res, 200, { ok: true }, {
        'Set-Cookie': sessionCookie(req, catalogSlug, slug, session.value),
      })
    }

    if (tail === '/logout' && method === 'POST') {
      return sendJson(res, 200, { ok: true }, {
        'Set-Cookie': sessionCookie(req, catalogSlug, slug, null),
      })
    }

    if (method !== 'GET') return send(res, 405, 'Method not allowed')

    // deployment.json — the ONE thing a locked deployment answers, and it
    // answers with its name and the fact that it is locked. Not the album list,
    // not a photo count, not a folder name: those are the album list by another
    // route (spec section 5.3).
    if (tail === '/deployment.json') {
      if (locked && !ok) {
        return sendJson(res, 200, {
          slug: meta.slug ?? slug,
          name: meta.name ?? slug,
          requires_password: true,
          locked: true,
        })
      }
      return sendJson(res, 200, { ...meta, requires_password: locked, locked: false })
    }

    if (locked && !ok
        && (tail === '/albums.json' || tail.startsWith('/albums/'))) {
      // In front of the manifest AND the assets, not only the HTML. A gallery
      // that merely looks locked has its images one URL guess away.
      return sendJson(res, 401, { error: 'This gallery needs a password.' })
    }

    if (tail === '/albums.json') {
      const manifest = path.join(dir, 'albums.json')
      if (!fs.existsSync(manifest)) return sendJson(res, 200, [])
      return serveFile(manifest, res, { 'Cache-Control': 'no-cache' }, req)
    }

    if (tail.startsWith('/albums/')) {
      const real = resolveAsset(catalogSlug, slug, tail.slice('/albums/'.length))
      if (!real) return send(res, 404, 'Not found')
      return serveFile(real, res, { 'Cache-Control': mediaCacheControl(real, locked) }, req)
    }

    // Anything else under the deployment is the SPA: its shell, or one of the
    // hashed assets the shell asks for relative to this same prefix.
    return serveApp(tail, res, req)
  }

  // ── Legacy single-gallery mode ─────────────────────────────────────────────
  // ALBUM_ROOT served at the server root, exactly as before deployments existed.
  // Honoured for one release so an existing install does not go dark on upgrade.
  if (ALBUM_ROOT && method === 'GET') {
    if (urlPath === '/albums.json') {
      const manifest = path.join(ALBUM_ROOT, 'albums.json')
      if (fs.existsSync(manifest)) return serveFile(manifest, res)
      try {
        const folders = fs.readdirSync(ALBUM_ROOT, { withFileTypes: true })
          .filter((e) => e.isDirectory() && /^\d+$/.test(e.name))
          .map((e) => e.name).sort()
        return sendJson(res, 200, folders)
      } catch {
        return sendJson(res, 200, [])
      }
    }
    const legacy = urlPath.match(/^\/albums\/(\d+)\/(.+)$/)
    if (legacy) {
      const [, folder, rest] = legacy
      if (rest.split('/').some((s) => s.startsWith('.') )) return send(res, 404, 'Not found')
      const candidate = path.join(ALBUM_ROOT, folder, rest)
      try {
        const real = fs.realpathSync(candidate)
        // ALBUM_ROOT is <catalog>/cache/Albums and its links point up into
        // cache/Images, so cache/ is the containment boundary here too.
        if (containedReal(path.dirname(ALBUM_ROOT), real) && fs.statSync(real).isFile()) {
          return serveFile(real, res, {}, req)
        }
      } catch { /* falls through to 404 */ }
      return send(res, 404, 'Not found')
    }
  }

  if (method !== 'GET') return send(res, 405, 'Method not allowed')
  return serveApp(urlPath, res, req)
})

readCatalogIndex()

server.listen(PORT, () => {
  console.log(`album-gallery listening on http://0.0.0.0:${PORT}`)
  if (CATALOGS_ROOT) {
    console.log(`CATALOGS_ROOT: ${CATALOGS_ROOT}`)
    console.log(`  catalogs known: ${knownCatalogs().join(', ') || '(none yet)'}`)
    if (!fs.existsSync(CATALOGS_ROOT)) {
      console.warn(`  WARNING: ${CATALOGS_ROOT} does not exist. No deployment will resolve.`)
    }
  } else {
    console.warn(
      'album-gallery: CATALOGS_ROOT is not set, so /d/<catalog>/<slug>/ serves\n' +
      '  nothing. Set it to the catalogs root, mounted read-only.',
    )
  }
  if (ALBUM_ROOT) console.log(`ALBUM_ROOT (legacy): ${ALBUM_ROOT}`)
})
