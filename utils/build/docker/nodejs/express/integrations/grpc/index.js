'use strict'

const path = require('path')
const http = require('http')
const grpc = require('@grpc/grpc-js')
const protoLoader = require('@grpc/proto-loader')

const PROTO_PATH = path.join(__dirname, 'weblog.proto')
const GRPC_PORT = 7778

let WeblogService

function loadService () {
  if (!WeblogService) {
    const packageDefinition = protoLoader.loadSync(PROTO_PATH)
    WeblogService = grpc.loadPackageDefinition(packageDefinition).weblog.Weblog
  }
  return WeblogService
}

function metadataToHeaders (metadata) {
  const headers = {}
  for (const [key, values] of Object.entries(metadata.toJSON())) {
    if (key.endsWith('-bin')) continue
    headers[key.toLowerCase()] = values.map(String)
  }
  return headers
}

function parsePropagationRequest (raw) {
  if (!raw || !raw.startsWith('{')) return null
  try {
    const payload = JSON.parse(raw)
    return payload && payload.action === 'context_propagation' ? payload : null
  } catch {
    return null
  }
}

function getJsonOverIpv4 (url) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, { family: 4, timeout: 10000 }, (res) => {
      let body = ''
      res.setEncoding('utf8')
      res.on('data', (chunk) => { body += chunk })
      res.on('end', () => {
        try {
          resolve(JSON.parse(body))
        } catch (err) {
          reject(err)
        }
      })
    })
    req.on('timeout', () => req.destroy(new Error(`GET ${url} timed out`)))
    req.on('error', reject)
  })
}

async function unary (call, callback) {
  const raw = call.request.stringValue
  const payload = parsePropagationRequest(raw)
  if (!payload) {
    callback(null, { stringValue: 'hello from Node.js' })
    return
  }

  try {
    const result = { headers: metadataToHeaders(call.metadata) }
    if (payload.downstream_url) {
      result.downstream_headers = await getJsonOverIpv4(payload.downstream_url)
    }
    callback(null, { stringValue: JSON.stringify(result) })
  } catch (err) {
    callback({ code: grpc.status.INTERNAL, details: String(err) })
  }
}

function startGrpcServer () {
  return new Promise((resolve, reject) => {
    const server = new grpc.Server()
    server.addService(loadService().service, { Unary: unary })
    server.bindAsync(`0.0.0.0:${GRPC_PORT}`, grpc.ServerCredentials.createInsecure(), (err, port) => {
      if (err) {
        reject(err)
        return
      }
      console.log(`gRPC server listening on port ${port}`)
      resolve(server)
    })
  })
}

function callGrpc (target, downstreamUrl) {
  const Weblog = loadService()
  const client = new Weblog(target, grpc.credentials.createInsecure())
  const payload = { action: 'context_propagation' }
  if (downstreamUrl) {
    payload.downstream_url = downstreamUrl
  }

  return new Promise((resolve, reject) => {
    const deadline = new Date(Date.now() + 10000)
    client.Unary({ stringValue: JSON.stringify(payload) }, { deadline }, (err, response) => {
      client.close()
      if (err) {
        reject(err)
      } else {
        resolve(response.stringValue)
      }
    })
  })
}

module.exports = { startGrpcServer, callGrpc }
