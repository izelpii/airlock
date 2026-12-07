/**
 * What every route of the album gallery shares: where a deployment is, which of
 * its files may be served, who may see them, and how a file is sent.
 *
 * Moved out of server.mjs unchanged (documentation/specs/player-api-spec.md
 * section 3.1), so the web gallery and the player API (player-api.mjs) run ONE
 * containment check and ONE session check rather than two copies that drift -
 * and so a later, separate player service could import this file instead of
 * re-implementing the security-critical part (spec section 3.4).
 *
 * Standard library only, like the rest of this server: the image carries no
 * node_modules at run time.
 *
 * Two additions since the move, both in the session code:
 *   - authorised() also accepts the session value as `Authorization: Bearer`,
 *     for players that can send a header but not a cookie (spec section 5);
 *   - a session is signed with the deployment's EPOCH from .auth.json, so
 *     changing a deployment's password signs out every session issued under
 *     the old one (spec section 9, P3). No epoch means 0, which is every
 *     session issued before this existed.
 */

import crypto from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'

export const CATALOGS_ROOT = process.env.CATALOGS_ROOT
  ? path.resolve(process.env.CATALOGS_ROOT)
  : null

// A slug is a DNS label as well as a URL segment, because the subdomain form
// puts the catalog in the hostname. This is the same expression the backend
// validates with and the same one the nginx wildcard server_name uses, so a
// name accepted anywhere is routable everywhere.
export const SLUG = /^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$/

export const SESSION_TTL_MS = 30 * 24 * 60 * 60 * 1000   // 30 days

// Which gallery this is: the last commit to systems/album-gallery, baked in at
// build time (Dockerfile ARG). /health reports it, so the Publish to server
// button can tell a server still running an older gallery from this machine's
// (deployment-publish-to-server-spec.md section 9).
export const GALLERY_REVISION = process.env.GALLERY_REVISION || 'unknown'

const SECRET_FILE = 'session-secret'

/**
 * The key that signs password sessions, and where it came from.
 *
 * It used to be generated per process whenever ALBUM_SESSION_SECRET was unset -
 * which was every installation that had not set it by hand - so each restart of
 * this server (every deploy, every reboot) signed every visitor out of every
 * password-protected deployment. Kept in a file instead, it is generated once
 * per installation. The variable still wins, so a value set on purpose is never
 * replaced by the file.
 */
export function loadSessionSecret(env = process.env) {
  if (env.ALBUM_SESSION_SECRET) return { secret: env.ALBUM_SESSION_SECRET, source: 'environment' }
  const dir = env.ALBUM_STATE_DIR
  if (dir) {
    const file = path.join(dir, SECRET_FILE)
    try {
      const kept = fs.readFileSync(file, 'utf8').trim()
      if (kept.length >= 32) return { secret: kept, source: 'kept' }
    } catch (err) {
      if (err.code !== 'ENOENT') console.warn(`album-gallery: cannot read ${file}: ${err.message}`)
    }
    const fresh = crypto.randomBytes(32).toString('hex')
    try {
      fs.mkdirSync(dir, { recursive: true })
      // 'w' rather than 'wx': a file that exists but was unusable (empty, too
      // short) is replaced, not kept forever.
      fs.writeFileSync(file, fresh + '\n', { mode: 0o600 })
      return { secret: fresh, source: 'kept' }
    } catch (err) {
      console.warn(`album-gallery: cannot keep the session secret in ${file}: ${err.message}`)
    }
  }
  console.warn(
    'album-gallery: no ALBUM_SESSION_SECRET and no writable ALBUM_STATE_DIR. A key\n' +
    '  was generated for this process, so everyone signed in to a password-protected\n' +
    '  deployment will be signed out when this server restarts.',
  )
  return { secret: crypto.randomBytes(32).toString('hex'), source: 'process' }
}

