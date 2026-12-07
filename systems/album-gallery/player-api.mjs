/**
 * The player API: what a native app (Apple TV, Android TV, anything that speaks
 * HTTPS and plays an MP4) uses to browse and play a deployment.
 *
 *   documentation/specs/player-api-spec.md
 *
 * Mounted by server.mjs under each deployment:
 *
 *   GET    /d/<catalog>/<slug>/api/v1/info              name, lock state, capabilities [open]
 *   POST   /d/<catalog>/<slug>/api/v1/session           password -> token              [open, throttled]
 *   DELETE /d/<catalog>/<slug>/api/v1/session           clears the cookie
 *   GET    /d/<catalog>/<slug>/api/v1/albums            albums with covers and counts  [gated]
 *   GET    /d/<catalog>/<slug>/api/v1/albums/<folder>   categories and sections        [gated]
 *   GET    /d/<catalog>/<slug>/api/v1/playlist          flat, paged, playable items    [gated]
 *
 * And one route for the whole server, not under any deployment:
 *
 *   GET    /api/v1/galleries                            this server and its galleries  [local only]
 *
 * A READ-ONLY PROJECTION of the files the backend publishes (albums.json,
 * deployment.json, album.json, section-<id>.json). Nothing here is stored and
 * nothing is written, so a republish shows in an app exactly when it shows on
 * the web, and the two can never disagree about what a deployment holds.
 *
 * Media are NOT served here. Every URL this returns points at the gallery's
 * existing media route (/d/<c>/<s>/albums/<folder>/<file>), RELATIVE to the URL
 * the app fetched, so the browser and every app share one code path, one cache
 * key and one containment check - and the URLs work under any prefix (the
 * gateway's /gallery/…, a bundle's Caddy, a subdomain).
 *
 * Every manifest is read through resolveAsset(), the same three checks the
 * media route runs (no dot-segments, folder listed in albums.json, real path
 * inside the catalog's cache/). Standard library only.
 */

import crypto from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'

import {
  GALLERY_REVISION, SESSION_TTL_MS, SLUG,
  resolveAsset, readJson, sendJson, notModified, readBody,
  checkPassword, makeSession, sessionCookie, cookieName,
  knownCatalogs, catalogDirFor, fromLocalNetwork, loadServerIdentity,
} from './gallery-core.mjs'

export const PLAYER_API_VERSION = 1

const CAPABILITIES = ['playlist', 'bearer', 'cookie', 'order:album', 'order:date', 'order:shuffle']
const PAGE_DEFAULT = 200
const PAGE_MAX = 500
const SCREEN_DEFAULT = 1920
const SCREEN_MIN = 640
const SCREEN_MAX = 7680

// ── Parsed manifests, cached by (path, mtime, size) ──────────────────────────
// A republish rewrites the file through a rename, so its mtime changes and the
// cached copy is never served stale. Small and least-recently-used: a large
// deployment is a few dozen section files, a few MB of JSON in all.

const MANIFEST_CACHE_MAX = 64
const manifestCache = new Map()

function readManifest(realPath) {
  let stat
  try {
    stat = fs.statSync(realPath)
  } catch {
    return null
  }
  const hit = manifestCache.get(realPath)
  if (hit && hit.mtimeMs === stat.mtimeMs && hit.size === stat.size) {
    manifestCache.delete(realPath)          // refresh its place in the LRU order
    manifestCache.set(realPath, hit)
    return hit.data
  }
  const data = readJson(realPath)
  manifestCache.set(realPath, { mtimeMs: stat.mtimeMs, size: stat.size, data })
  while (manifestCache.size > MANIFEST_CACHE_MAX) {
    manifestCache.delete(manifestCache.keys().next().value)
  }
  return data
}

// Built playlists, for paging: one selection is built once and sliced, rather
// than re-read for every page. Keyed on the revision, so a republish starts over.
const PLAYLIST_CACHE_MAX = 16
const PLAYLIST_TTL_MS = 10 * 60 * 1000
const playlistCache = new Map()

function cachedPlaylist(key, build) {
  const now = Date.now()
  const hit = playlistCache.get(key)
  if (hit && now - hit.at < PLAYLIST_TTL_MS) return hit.value
  const value = build()
  playlistCache.set(key, { at: now, value })
  while (playlistCache.size > PLAYLIST_CACHE_MAX) {
    playlistCache.delete(playlistCache.keys().next().value)
  }
  return value
}

