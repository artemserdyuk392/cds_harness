// Серверная часть: маршрут /api/lbz/sources на webServer dsh. Без сборки, без Typert.
// GET – текущий выбор, POST {"sources": ["iad", "lbz"]} – записать. Оба вызывают lbz.py scope (единственный писатель файла выбора).
// Доступ – как у встроенных маршрутов: connection.requestRejection (проверка Host/Origin и cookie входа).
import { execFile } from 'node:child_process'

export const name = 'lbz-sources'
export const inject = ['webServer', 'connection']

const PATH = '/api/lbz/sources'
const KNOWN = ['lbz', 'iad', 'domains']
const MAX_BODY = 4096

function send(res, status, payload) {
  res.statusCode = status
  res.setHeader('content-type', 'application/json; charset=utf-8')
  res.setHeader('cache-control', 'no-store')
  res.end(JSON.stringify(payload))
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let size = 0
    const chunks = []
    req.on('data', (c) => {
      size += c.length
      if (size > MAX_BODY) { reject(new Error('too large')); req.destroy(); return }
      chunks.push(c)
    })
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')))
    req.on('error', reject)
  })
}

export function apply(ctx, config) {
  const cfg = { python: 'python3', lbz: '', scopeFile: '', ...(config || {}) }
  if (!cfg.lbz || !cfg.scopeFile) throw new Error('lbz-sources: нужны config.lbz (путь к lbz.py) и config.scopeFile')
  const run = (args) => new Promise((resolve, reject) => {
    execFile(cfg.python, [cfg.lbz, '--scope-file', cfg.scopeFile, 'scope', ...args], { timeout: 10000, env: { PATH: process.env.PATH, LANG: 'C.UTF-8' } },
      (error, stdout, stderr) => (error ? reject(new Error((stderr || error.message).trim())) : resolve(stdout)))
  })
  const current = async () => JSON.parse(await run(['--json']))
  ctx.effect(() => ctx.webServer.register({
    kind: 'exact',
    path: PATH,
    handler: async (req, res) => {
      const rejection = ctx.get('connection').requestRejection(req)
      if (rejection !== undefined) { res.statusCode = rejection; res.end(); return }
      try {
        if (req.method === 'GET') return send(res, 200, await current())
        if (req.method !== 'POST') { res.setHeader('allow', 'GET, POST'); return send(res, 405, { code: 'method-not-allowed' }) }
        const essence = String(req.headers['content-type']).split(';', 1)[0].trim().toLowerCase()
        if (essence !== 'application/json') return send(res, 415, { code: 'unsupported-media-type' })
        const body = JSON.parse(await readBody(req))
        const list = Array.isArray(body && body.sources) ? body.sources : null
        if (!list || !list.every((s) => KNOWN.includes(s))) return send(res, 400, { code: 'bad-request', message: 'sources: ' + KNOWN.join(', ') })
        await run([list.length ? [...new Set(list)].join(',') : 'none'])
        return send(res, 200, await current())
      } catch (error) {
        return send(res, 500, { code: 'internal', message: String(error && error.message || error).slice(0, 300) })
      }
    },
  }), 'lbz-sources: ' + PATH)
}