const { secret: SESSION_SECRET, source: SESSION_SECRET_SOURCE } = loadSessionSecret()
export { SESSION_SECRET_SOURCE }

// ── Which server this is ──────────────────────────────────────────────────────

const SERVER_ID_FILE = 'server-id'
const SERVER_ID = /^[0-9a-f]{16}$/

/**
 * This installation's identity for Airlock TV (player-api-spec.md section 17):
 * a random id kept in the state folder beside the session secret, and the
 * machine's display name, which start-podman.sh passes in because a container
 * cannot see it.
 *
 * The id names the SERVER, not an address, so a TV that knows it finds the same
 * server again after the router hands the machine a new IP. The Bonjour
 * advertiser announces this same id (tools/advertise_galleries.py asks for it).
 */
export function loadServerIdentity(env = process.env) {
  const name = (env.AIRLOCK_SERVER_NAME ?? '').trim().slice(0, 63) || null
  const given = (env.AIRLOCK_SERVER_ID ?? '').trim().toLowerCase()
  if (SERVER_ID.test(given)) return { id: given, name }
  const dir = env.ALBUM_STATE_DIR
  if (dir) {
    const file = path.join(dir, SERVER_ID_FILE)
    try {
      const kept = fs.readFileSync(file, 'utf8').trim()
      if (SERVER_ID.test(kept)) return { id: kept, name }
    } catch (err) {
      if (err.code !== 'ENOENT') console.warn(`album-gallery: cannot read ${file}: ${err.message}`)
    }
    const fresh = crypto.randomBytes(8).toString('hex')
    try {
      fs.mkdirSync(dir, { recursive: true })
      fs.writeFileSync(file, fresh + '\n')
      return { id: fresh, name }
    } catch (err) {
      console.warn(`album-gallery: cannot keep the server id in ${file}: ${err.message}`)
    }
  }
  // Still works; a TV just cannot recognise this server across a restart.
  return { id: crypto.randomBytes(8).toString('hex'), name }
}

/**
 * True for a request that came straight from the local network: no proxy
 * headers (the gateway sets X-Real-IP and X-Forwarded-For on everything it
 * forwards, gateway/proxy.conf) and a private, link-local or loopback peer.
 *
 * Behind rootless podman the peer is the container network's gateway, which is
 * private too. What this refuses is a router port-forward straight to :3001 (a
 * public peer) and anything that arrived through the gateway.
 */
export function fromLocalNetwork(req) {
  const h = req.headers ?? {}
  if (h['x-forwarded-for'] || h['x-real-ip'] || h['forwarded']) return false
  return isLocalAddress(req.socket?.remoteAddress)
}

export function isLocalAddress(raw) {
  if (typeof raw !== 'string' || !raw) return false
  let addr = raw.toLowerCase()
  if (addr.startsWith('::ffff:') && addr.includes('.')) addr = addr.slice(7)
  const v4 = addr.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/)
  if (v4) {
    const [a, b] = [Number(v4[1]), Number(v4[2])]
    return a === 10 || a === 127 || (a === 172 && b >= 16 && b <= 31)
      || (a === 192 && b === 168) || (a === 169 && b === 254)
  }
  if (!addr.includes(':')) return false
  return addr === '::1' || /^fe[89ab][0-9a-f]?:/.test(addr) || /^f[cd][0-9a-f]{0,2}:/.test(addr)
}

// ── Sending files and JSON ────────────────────────────────────────────────────

const MIME = {
  '.html': 'text/html',
  '.js': 'application/javascript',
  '.mjs': 'application/javascript',
  '.css': 'text/css',
  '.json': 'application/json',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.png': 'image/png',
  '.gif': 'image/gif',
  '.webp': 'image/webp',
  '.avif': 'image/avif',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
  '.mp4': 'video/mp4',
  '.mov': 'video/quicktime',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.txt': 'text/plain',
}

export function mime(filePath) {
  return MIME[path.extname(filePath).toLowerCase()] ?? 'application/octet-stream'
}