// ── Reading a deployment ──────────────────────────────────────────────────────

/** The album folders this deployment shows, in its own order. */
function deploymentFolders(dir) {
  const list = readJson(path.join(dir, 'albums.json'))
  return Array.isArray(list) ? list.filter((f) => typeof f === 'string' && /^\d+$/.test(f)) : []
}

/**
 * An opaque token that changes whenever anything this API reads changes.
 *
 * deployment.json's generated_at alone is not enough: rebuilding one album
 * rewrites its album.json without republishing the deployment. Every section
 * file is rewritten together with its album.json, so album.json's stat stands
 * for its sections too.
 */
function revisionOf(ctx, folders) {
  const hash = crypto.createHash('sha1')
  hash.update(String(ctx.meta.generated_at ?? ''))
  for (const name of ['deployment.json', 'albums.json']) {
    try {
      const s = fs.statSync(path.join(ctx.dir, name))
      hash.update(`|${name}:${s.mtimeMs}:${s.size}`)
    } catch { /* absent */ }
  }
  for (const folder of folders) {
    const real = resolveAsset(ctx.catalogSlug, ctx.slug, `${folder}/album.json`)
    if (!real) continue
    try {
      const s = fs.statSync(real)
      hash.update(`|${folder}:${s.mtimeMs}:${s.size}`)
    } catch { /* gone between the two calls */ }
  }
  return hash.digest('hex').slice(0, 16)
}

/** album.json for one folder, through the media route's checks, or null. */
function loadAlbum(ctx, folder) {
  const real = resolveAsset(ctx.catalogSlug, ctx.slug, `${folder}/album.json`)
  if (!real) return null
  const album = readManifest(real)
  return album && typeof album === 'object' && !Array.isArray(album) ? album : null
}

/**
 * A section's photos. Format 2 keeps them in section-<id>.json beside album.json;
 * format 1 (older packed bundles) carries them inline.
 */
function sectionPhotos(ctx, folder, section) {
  if (Array.isArray(section.photos)) return section.photos
  const file = section.photos_file
  if (typeof file !== 'string' || !/^[A-Za-z0-9_-]+\.json$/.test(file)) return []
  const real = resolveAsset(ctx.catalogSlug, ctx.slug, `${folder}/${file}`)
  if (!real) return []
  const data = readManifest(real)
  return Array.isArray(data?.photos) ? data.photos : []
}

function albumTitle(ctx, folder, album) {
  const entry = Array.isArray(ctx.meta.albums)
    ? ctx.meta.albums.find((a) => a && a.folder === folder) : null
  return entry?.title || album?.name || folder
}

/**
 * The album's sections in the order the web gallery shows them: the root's own
 * sections, then each category depth-first, siblings by (position, id). A
 * category whose parent is missing, or that sits in a cycle, goes to the root;
 * a section naming a missing category goes to the root. Nothing is dropped -
 * the same rules as app/src/categoryTree.ts.
 */
function categoryTree(album) {
  const categories = Array.isArray(album.categories) ? album.categories : []
  const sections = Array.isArray(album.sections) ? album.sections : []
  const known = new Set(categories.map((c) => c.id))
  const childrenOf = new Map()
  const attach = (parent, category) => {
    if (!childrenOf.has(parent)) childrenOf.set(parent, [])
    childrenOf.get(parent).push(category)
  }
  for (const c of categories) {
    attach(c.parent_id != null && known.has(c.parent_id) ? c.parent_id : null, c)
  }
  const reached = new Set()
  const queue = [null]
  while (queue.length) {
    const current = queue.shift()
    for (const child of childrenOf.get(current) ?? []) {
      if (reached.has(child.id)) continue
      reached.add(child.id)
      queue.push(child.id)
    }
  }
  for (const c of categories) {
    if (reached.has(c.id)) continue
    const parent = c.parent_id != null && known.has(c.parent_id) ? c.parent_id : null
    if (parent !== null) {
      childrenOf.set(parent, (childrenOf.get(parent) ?? []).filter((x) => x.id !== c.id))
    }
    attach(null, c)
    reached.add(c.id)
  }
  const sectionsOf = new Map()
  for (const s of sections) {
    const key = s.category_id != null && known.has(s.category_id) ? s.category_id : null
    if (!sectionsOf.has(key)) sectionsOf.set(key, [])
    sectionsOf.get(key).push(s)
  }
  const byPosition = (a, b) => (a.position ?? 0) - (b.position ?? 0) || (a.id ?? 0) - (b.id ?? 0)
  const build = (category) => {
    const id = category === null ? null : category.id
    return {
      category,
      sections: [...(sectionsOf.get(id) ?? [])].sort(byPosition),
      children: [...(childrenOf.get(id) ?? [])].sort(byPosition).map(build),
    }
  }
  return build(null)
}