/**
 * Serve a file, honouring HTTP range requests.
 *
 * Ranges matter here because deployed albums now carry video. A browser seeking
 * in a <video> asks for a byte range; a server that answers 200 with the whole
 * file cannot be seeked, and Safari - which probes with `Range: bytes=0-1`
 * before it will play anything - may refuse the video outright. Streaming the
 * whole body was fine while every asset was a JPEG and is not any more.
 *
 * `req` is optional so the static-asset callers that never need a range can
 * keep calling this with two arguments.
 */
export function serveFile(filePath, res, extraHeaders = {}, req = null) {
  let stat
  try {
    stat = fs.statSync(filePath)
  } catch {
    return send(res, 404, 'Not found')
  }
  const size = stat.size

  res.setHeader('Content-Type', mime(filePath))
  res.setHeader('Accept-Ranges', 'bytes')
  // Validators, so a browser holding a copy can ask "still the same?" and get a
  // bodyless 304 instead of the whole photo again. Size + mtime, the same
  // weak validator nginx uses: a re-rendered file changes at least one.
  const etag = `W/"${size.toString(16)}-${Math.floor(stat.mtimeMs).toString(16)}"`
  res.setHeader('ETag', etag)
  res.setHeader('Last-Modified', stat.mtime.toUTCString())
  for (const [k, v] of Object.entries(extraHeaders)) res.setHeader(k, v)

  if (notModified(req, etag, stat.mtime)) {
    res.statusCode = 304
    res.removeHeader('Content-Type')
    return res.end()
  }

  const rangeHeader = req?.headers?.range
  const match = rangeHeader ? /^bytes=(\d*)-(\d*)$/.exec(rangeHeader.trim()) : null
  if (match) {
    const [, rawStart, rawEnd] = match
    let start
    let end
    if (rawStart === '') {
      // A suffix range: the LAST n bytes.
      const suffix = Number(rawEnd)
      if (!Number.isFinite(suffix) || suffix <= 0) {
        return send(res, 416, 'Range not satisfiable', 'text/plain',
          { 'Content-Range': `bytes */${size}` })
      }
      start = Math.max(0, size - suffix)
      end = size - 1
    } else {
      start = Number(rawStart)
      end = rawEnd === '' ? size - 1 : Number(rawEnd)
    }
    if (!Number.isFinite(start) || !Number.isFinite(end) || start > end || start >= size) {
      return send(res, 416, 'Range not satisfiable', 'text/plain',
        { 'Content-Range': `bytes */${size}` })
    }
    end = Math.min(end, size - 1)
    res.statusCode = 206
    res.setHeader('Content-Range', `bytes ${start}-${end}/${size}`)
    res.setHeader('Content-Length', String(end - start + 1))
    return fs.createReadStream(filePath, { start, end }).pipe(res)
  }

  res.setHeader('Content-Length', String(size))
  fs.createReadStream(filePath).pipe(res)
}

/**
 * True when the request's conditional headers say the browser's copy is current.
 * If-None-Match wins over If-Modified-Since when both are sent (RFC 9110 13.2.2).
 */
export function notModified(req, etag, mtime) {
  if (!req || (req.method && req.method !== 'GET' && req.method !== 'HEAD')) return false
  const inm = req.headers?.['if-none-match']
  if (inm) {
    return inm.split(',').map((t) => t.trim().replace(/^W\//, ''))
      .some((t) => t === '*' || t === etag.replace(/^W\//, ''))
  }
  if (!mtime) return false
  const ims = req.headers?.['if-modified-since']
  if (ims) {
    const since = Date.parse(ims)
    // HTTP dates have whole seconds; compare at that resolution.
    return Number.isFinite(since) && Math.floor(mtime.getTime() / 1000) * 1000 <= since
  }
  return false
}

// ── Browser caching ───────────────────────────────────────────────────────────
// What each kind of file may be reused for without asking again.
//
//   photos, videos, thumbnails   7 days fresh, then up to 30 more served from
//                                the cache while it checks in the background.
//                                Their names carry the original's fingerprint,
//                                so a URL nearly always means the same bytes;
//                                the rare re-render (a new video proxy) reaches
//                                a returning visitor within a week.
//   album/section manifests      always checked (no-cache): a republish must
//                                show at once. The check is a 304 when nothing
//                                changed, so it costs a round trip, not a body.
//
// "private" for a password-protected gallery: only the visitor's own browser
// may keep it, never a shared cache between them and this server.
const MEDIA_MAX_AGE = 7 * 24 * 3600
const MEDIA_STALE = 30 * 24 * 3600

export function mediaCacheControl(filePath, locked) {
  if (path.extname(filePath).toLowerCase() === '.json') return 'no-cache'
  return `${locked ? 'private' : 'public'}, max-age=${MEDIA_MAX_AGE}, `
    + `stale-while-revalidate=${MEDIA_STALE}`
}

export function send(res, status, body, type = 'text/plain', headers = {}) {
  res.statusCode = status
  res.setHeader('Content-Type', type)
  for (const [k, v] of Object.entries(headers)) res.setHeader(k, v)
  res.end(body)
}

export function sendJson(res, status, value, headers = {}) {
  send(res, status, JSON.stringify(value), 'application/json', headers)
}

// ── Catalog slug → directory ──────────────────────────────────────────────────
//
// The URL names a catalog by SLUG; the filesystem names it by directory. The
// backend writes the one mapping that cannot be derived — <CATALOGS_ROOT>/
// catalogs.json, {slug: directory-name} — on catalog create, rename and delete.
//
// Read at boot and refreshed on a miss, rate-limited so an unknown slug cannot
// turn into a disk read per request. Directory NAMES, never absolute paths:
// this container's CATALOGS_ROOT is not the backend's.

let catalogIndex = {}
let catalogIndexReadAt = 0
const CATALOG_INDEX_MIN_INTERVAL_MS = 1000

export function readCatalogIndex() {
  catalogIndexReadAt = Date.now()
  if (!CATALOGS_ROOT) return
  try {
    const raw = fs.readFileSync(path.join(CATALOGS_ROOT, 'catalogs.json'), 'utf8')
    const parsed = JSON.parse(raw)
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      catalogIndex = parsed
    }
  } catch {
    // Absent on a machine with no catalogs yet, and unreadable during the
    // instant the backend replaces it. Neither is worth a stack trace; the
    // previous mapping stays in effect.
  }
}

/** The catalog slugs currently known, re-read under the same staleness rule. */
export function knownCatalogs() {
  if (CATALOGS_ROOT && fs.existsSync(CATALOGS_ROOT)
      && Date.now() - catalogIndexReadAt > CATALOG_INDEX_MIN_INTERVAL_MS) {
    readCatalogIndex()
  }
  return Object.keys(catalogIndex)
}

/**
 * The absolute catalog directory for a URL slug, or null.
 *
 * The slug arrives from the path or, under the subdomain form, from the Host
 * header — so it is never joined to a path directly. It is matched against the
 * label grammar, looked up in the index, and only the DIRECTORY NAME that comes
 * back is joined. Three steps, because this route is reachable from outside.
 */
export function catalogDirFor(slug) {
  if (!CATALOGS_ROOT || !SLUG.test(slug)) return null
  let dir = catalogIndex[slug]
  if (dir === undefined && Date.now() - catalogIndexReadAt > CATALOG_INDEX_MIN_INTERVAL_MS) {
    readCatalogIndex()
    dir = catalogIndex[slug]
  }
  if (typeof dir !== 'string' || !dir || dir.includes('/') || dir.includes('\\')
      || dir === '.' || dir === '..') {
    return null
  }
  const resolved = path.join(CATALOGS_ROOT, dir)
  return contained(CATALOGS_ROOT, resolved) ? resolved : null
}

/** True when *child* is *parent* or sits underneath it. */
export function contained(parent, child) {
  const rel = path.relative(parent, child)
  return rel === '' || (!rel.startsWith('..') && !path.isAbsolute(rel))
}

/**
 * contained(), with BOTH sides fully resolved first.
 *
 * Use this whenever the child has been through realpath, because then the
 * parent must be too. A mount point is very often itself a symlink - on macOS
 * /var is /private/var, and the catalogs root under a container bind mount can
 * be one anywhere - so comparing a resolved child against an unresolved parent
 * rejects perfectly legitimate files. That failure is silent and looks exactly
 * like "the album is empty".
 */
export function containedReal(parent, realChild) {
  let realParent
  try {
    realParent = fs.realpathSync(parent)
  } catch {
    return false
  }
  return contained(realParent, realChild)
}

// ── Deployments ───────────────────────────────────────────────────────────────

export function deploymentDir(catalogSlug, slug) {
  if (!SLUG.test(slug)) return null
  const catalogDir = catalogDirFor(catalogSlug)
  if (!catalogDir) return null
  const dir = path.join(catalogDir, 'cache', 'Deployments', slug)
  return fs.existsSync(dir) ? dir : null
}

export function readJson(file) {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'))
  } catch {
    return null
  }
}

/**
 * Resolve one asset request inside a deployment, or null.
 *
 * Three independent checks, because a link to a deployment is the part of this
 * system most likely to be public:
 *
 *  1. No path component may start with '.', and none may be '..'. That refuses
 *     .auth.json by name and refuses textual escape from the deployment.
 *  2. The album folder must appear in albums.json. The MANIFEST is what decides
 *     what exists — never the directory listing — so a folder left behind by an
 *     older deployment is not reachable, and a packed bundle behaves the same
 *     way on a host that has no directories to list.
 *  3. The real path, after every symlink is followed, must land inside the
 *     catalog's cache/ directory. The album links point OUT of the deployment
 *     (../../Albums/00001) and on again into cache/Images, so cache/ is the real
 *     boundary — and it is the same one that withholds the originals,
 *     workflow_results.db and the face crops.
 */
export function resolveAsset(catalogSlug, slug, relPath) {
  const dir = deploymentDir(catalogSlug, slug)
  if (!dir) return null

  const parts = relPath.split('/').filter((s) => s.length > 0)
  if (parts.length === 0) return null
  if (parts.some((s) => s.startsWith('.'))) return null

  const [folder, ...rest] = parts
  if (!/^\d+$/.test(folder) || rest.length === 0) return null

  const manifest = readJson(path.join(dir, 'albums.json'))
  if (!Array.isArray(manifest) || !manifest.includes(folder)) return null

  const candidate = path.join(dir, folder, ...rest)
  let real
  try {
    real = fs.realpathSync(candidate)
  } catch {
    return null
  }
  const catalogCache = path.join(catalogDirFor(catalogSlug), 'cache')
  if (!containedReal(catalogCache, real)) return null
  if (!fs.statSync(real).isFile()) return null
  return real
}

// ── Password sessions ─────────────────────────────────────────────────────────
//
// A form and a signed cookie, not nginx basic auth. Basic auth would have been
// one htpasswd line, but its dialog cannot be styled or explained, it has no
// sign-out, and it does not grow into the per-deployment users this is meant to
// become. A session is the thing that grows.
//
// The value is  cat|slug|expiry|sig            (epoch 0, as every session was
//          or   cat|slug|expiry|epoch|sig      before epochs existed)
// The 4-part form is still what an epoch-0 deployment issues, so nothing about
// a deployment whose password has never changed looks different on the wire.

export function cookieName(catalogSlug, slug) {
  // Keyed on BOTH halves: unlocking family/summer-2019 must grant nothing on
  // work/summer-2019, which is a real pair of URLs under this scheme.
  return `sb_album_${catalogSlug}_${slug}`.replace(/-/g, '_')
}

function sign(payload) {
  return crypto.createHmac('sha256', SESSION_SECRET).update(payload).digest('hex')
}

/** The deployment's password epoch from .auth.json: a non-negative integer, 0 when absent. */
export function deploymentEpoch(dir) {
  const stored = dir ? readJson(path.join(dir, '.auth.json')) : null
  const epoch = stored?.epoch
  return Number.isInteger(epoch) && epoch >= 0 ? epoch : 0
}

/** {value, expiresAt} for a new session on this deployment. */
export function makeSession(catalogSlug, slug, epoch = 0) {
  const expiresAt = Date.now() + SESSION_TTL_MS
  const payload = epoch > 0
    ? `${catalogSlug}|${slug}|${expiresAt}|${epoch}`
    : `${catalogSlug}|${slug}|${expiresAt}`
  return { value: `${payload}|${sign(payload)}`, expiresAt }
}

export function sessionValid(value, catalogSlug, slug, epoch = 0) {
  if (typeof value !== 'string') return false
  const parts = value.split('|')
  if (parts.length !== 4 && parts.length !== 5) return false
  const [cat, dep, expiry] = parts
  const sig = parts[parts.length - 1]
  const given_epoch = parts.length === 5 ? parts[3] : '0'
  if (cat !== catalogSlug || dep !== slug) return false
  if (!/^\d+$/.test(expiry) || Number(expiry) < Date.now()) return false
  if (!/^\d+$/.test(given_epoch) || Number(given_epoch) !== epoch) return false
  const expected = Buffer.from(sign(parts.slice(0, -1).join('|')), 'utf8')
  const given = Buffer.from(sig, 'utf8')
  return expected.length === given.length && crypto.timingSafeEqual(expected, given)
}

/** The Set-Cookie value that carries a session, or clears it with an empty value. */
export function sessionCookie(req, catalogSlug, slug, value) {
  const name = cookieName(catalogSlug, slug)
  if (!value) return `${name}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax`
  const secure = (req.headers['x-forwarded-proto'] === 'https') ? '; Secure' : ''
  return `${name}=${value}; Path=/; Max-Age=${SESSION_TTL_MS / 1000}; HttpOnly; `
    + `SameSite=Lax${secure}`
}

export function parseCookies(req) {
  const header = req.headers.cookie
  if (!header) return {}
  const out = {}
  for (const piece of header.split(';')) {
    const idx = piece.indexOf('=')
    if (idx < 0) continue
    out[piece.slice(0, idx).trim()] = piece.slice(idx + 1).trim()
  }
  return out
}

/** The token from `Authorization: Bearer <token>`, or null. */
export function bearerToken(req) {
  const header = req.headers.authorization
  if (typeof header !== 'string') return null
  const match = /^Bearer\s+(\S+)\s*$/i.exec(header)
  return match ? match[1] : null
}

/**
 * True when the request may see this deployment's contents.
 *
 * The cookie the web gallery sets, OR the same value as a Bearer token: a
 * native player's video component can often send only one of the two (AVPlayer
 * a cookie, ExoPlayer a header), so both carry exactly the same credential.
 */
export function authorised(req, catalogSlug, slug) {
  const dir = deploymentDir(catalogSlug, slug)
  if (!dir) return false
  if (!fs.existsSync(path.join(dir, '.auth.json'))) return true   // public
  const epoch = deploymentEpoch(dir)
  return sessionValid(parseCookies(req)[cookieName(catalogSlug, slug)], catalogSlug, slug, epoch)
    || sessionValid(bearerToken(req), catalogSlug, slug, epoch)
}

/**
 * Verify a password against the hash the BACKEND wrote.
 *
 * The format is Werkzeug's — `scrypt:N:r:p$salt$hex` — because auth.py hashes
 * user passwords with exactly that, and one answer to "how does this system
 * hash a password" is worth more than a second implementation here. This side
 * only ever verifies; it never writes a hash.
 */
export function verifyPassword(stored, password) {
  try {
    const [method, salt, want] = String(stored).split('$')
    const [scheme, N, r, p] = method.split(':')
    if (scheme !== 'scrypt') return false
    const n = Number(N), rr = Number(r), pp = Number(p)
    const got = crypto.scryptSync(password, salt, want.length / 2, {
      N: n, r: rr, p: pp, maxmem: 132 * n * rr * pp + 1024,
    })
    const expected = Buffer.from(want, 'hex')
    return got.length === expected.length && crypto.timingSafeEqual(got, expected)
  } catch {
    return false
  }
}

// Login throttling, the same shape auth.py uses and for a stronger reason: a
// gallery link is the part of this system most likely to be public. Keyed on
// the deployment AND the client address, so neither one deployment nor one
// client can be hammered. In memory on purpose — losing the counters on restart
// is acceptable and avoids a dependency. ONE map for every route that checks a
// password (/login and the player API's /session), so a deployment cannot be
// attacked twice as fast through two doors.
const ATTEMPTS = new Map()
const MAX_ATTEMPTS = 10
const WINDOW_MS = 15 * 60 * 1000
const MAX_LOCKOUT_MS = 15 * 60 * 1000

export function throttleKeys(catalogSlug, slug, req) {
  const address = (req.headers['x-forwarded-for'] || '').split(',')[0].trim()
    || req.socket.remoteAddress || 'unknown'
  return [`d:${catalogSlug}/${slug}`, `a:${address}|${catalogSlug}/${slug}`]
}

export function retryAfter(keys) {
  const now = Date.now()
  let wait = 0
  for (const key of keys) {
    const state = ATTEMPTS.get(key)
    if (state && state.until > now) wait = Math.max(wait, Math.ceil((state.until - now) / 1000))
  }
  return wait
}

export function recordFailure(keys) {
  const now = Date.now()
  for (const key of keys) {
    const state = ATTEMPTS.get(key) ?? { count: 0, first: now, until: 0 }
    if (now - state.first > WINDOW_MS) { state.count = 0; state.first = now }
    state.count += 1
    if (state.count >= MAX_ATTEMPTS) {
      const over = state.count - MAX_ATTEMPTS
      state.until = now + Math.min(60_000 * 2 ** over, MAX_LOCKOUT_MS)
    }
    ATTEMPTS.set(key, state)
  }
}

export function recordSuccess(keys) {
  for (const key of keys) ATTEMPTS.delete(key)
}

export function readBody(req) {
  return new Promise((resolve) => {
    let body = ''
    req.on('data', (chunk) => {
      body += chunk
      if (body.length > 8192) { body = body.slice(0, 8192); req.destroy() }
    })
    req.on('end', () => resolve(body))
    req.on('error', () => resolve(''))
  })
}

/**
 * Check a password for a deployment, sharing the throttle.
 *
 * {status: 'ok', epoch} | {status: 'public'} | {status: 'wrong'} |
 * {status: 'throttled', wait}. The one place /login and /session decide.
 */
export function checkPassword(req, catalogSlug, slug, dir, password) {
  const keys = throttleKeys(catalogSlug, slug, req)
  const wait = retryAfter(keys)
  if (wait > 0) return { status: 'throttled', wait }
  const stored = readJson(path.join(dir, '.auth.json'))
  if (!stored?.password_hash) return { status: 'public' }
  if (!verifyPassword(stored.password_hash, String(password ?? ''))) {
    recordFailure(keys)
    return { status: 'wrong' }
  }
  recordSuccess(keys)
  return { status: 'ok', epoch: deploymentEpoch(dir) }
}