function sectionsInOrder(album) {
  const out = []
  const walk = (node) => {
    out.push(...node.sections)
    node.children.forEach(walk)
  }
  walk(categoryTree(album))
  return out
}

// ── URLs ──────────────────────────────────────────────────────────────────────

/**
 * A media URL relative to the requesting route. `up` is how many path segments
 * lie between that route's directory and the deployment root:
 *   …/api/v1/playlist        -> directory …/api/v1/         -> up 2
 *   …/api/v1/albums/00004    -> directory …/api/v1/albums/  -> up 3
 */
function mediaUrl(up, folder, file) {
  if (typeof file !== 'string' || !file) return null
  return '../'.repeat(up) + ['albums', folder, ...file.split('/')]
    .map(encodeURIComponent).join('/')
}

function coverOf(up, folder, cover) {
  if (!cover || !cover.alt_path) return null
  return {
    image: mediaUrl(up, folder, cover.alt_path),
    thumb: mediaUrl(up, folder, cover.thumb_path),
    width: cover.width ?? null,
    height: cover.height ?? null,
  }
}

// ── Choosing the image for a screen ───────────────────────────────────────────

/**
 * The derivative to show a photo with on a screen whose long edge is `screen`
 * pixels (16:9), from what this server actually has (player-api-spec 4.5):
 * the smallest source that covers the screen when the photo is fitted to it,
 * else the largest. `packed` is deployment.json's packed_rungs, or null.
 */
export function chooseImage(photo, screen, packed) {
  const base = photo.alt_path
    ? { rung: 'base', path: photo.alt_path, width: photo.width, height: photo.height }
    : null
  let candidates = Array.isArray(photo.sources)
    ? photo.sources.filter((s) => s && s.path && s.width && s.height)
    : []
  if (packed) candidates = candidates.filter((s) => packed.has(String(s.rung)))
  if (candidates.length === 0) return base
  candidates.sort((a, b) => a.width - b.width)

  const shortEdge = Math.round(screen * 9 / 16)
  const w = photo.width || candidates[candidates.length - 1].width
  const h = photo.height || candidates[candidates.length - 1].height
  // The width the photo occupies when fitted inside screen x shortEdge.
  const needed = h > 0 ? Math.min(screen, Math.round(shortEdge * w / h)) : screen
  return candidates.find((s) => s.width >= needed) ?? candidates[candidates.length - 1]
}

// ── Building a playlist ───────────────────────────────────────────────────────

/** Deterministic shuffle (mulberry32 + Fisher-Yates), so pages agree for one seed. */
function shuffled(items, seed) {
  let state = seed >>> 0
  const random = () => {
    state = (state + 0x6D2B79F5) >>> 0
    let t = state
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
  const out = items.slice()
  for (let i = out.length - 1; i > 0; i -= 1) {
    const j = Math.floor(random() * (i + 1))
    ;[out[i], out[j]] = [out[j], out[i]]
  }
  return out
}

/**
 * One playlist entry for one manifest photo, or null when it cannot be shown.
 * `up` is the relative depth of the playlist route (2).
 */
function itemFor(photo, folder, section, title, screen, packed, up) {
  if (!photo || typeof photo !== 'object') return null
  const id = `${folder}:${section.id}:${photo.file_id}`
  const caption = {
    album: title,
    section: section.name ?? null,
    location: photo.location ?? null,
    people: Array.isArray(photo.people) ? photo.people : [],
  }
  const thumbs = Array.isArray(photo.thumbnails) ? photo.thumbnails : []
  const thumb = thumbs.length ? mediaUrl(up, folder, thumbs[0].path) : null
  const common = { id, datetime: photo.datetime ?? null, thumb_url: thumb, caption }

  if (photo.media_type === 'video') {
    const poster = photo.poster_path || photo.alt_path || null
    if (photo.video_path) {
      return {
        ...common,
        media_type: 'video',
        url: mediaUrl(up, folder, photo.video_path),
        width: photo.width ?? null,
        height: photo.height ?? null,
        poster_url: mediaUrl(up, folder, poster),
        duration_seconds: typeof photo.duration_seconds === 'number' ? photo.duration_seconds : null,
      }
    }
    if (!poster) return null
    // The web gallery's degradation: the still, marked, rather than nothing.
    return {
      ...common,
      media_type: 'image',
      unplayable_video: true,
      url: mediaUrl(up, folder, poster),
      width: photo.width ?? null,
      height: photo.height ?? null,
      fallback_url: mediaUrl(up, folder, poster),
    }
  }

  const chosen = chooseImage(photo, screen, packed)
  if (!chosen) return null
  return {
    ...common,
    media_type: 'image',
    url: mediaUrl(up, folder, chosen.path),
    width: chosen.width ?? photo.width ?? null,
    height: chosen.height ?? photo.height ?? null,
    fallback_url: mediaUrl(up, folder, photo.alt_path || chosen.path),
  }
}

function buildPlaylist(ctx, selection, opts) {
  const packed = Array.isArray(ctx.meta.packed_rungs)
    ? new Set(ctx.meta.packed_rungs.map(String)) : null
  const items = []
  let skipped = 0
  for (const folder of selection.folders) {
    const album = loadAlbum(ctx, folder)
    if (!album) continue
    const title = albumTitle(ctx, folder, album)
    for (const section of sectionsInOrder(album)) {
      if (selection.sections && !selection.sections.has(Number(section.id))) continue
      const photos = [...sectionPhotos(ctx, folder, section)]
        .sort((a, b) => (a.position ?? 0) - (b.position ?? 0))
      for (const photo of photos) {
        const item = itemFor(photo, folder, section, title, opts.screen, packed, 2)
        if (!item) { skipped += 1; continue }
        if (opts.media === 'images' && (item.media_type !== 'image' || item.unplayable_video)) continue
        if (opts.media === 'videos' && !(item.media_type === 'video' || item.unplayable_video)) continue
        items.push(item)
      }
    }
  }
  let ordered = items
  if (opts.order === 'date') {
    // Undated last; a stable sort keeps album order among equals.
    ordered = items
      .map((item, index) => ({ item, index }))
      .sort((a, b) => {
        const x = a.item.datetime, y = b.item.datetime
        if (x && y && x !== y) return x < y ? -1 : 1
        if (!x !== !y) return x ? -1 : 1
        return a.index - b.index
      })
      .map((e) => e.item)
  } else if (opts.order === 'shuffle') {
    ordered = shuffled(items, opts.seed)
  }
  return { items: ordered, skipped }
}

// ── Responses ─────────────────────────────────────────────────────────────────

function apiError(res, status, code, message, headers = {}) {
  return sendJson(res, status, { error: code, message }, headers)
}

/**
 * Send JSON with an ETag derived from the revision and the request, so an app
 * polling for changes gets a 304 instead of the body.
 */
function sendCached(req, res, value, revision, extra = '') {
  const etag = `W/"${crypto.createHash('sha1')
    .update(`${PLAYER_API_VERSION}|${GALLERY_REVISION}|${revision}|${req.url}|${extra}`)
    .digest('hex').slice(0, 20)}"`
  const headers = { 'Cache-Control': 'no-cache', ETag: etag }
  if (notModified(req, etag, null)) {
    res.statusCode = 304
    for (const [k, v] of Object.entries(headers)) res.setHeader(k, v)
    return res.end()
  }
  return sendJson(res, 200, value, headers)
}

function requireAccess(ctx, res) {
  if (ctx.locked && !ctx.ok) {
    apiError(res, 401, 'password_required', 'This gallery needs a password.')
    return false
  }
  return true
}

function intParam(value, fallback) {
  if (value === null || value === undefined || value === '') return fallback
  return /^\d+$/.test(value) ? Number(value) : NaN
}

// ── Routes ────────────────────────────────────────────────────────────────────

function routeInfo(req, res, ctx) {
  const open = !ctx.locked || ctx.ok
  const body = {
    api: 'airlock-player',
    version: PLAYER_API_VERSION,
    slug: ctx.meta.slug ?? ctx.slug,
    name: ctx.meta.name ?? ctx.slug,
    requires_password: ctx.locked,
    locked: ctx.locked && !ctx.ok,
    gallery_revision: GALLERY_REVISION,
    capabilities: CAPABILITIES,
  }
  // Locked and not signed in: the name and the lock, as deployment.json says in
  // that state - never a title, a count or a folder (album-deployment-spec 5.3).
  if (open) body.description = ctx.meta.description ?? null
  const revision = open ? revisionOf(ctx, deploymentFolders(ctx.dir)) : 'locked'
  return sendCached(req, res, body, revision, open ? 'open' : 'locked')
}

async function routeSession(req, res, ctx) {
  let body = {}
  try { body = JSON.parse(await readBody(req) || '{}') ?? {} } catch { body = {} }
  const result = checkPassword(req, ctx.catalogSlug, ctx.slug, ctx.dir, body.password)
  if (result.status === 'throttled') {
    return apiError(res, 429, 'too_many_attempts', 'Too many attempts. Try again shortly.',
                    { 'Retry-After': String(result.wait) })
  }
  if (result.status === 'wrong') {
    return apiError(res, 401, 'wrong_password', 'That password is not right.')
  }
  // A public deployment gets a token too, so an app has one code path.
  const session = makeSession(ctx.catalogSlug, ctx.slug, result.epoch ?? 0)
  // The device name is for the log only, and the token never is.
  const device = typeof body.device_name === 'string'
    ? body.device_name.replace(/[^\p{L}\p{N} ._'-]/gu, '').slice(0, 64) : ''
  console.log(`player-api: session for ${ctx.catalogSlug}/${ctx.slug}`
    + (device ? ` (${device})` : ''))
  return sendJson(res, 200, {
    token: session.value,
    expires_at: new Date(session.expiresAt).toISOString(),
    cookie_name: cookieName(ctx.catalogSlug, ctx.slug),
    ttl_seconds: SESSION_TTL_MS / 1000,
  }, {
    'Cache-Control': 'no-store',
    'Set-Cookie': sessionCookie(req, ctx.catalogSlug, ctx.slug, session.value),
  })
}

function routeSignOut(req, res, ctx) {
  // Sessions are stateless (spec 5.3): this clears the cookie, and the app
  // forgets its token. Changing the password is what ends every session.
  return sendJson(res, 200, { ok: true }, {
    'Cache-Control': 'no-store',
    'Set-Cookie': sessionCookie(req, ctx.catalogSlug, ctx.slug, null),
  })
}

function sectionSummary(ctx, folder, section, up) {
  const photos = sectionPhotos(ctx, folder, section)
  const videos = photos.filter((p) => p && p.media_type === 'video').length
  return {
    id: section.id,
    name: section.name ?? null,
    description: section.description ?? null,
    cover: coverOf(up, folder, section.cover),
    photo_count: section.photo_count ?? photos.length,
    video_count: videos,
    renderable_count: section.renderable_count
      ?? photos.filter((p) => p && (p.alt_path || p.video_path)).length,
  }
}

function routeAlbums(req, res, ctx) {
  if (!requireAccess(ctx, res)) return
  const folders = deploymentFolders(ctx.dir)
  const revision = revisionOf(ctx, folders)
  const albums = []
  for (const folder of folders) {
    const album = loadAlbum(ctx, folder)
    if (!album) continue
    const sections = sectionsInOrder(album)
    let photoCount = 0
    let videoCount = 0
    for (const section of sections) {
      const photos = sectionPhotos(ctx, folder, section)
      photoCount += section.photo_count ?? photos.length
      videoCount += photos.filter((p) => p && p.media_type === 'video').length
    }
    const first = sections.find((s) => s.cover && s.cover.alt_path)
    albums.push({
      folder,
      title: albumTitle(ctx, folder, album),
      description: album.description ?? null,
      photo_count: photoCount,
      video_count: videoCount,
      section_count: sections.length,
      cover: first ? coverOf(2, folder, first.cover) : null,
    })
  }
  return sendCached(req, res, { revision, albums }, revision)
}

function routeAlbum(req, res, ctx, folder) {
  if (!requireAccess(ctx, res)) return
  const folders = deploymentFolders(ctx.dir)
  if (!folders.includes(folder)) return apiError(res, 404, 'not_found', 'No such album.')
  const album = loadAlbum(ctx, folder)
  if (!album) return apiError(res, 404, 'not_found', 'No such album.')
  const up = 3
  const nodeOut = (node) => ({
    ...(node.category ? {
      id: node.category.id,
      name: node.category.name ?? null,
      position: node.category.position ?? 0,
    } : {}),
    sections: node.sections.map((s) => sectionSummary(ctx, folder, s, up)),
    categories: node.children.map(nodeOut),
  })
  const root = nodeOut(categoryTree(album))
  const revision = revisionOf(ctx, folders)
  return sendCached(req, res, {
    revision,
    folder,
    title: albumTitle(ctx, folder, album),
    description: album.description ?? null,
    // The root is the album itself: its own sections, then its categories,
    // each nested the same way.
    sections: root.sections,
    categories: root.categories,
  }, revision)
}

function routePlaylist(req, res, ctx, query) {
  if (!requireAccess(ctx, res)) return
  const folders = deploymentFolders(ctx.dir)

  const albumsParam = query.get('albums')
  let selectedFolders = folders
  if (albumsParam && albumsParam !== 'all') {
    const wanted = albumsParam.split(',').map((s) => s.trim()).filter(Boolean)
    const unknown = wanted.filter((f) => !folders.includes(f))
    if (unknown.length) {
      return apiError(res, 400, 'bad_request', `Not an album of this deployment: ${unknown.join(', ')}`)
    }
    selectedFolders = folders.filter((f) => wanted.includes(f))
  }
  let sections = null
  const sectionsParam = query.get('sections')
  if (sectionsParam) {
    const ids = sectionsParam.split(',').map((s) => s.trim()).filter(Boolean)
    if (!ids.every((s) => /^\d+$/.test(s))) {
      return apiError(res, 400, 'bad_request', 'sections must be a comma list of section ids.')
    }
    sections = new Set(ids.map(Number))
    selectedFolders = folders     // section ids decide, across every album
  }
  const media = query.get('media') || 'all'
  if (!['all', 'images', 'videos'].includes(media)) {
    return apiError(res, 400, 'bad_request', 'media must be all, images or videos.')
  }
  const order = query.get('order') || 'album'
  if (!['album', 'date', 'shuffle'].includes(order)) {
    return apiError(res, 400, 'bad_request', 'order must be album, date or shuffle.')
  }
  const screen = intParam(query.get('screen'), SCREEN_DEFAULT)
  if (!(screen >= SCREEN_MIN && screen <= SCREEN_MAX)) {
    return apiError(res, 400, 'bad_request', `screen must be ${SCREEN_MIN} to ${SCREEN_MAX}.`)
  }
  const cursor = intParam(query.get('cursor'), 0)
  const limit = intParam(query.get('limit'), PAGE_DEFAULT)
  if (!(cursor >= 0) || !(limit >= 1 && limit <= PAGE_MAX)) {
    return apiError(res, 400, 'bad_request', `cursor must be 0 or more; limit 1 to ${PAGE_MAX}.`)
  }
  let seed = intParam(query.get('seed'), null)
  if (Number.isNaN(seed) || (seed !== null && seed > 0xFFFFFFFF)) {
    return apiError(res, 400, 'bad_request', 'seed must be a whole number.')
  }
  if (seed === null) seed = order === 'shuffle' ? crypto.randomInt(1, 0x7FFFFFFF) : 0

  const revision = revisionOf(ctx, folders)
  const asked = query.get('revision')
  if (asked && asked !== revision) {
    return sendJson(res, 409, {
      error: 'playlist_changed',
      message: 'The deployment was republished. Start again from the current item.',
      revision,
    }, { 'Cache-Control': 'no-store' })
  }

  const key = [ctx.catalogSlug, ctx.slug, revision, selectedFolders.join(','),
               sections ? [...sections].sort((a, b) => a - b).join(',') : '*',
               media, order, seed, screen].join('|')
  const built = cachedPlaylist(key, () => buildPlaylist(
    ctx, { folders: selectedFolders, sections }, { media, order, seed, screen }))
  const page = built.items.slice(cursor, cursor + limit)
  const next = cursor + limit < built.items.length ? String(cursor + limit) : null
  return sendCached(req, res, {
    revision,
    total: built.items.length,
    skipped: built.skipped,
    seed,
    order,
    cursor: String(cursor),
    next_cursor: next,
    items: page,
  }, revision)
}

/**
 * Entry point from server.mjs. `ctx.tail` is the path after /api, e.g.
 * '/v1/playlist'. The dot-segment check, the deployment lookup and the
 * `enabled` check have already run.
 */
export async function handlePlayerApi(req, res, ctx) {
  const method = req.method ?? 'GET'
  const match = /^\/v1(\/.*)?$/.exec(ctx.tail)
  if (!match || !match[1] || match[1] === '/') {
    return apiError(res, 404, 'not_found', 'No such API route.')
  }
  // Exact paths only. A trailing slash is NOT tolerated: every URL this API
  // returns is relative to the route's own directory, so '/playlist/' would
  // resolve them all one level too deep.
  const route = match[1]
  const query = new URL(req.url ?? '/', 'http://local').searchParams

  if (route === '/session') {
    if (method === 'POST') return routeSession(req, res, ctx)
    if (method === 'DELETE') return routeSignOut(req, res, ctx)
    return apiError(res, 405, 'method_not_allowed', 'Use POST or DELETE.', { Allow: 'POST, DELETE' })
  }
  if (method !== 'GET' && method !== 'HEAD') {
    return apiError(res, 405, 'method_not_allowed', 'Use GET.', { Allow: 'GET' })
  }
  if (route === '/info') return routeInfo(req, res, ctx)
  if (route === '/albums') return routeAlbums(req, res, ctx)
  const album = /^\/albums\/(\d+)$/.exec(route)
  if (album) return routeAlbum(req, res, ctx, album[1])
  if (route === '/playlist') return routePlaylist(req, res, ctx, query)
  return apiError(res, 404, 'not_found', 'No such API route.')
}

// ── The server's galleries (section 17) ───────────────────────────────────────

const SERVER = loadServerIdentity()

/**
 * Every enabled deployment on this server, for Airlock TV: given only the
 * machine's IP, this is how it finds the galleries there.
 *
 * Section 5.3 withholds "which galleries exist here" from an unauthenticated
 * caller, and this route keeps that rule everywhere except the local network:
 * a request that came through the gateway or from a public address gets the
 * same flat 404 as any path that does not exist. On the LAN it says nothing
 * Bonjour does not already announce (tools/advertise_galleries.py): names,
 * paths and lock state. No album, cover or count - those stay behind each
 * deployment's password.
 */
export function handleServerGalleries(req, res) {
  if (!fromLocalNetwork(req)) return apiError(res, 404, 'not_found', 'No such API route.')
  const method = req.method ?? 'GET'
  if (method !== 'GET' && method !== 'HEAD') {
    return apiError(res, 405, 'method_not_allowed', 'Use GET.', { Allow: 'GET' })
  }
  return sendJson(res, 200, {
    api: 'airlock-player',
    version: PLAYER_API_VERSION,
    server: SERVER,
    galleries: serverGalleries(),
  }, { 'Cache-Control': 'no-store' })
}

export function serverGalleries() {
  const found = []
  for (const catalog of knownCatalogs()) {
    const catalogDir = catalogDirFor(catalog)
    if (!catalogDir) continue
    const root = path.join(catalogDir, 'cache', 'Deployments')
    let slugs
    try {
      slugs = fs.readdirSync(root)
    } catch {
      continue
    }
    for (const slug of slugs) {
      if (!SLUG.test(slug)) continue
      const dir = path.join(root, slug)
      const meta = readJson(path.join(dir, 'deployment.json'))
      if (!meta || typeof meta !== 'object' || meta.enabled === false) continue
      found.push({
        name: typeof meta.name === 'string' && meta.name.trim() ? meta.name.trim() : slug,
        catalog,
        slug,
        path: `/d/${catalog}/${slug}/`,
        locked: fs.existsSync(path.join(dir, '.auth.json')),
      })
    }
  }
  return found.sort((a, b) => a.name.localeCompare(b.name) || a.path.localeCompare(b.path))
}
