'use strict'
/* eslint-disable camelcase */

const opts = {}

// This mimics a scenario where a user has one config setting set in multiple sources
// so that config chaining data is sent
if (process.env.CONFIG_CHAINING_TEST) {
  opts.logInjection = true
}

const tracer = require('dd-trace').init(opts)
const { tags: { MANUAL_KEEP, MANUAL_DROP } } = require('dd-trace/ext')

const { promisify } = require('util')
const app = require('express')()
const axios = require('axios')
const http = require('http')
const fs = require('fs')
const crypto = require('crypto')
const winston = require('winston')
const api = require('@opentelemetry/api')

const iast = require('./iast')
const dsm = require('./dsm')
const di = require('./debugger')
const { OpenFeature } = require('@openfeature/server-sdk')

const { spawnSync } = require('child_process')

const pgsql = require('./integrations/db/postgres')
const mysql = require('./integrations/db/mysql')
const mssql = require('./integrations/db/mssql')
const apiGateway = require('./integrations/api_gateway')
const { graphQLEnabled, unnamedWildcard } = require('./config')

const multer = require('multer')
const uploadToMemory = multer({ storage: multer.memoryStorage(), limits: { fileSize: 200000 } })

const { kinesisProduce, kinesisConsume } = require('./integrations/messaging/aws/kinesis')
const { snsPublish, snsConsume } = require('./integrations/messaging/aws/sns')
const { sqsProduce, sqsConsume } = require('./integrations/messaging/aws/sqs')
const { kafkaProduce, kafkaConsume } = require('./integrations/messaging/kafka/kafka')
const { rabbitmqProduce, rabbitmqConsume } = require('./integrations/messaging/rabbitmq/rabbitmq')
const { startGrpcServer, callGrpc } = require('./integrations/grpc')

// Unstructured logging (plain text)
const plainLogger = console

// Structured logging (JSON)
const jsonLogger = winston.createLogger({
  level: 'info',
  format: winston.format.json(), // structured
  transports: [new winston.transports.Console()]
})

iast.initData().catch(() => {})

const jsonBodyOptions = {
  verify: (req, res, buf) => {
    req.rawBody = buf
  }
}
// The shared degradation contract sends 12,000 targeting keys in one /ffe request.
app.use('/ffe', require('body-parser').json({ ...jsonBodyOptions, limit: '1mb' }))
app.use(require('body-parser').json(jsonBodyOptions))
app.use(require('body-parser').urlencoded({ extended: true }))
app.use(require('express-xml-bodyparser')())
app.use(require('cookie-parser')())
iast.initMiddlewares(app)

require('./auth')(app, tracer)

require('./stripe')(app)

app.get('/', (req, res) => {
  res.set('Content-Type', 'text/plain')
  res.send('Hello world!\n')
})

function subprocessAndExitHandler (req, res) {
  const path = require('path')
  const { spawn } = require('child_process')
  const sleep = req.query.sleep != null ? String(req.query.sleep) : null
  const crash = req.query.crash
  if (sleep == null || sleep === '') {
    res.status(400).send('sleep required')
    return
  }
  const crashStr = String(crash || '').toLowerCase()
  const forkStr = String(req.query.fork || '').toLowerCase()
  if (crashStr !== 'true' && crashStr !== 'false') {
    res.status(400).send('crash required (boolean)')
    return
  }
  if (forkStr !== 'true' && forkStr !== 'false') {
    res.status(400).send('fork required (boolean)')
    return
  }
  const useFork = forkStr === 'true'

  if (useFork) {
    const child = require('child_process').fork(path.join(__dirname, 'fork_child.js'), [sleep, crashStr])
    child.on('close', (code, signal) => {
      res.send(`Child process ${child.pid} exited with code ${code}, signal ${signal}`)
    })
  } else {
    const child = spawn(process.execPath, [path.join(__dirname, 'fork_child.js'), sleep, crashStr], {
      stdio: 'inherit'
    })
    child.on('close', (code, signal) => {
      res.send(`Child process ${child.pid} exited with code ${code}, signal ${signal}`)
    })
  }
}
app.get('/spawn_child', subprocessAndExitHandler)

app.get('/healthcheck', (req, res) => {
  res.json({
    status: 'ok',
    library: {
      name: 'nodejs',
      version: require('dd-trace/package.json').version
    }
  })
})

app.post('/waf', uploadToMemory.single('foo'), (req, res) => {
  res.send('Hello\n')
})

const wafWildcardPath = unnamedWildcard ? '/waf/*' : '/waf/*name'
app.all(['/waf', wafWildcardPath], (req, res) => {
  res.send('Hello\n')
})

app.get('/sample_rate_route/:i', (req, res) => {
  res.send('OK')
})

app.get('/api_security/sampling/:status', (req, res) => {
  res.status(parseInt(req.params.status) || 200)
  res.send('Hello!')
})

app.get('/api_security_sampling/:i', (req, res) => {
  res.send('OK')
})

// RFC-1103: two mandatory params in the same segment (rule 5 intra-segment combining)
app.get('/api_security/multi-params-in-segment/:id.:format', (req, res) => {
  res.send('ok')
})

// RFC-1103: optional intra-segment param (rules 5 + 6); more-specific route first
app.get('/api_security/optional-params/:id.:format', (req, res) => {
  res.send('ok')
})

app.get('/api_security/optional-params/:id', (req, res) => {
  res.send('ok')
})

// RFC-1125 routes, using path-to-regexp v8 syntax (Express 5)
if (!unnamedWildcard) {
  const rfc1125Routes = [
    '/api_security/three-params/:a-:b-:c',
    '/api_security/static-text/user-:id',
    '/api_security/version/v:version/items',
    '/api_security/files/:name.json',
    '/api_security/optional-segment/:id{/:tab}',
    '/api_security/search{.:format}',
    '/api_security/optional-chain{/:x}{/:y}',
    '/api_security/catch-all/*path',
    // Express matches the raw request path, so the non-ASCII literal is declared percent-encoded
    '/api_security/encoded/caf%C3%A9',
    '/api_security/param-names/:"user-id"/:user_id',
    '/api_security/drafts{/preview}'
  ]
  for (const route of rfc1125Routes) {
    app.get(route, (req, res) => {
      res.send('ok')
    })
  }
}

app.get('/params/:value', (req, res) => {
  res.send('OK')
})

app.get('/headers', (req, res) => {
  res.set({
    'content-type': 'text/plain',
    'content-length': '42',
    'content-language': 'en-US'
  })

  res.send('Hello, headers!')
})

app.get('/customResponseHeaders', (req, res) => {
  res.set({
    'content-type': 'text/plain',
    'content-language': 'en-US',
    'x-test-header-1': 'value1',
    'x-test-header-2': 'value2',
    'x-test-header-3': 'value3',
    'x-test-header-4': 'value4',
    'x-test-header-5': 'value5'
  })
  res.send('OK')
})

app.get('/authorization_related_headers', (req, res) => {
  res.set({
    Authorization: 'value1',
    'Proxy-Authorization': 'value2',
    'WWW-Authenticate': 'value3',
    'Proxy-Authenticate': 'value4',
    'Authentication-Info': 'value5',
    'Proxy-Authentication-Info': 'value6',
    Cookie: 'value7',
    'Set-Cookie': 'value8',
    'content-type': 'text/plain'
  })
  res.send('OK')
})

app.get('/exceedResponseHeaders', (req, res) => {
  res.set('content-language', 'text/plain')
  for (let i = 0; i < 50; i++) {
    res.set(`x-test-header-${i}`, `value${i}`)
  }
  res.set('content-language', 'en-US')
  res.send('OK')
})

app.get('/identify', (req, res) => {
  tracer.setUser({
    id: 'usr.id',
    email: 'usr.email',
    name: 'usr.name',
    session_id: 'usr.session_id',
    role: 'usr.role',
    scope: 'usr.scope'
  })

  res.send('OK')
})

app.get('/session/new', (req, res) => {
  req.session.someData = 'blabla' // needed for the session to be saved
  res.send(req.sessionID)
})

app.get('/status', (req, res) => {
  res.status(parseInt(req.query.code) || 400).send('OK')
})

app.get('/trace/manual_keep_drop', (req, res) => {
  const decision = req.query.decision

  if (decision !== 'keep' && decision !== 'drop') {
    return res.status(400).send('decision must be keep or drop')
  }

  tracer.scope().active().setTag(decision === 'keep' ? MANUAL_KEEP : MANUAL_DROP, true)

  // Call downstream so that tests can assert on the sampling decision that gets propagated
  // The weblog listens on IPv4; localhost may resolve to IPv6 instead.
  const url = 'http://127.0.0.1:7777/'
  const request = http.request({ hostname: '127.0.0.1', port: 7777, path: '/', method: 'GET' }, (response) => {
    response.on('data', () => {})

    response.on('end', () => {
      res.json({
        url,
        status_code: response.statusCode,
        request_headers: response.req.getHeaders(),
        response_headers: response.headers
      })
    })
  })

  request.on('error', (error) => {
    console.log(error)
    res.status(500).send(error.message)
  })

  request.end()
})

app.get('/make_distant_call', (req, res) => {
  const url = req.query.url
  const parsedUrl = new URL(url)
  const method = req.query.method || 'GET'

  // Passing the URL object preserves query strings and credentials. This endpoint is used by
  // semantic-convention tests that need the tracer to observe the complete outbound request.
  const request = http.request(parsedUrl, { method }, (response) => {
    let responseBody = ''
    response.on('data', (chunk) => {
      responseBody += chunk
    })

    response.on('end', () => {
      res.json({
        url,
        status_code: response.statusCode,
        request_headers: response.req.getHeaders(),
        response_headers: response.headers,
        response_body: responseBody
      })
    })
  })

  // Handle errors
  request.on('error', (error) => {
    console.log(error)
    res.json({
      url,
      status_code: 500,
      request_headers: null,
      response_headers: null
    })
  })

  request.end()
})

app.get('/security/thread_context_sharing', (req, res) => {
  const path = req.query.path
  if (typeof path !== 'string' || path === '') {
    return res.status(400).send('missing path query parameter')
  }

  // Synchronous on purpose: async fs opens the file on a libuv worker thread, which does not carry
  // the request's thread context that the security agent reads.
  fs.writeFileSync(path, 'thread context sharing')

  const context = tracer.scope().active().context()
  res.json({
    trace_id: BigInt(`0x${context.toTraceId(true)}`).toString(),
    span_id: context.toSpanId()
  })
})

app.get('/user_login_success_event', (req, res) => {
  const userId = req.query.event_user_id || 'system_tests_user'

  tracer.appsec.trackUserLoginSuccessEvent({
    id: userId,
    email: 'system_tests_user@system_tests_user.com',
    name: 'system_tests_user'
  }, { metadata0: 'value0', metadata1: 'value1' })

  res.send('OK')
})

app.get('/user_login_failure_event', (req, res) => {
  const userId = req.query.event_user_id || 'system_tests_user'
  let exists = true
  const query = req.query
  if (query && 'event_user_exists' in query) {
    exists = req.query.event_user_exists.toLowerCase() === 'true'
  }

  tracer.appsec.trackUserLoginFailureEvent(userId, exists, { metadata0: 'value0', metadata1: 'value1' })

  res.send('OK')
})

app.get('/custom_event', (req, res) => {
  const eventName = req.query.event_name || 'system_tests_event'

  tracer.appsec.trackCustomEvent(eventName, { metadata0: 'value0', metadata1: 'value1' })

  res.send('OK')
})

app.post('/user_login_success_event_v2', (req, res) => {
  const login = req.body.login
  const userId = req.body.user_id
  const metadata = req.body.metadata

  tracer.appsec.eventTrackingV2?.trackUserLoginSuccess(login, userId, metadata)

  res.send('OK')
})

app.post('/user_login_failure_event_v2', (req, res) => {
  const login = req.body.login
  const exists = req.body.exists?.trim() === 'true'
  const metadata = req.body.metadata

  tracer.appsec.eventTrackingV2?.trackUserLoginFailure(login, exists, metadata)

  res.send('OK')
})

app.get('/users', (req, res) => {
  const user = {}
  if (req.query.user) {
    user.id = req.query.user
  } else {
    user.id = 'anonymous'
  }

  tracer.setUser(user)

  const shouldBlock = tracer.appsec.isUserBlocked(user)
  if (shouldBlock) {
    tracer.appsec.blockRequest(req, res)
  } else {
    res.send(`Hello ${user.id}`)
  }
})

app.get('/stub_dbm', async (req, res) => {
  const integration = req.query.integration
  const operation = req.query.operation

  if (integration === 'pg') {
    const dbmComment = await pgsql.doOperation(operation)
    res.send({ status: 'ok', dbm_comment: dbmComment })
  } else if (integration === 'mysql2') {
    const result = await mysql.doOperation(operation)
    res.send({ status: 'ok', dbm_comment: result })
  } else if (integration === 'mssql') {
    res.send(await mssql.doOperation(operation))
  }
})

try {
  dsm.initRoutes(app, tracer)
} catch (e) {
  console.error('DSM routes initialization has failed', e)
}

try {
  apiGateway.initRoutes(app, tracer)
} catch (e) {
  console.error('Api Gateway routes initialization has failed', e)
}

app.get('/kafka/produce', (req, res) => {
  const topic = req.query.topic
  const headers = req.query.headers ? JSON.parse(req.query.headers) : undefined

  kafkaProduce(topic, 'Hello from Kafka JS', headers)
    .then(() => {
      res.status(200).send('[Kafka] produce ok')
    })
    .catch((error) => {
      console.error(error)
      res.status(500).send('Internal Server Error during Kafka produce')
    })
})

app.get('/kafka/consume', (req, res) => {
  const topic = req.query.topic
  const timeout = req.query.timeout ? req.query.timeout * 1000 : 60000
  const downstreamUrl = req.query.downstream_url

  kafkaConsume(topic, timeout, downstreamUrl)
    .then((result) => {
      res.status(200).json(result)
    })
    .catch((error) => {
      console.error(error)
      res.status(500).send('Internal Server Error during Kafka consume')
    })
})

app.get('/log/library', (req, res) => {
  const msg = req.query.msg || 'msg'
  const logger = (
    req.query.structured === true ||
    req.query.structured?.toString().toLowerCase() === 'true' ||
    req.query.structured === undefined
  )
    ? jsonLogger
    : plainLogger
  switch (req.query.level) {
    case 'warn':
      logger.warn(msg)
      break
    case 'error':
      logger.error(msg)
      break
    default:
      logger.info(msg)
  }
  res.send('OK')
})

app.get('/sqs/produce', (req, res) => {
  const queue = req.query.queue
  const message = req.query.message
  console.log(`[SQS] Produce: ${message}`)

  sqsProduce(queue, message)
    .then(() => {
      res.status(200).send('[SQS] produce ok')
    })
    .catch((error) => {
      console.error(error)
      res.status(500).send('[SQS] Internal Server Error during SQS produce')
    })
})

app.get('/sqs/consume', (req, res) => {
  const queue = req.query.queue
  const message = req.query.message
  const timeout = parseInt(req.query.timeout) ?? 5
  console.log(`[SQS] Consume, Expected: ${message}`)

  sqsConsume(queue, timeout * 1000, message)
    .then(() => {
      res.status(200).send('[SQS] consume ok')
    })
    .catch((error) => {
      console.error(error)
      res.status(500).send('[SQS] Internal Server Error during SQS consume')
    })
})

app.get('/sns/produce', (req, res) => {
  const queue = req.query.queue
  const topic = req.query.topic
  const message = req.query.message
  console.log(`[SNS->SQS] Produce: ${message}`)

  snsPublish(queue, topic, message)
    .then(() => {
      res.status(200).send('[SNS] publish ok')
    })
    .catch((error) => {
      console.error(error)
      res.status(500).send('[SNS] Internal Server Error during SNS publish')
    })
})

app.get('/sns/consume', (req, res) => {
  const queue = req.query.queue
  const timeout = parseInt(req.query.timeout) ?? 5
  const message = req.query.message
  console.log(`[SNS->SQS] Consume, Expected: ${message}`)

  snsConsume(queue, timeout * 1000, message)
    .then(() => {
      res.status(200).send('[SNS->SQS] consume ok')
    })
    .catch((error) => {
      console.error(error)
      res.status(500).send('[SNS->SQS] Internal Server Error during SQS consume from SNS')
    })
})

app.get('/kinesis/produce', (req, res) => {
  const stream = req.query.stream
  const message = req.query.message
  console.log(`[Kinesis] Produce: ${message}`)

  kinesisProduce(stream, message, '1', null)
    .then(() => {
      res.status(200).send('[Kinesis] publish ok')
    })
    .catch((error) => {
      console.error(error)
      res.status(500).send('[Kinesis] Internal Server Error during Kinesis publish')
    })
})

app.get('/kinesis/consume', (req, res) => {
  const stream = req.query.stream
  const timeout = parseInt(req.query.timeout) ?? 5
  const message = req.query.message
  console.log(`[Kinesis] Consume, Expected: ${message}`)

  kinesisConsume(stream, timeout * 1000, message)
    .then(() => {
      res.status(200).send('[Kinesis] consume ok')
    })
    .catch((error) => {
      console.error(error)
      res.status(500).send('[Kinesis] Internal Server Error during Kinesis consume')
    })
})

app.get('/rabbitmq/produce', (req, res) => {
  const queue = req.query.queue
  const exchange = req.query.exchange
  const routingKey = 'systemTestDirectRoutingKeyContextPropagation'
  const headers = req.query.headers ? JSON.parse(req.query.headers) : undefined
  console.log('[RabbitMQ] produce')

  rabbitmqProduce(queue, exchange, routingKey, 'Node.js Produce Context Propagation Test RabbitMQ', headers)
    .then(() => {
      res.status(200).send('[RabbitMQ] produce ok')
    })
    .catch((error) => {
      console.error(error)
      res.status(500).send('[RabbitMQ] Internal Server Error during RabbitMQ produce')
    })
})

app.get('/rabbitmq/consume', (req, res) => {
  const queue = req.query.queue
  const timeout = parseInt(req.query.timeout) || 5
  const downstreamUrl = req.query.downstream_url
  console.log('[RabbitMQ] consume')

  rabbitmqConsume(queue, timeout * 1000, downstreamUrl)
    .then((result) => {
      res.status(200).json(result)
    })
    .catch((error) => {
      console.error(error)
      res.status(500).send('[RabbitMQ] Internal Server Error during RabbitMQ consume')
    })
})

app.get('/load_dependency', (req, res) => {
  require('glob')
  res.send('Loaded a dependency')
})

app.all('/tag_value/:tag_value/:status_code', (req, res) => {
  require('dd-trace/packages/dd-trace/src/plugins/util/web')
    .root(req).setTag('appsec.events.system_tests_appsec_event.value', req.params.tag_value)

  for (const [k, v] of Object.entries(req.query)) {
    res.set(k, v)
  }

  res.status(parseInt(req.params.status_code) || 200)

  if (req.params.tag_value.startsWith?.('payload_in_response_body') && req.method === 'POST') {
    res.send({ payload: req.body })
  } else {
    res.send('Value tagged')
  }
})

app.get('/read_file', (req, res) => {
  const path = req.query.file
  fs.readFile(path, (err, data) => {
    if (err) {
      console.error(err)
      res.status(500).send('ko')
    }
    res.send(data)
  })
})

app.get('/db', async (req, res) => {
  console.log('Service: ' + req.query.service)
  console.log('Operation: ' + req.query.operation)

  if (req.query.service === 'postgresql') {
    res.send(await pgsql.doOperation(req.query.operation))
  } else if (req.query.service === 'mysql') {
    res.send(await mysql.doOperation(req.query.operation))
  } else if (req.query.service === 'mssql') {
    res.send(await mssql.doOperation(req.query.operation))
  }
})

app.get('/otel_drop_in_default_propagator_extract', (req, res) => {
  const ctx = api.propagation.extract(api.context.active(), req.headers)
  const spanContext = api.trace.getSpan(ctx).spanContext()

  const result = {}
  result.trace_id = parseInt(spanContext.traceId.substring(16), 16)
  result.span_id = parseInt(spanContext.spanId, 16)
  result.tracestate = spanContext.traceState.serialize()
  // result.baggage = api.propagation.getBaggage(spanContext).toString()

  res.json(result)
})

app.get('/otel_drop_in_default_propagator_inject', (req, res) => {
  const tracer = api.trace.getTracer('my-application', '0.1.0')
  const span = tracer.startSpan('main')
  const result = {}

  api.propagation.inject(
    api.trace.setSpanContext(api.ROOT_CONTEXT, span.spanContext()), result, api.defaultTextMapSetter)
  res.json(result)
})

app.post('/shell_execution', (req, res) => {
  const options = { shell: !!req?.body?.options?.shell }
  const reqArgs = req?.body?.args

  let args
  if (typeof reqArgs === 'string') {
    args = reqArgs.split(' ')
  } else {
    args = reqArgs
  }

  const response = spawnSync(req?.body?.command, args, options)

  res.send(response)
})

app.get('/createextraservice', (req, res) => {
  const serviceName = req.query.serviceName

  const span = tracer.scope().active()
  span.setTag('service.name', serviceName)

  res.send('OK')
})

iast.initRoutes(app, tracer)

di.initRoutes(app)

// try to flush as much stuff as possible from the library
app.get('/flush', (req, res) => {
  // doesn't have a callback :(
  // tracer._tracer?._dataStreamsProcessor?.writer?.flush?.()
  tracer.dogstatsd?.flush?.()
  tracer._pluginManager?._pluginsByName?.openai?.metrics?.flush?.()
  tracer._tracer?._processor?._stats?.onInterval()
  // force FFE exposure events out immediately instead of waiting for the writer's periodic flush
  require('node:diagnostics_channel').channel('ffe:writers:flush').publish()

  // does have a callback :)
  const promises = []

  try {
    const { profiler } = require('dd-trace/packages/dd-trace/src/profiling/')
    if (profiler?._collect) {
      promises.push(profiler._collect('on_shutdown'))
    }
  } catch (err) {
    console.error('Unable to flush profiler:', err)
  }

  if (tracer._tracer?._exporter?._writer?.flush) {
    promises.push(promisify((err) => tracer._tracer._exporter._writer.flush(err))())
  }

  if (tracer._pluginManager?._pluginsByName?.openai?.logger?.flush) {
    promises.push(promisify((err) => tracer._pluginManager._pluginsByName.openai.logger.flush(err))())
  }

  try {
    const { metrics } = require('@opentelemetry/api')
    const meterProvider = metrics.getMeterProvider()
    if (typeof meterProvider?.forceFlush === 'function') {
      promises.push(Promise.resolve(meterProvider.forceFlush()))
    } else if (typeof meterProvider?.reader?.forceFlush === 'function') {
      promises.push(Promise.resolve(meterProvider.reader.forceFlush()))
    }
  } catch (err) {
    console.error('Unable to flush OpenTelemetry meter provider:', err)
  }

  Promise.all(promises).then(() => {
    res.status(200).send('OK')
  }).catch((err) => {
    res.status(500).send(err)
  })
})

app.get('/requestdownstream', async (req, res) => {
  try {
    const resFetch = await axios.get('http://127.0.0.1:7777/returnheaders')
    return res.json(resFetch.data)
  } catch (e) {
    return res.status(500).send(e)
  }
})

app.get('/vulnerablerequestdownstream', async (req, res) => {
  try {
    crypto.createHash('md5').update('password').digest('hex')
    const resFetch = await axios.get('http://127.0.0.1:7777/returnheaders')
    return res.json(resFetch.data)
  } catch (e) {
    return res.status(500).send(e)
  }
})

app.get('/returnheaders', (req, res) => {
  res.json({ ...req.headers })
})

app.get('/grpc/call', async (req, res) => {
  try {
    const target = req.query.target || '127.0.0.1:7778'
    const result = await callGrpc(target, req.query.downstream_url)
    res.type('application/json').send(result)
  } catch (e) {
    res.status(500).json({ error: String(e) })
  }
})

app.get('/set_cookie', (req, res) => {
  const name = req.query.name
  const value = req.query.value

  res.header('Set-Cookie', `${name}=${value}`)
  res.send('OK')
})

app.get('/add_event', (req, res) => {
  const rootSpan = tracer.scope().active().context()._trace.started[0]

  rootSpan.addEvent('span.event', { string: 'value', int: 1 }, Date.now())

  res.status(200).json({ message: 'Event added' })
})

const DOWNSTREAM_RESPONSE_BODY_LIMIT_PROFILES = new Set([
  'invalid_content_type',
  'content_length_missing',
  'content_length_too_big'
])

function forwardExternalRequest (req, res, downstreamPath) {
  const status = req.query.status || '200'
  const urlExtra = req.query.url_extra || ''

  const headers = {}
  const queryParamsExcludedFromHeaders = new Set(['status', 'url_extra'])
  for (const [key, value] of Object.entries(req.query)) {
    if (queryParamsExcludedFromHeaders.has(key)) continue
    headers[key] = String(value)
  }

  let body = null
  if (req.body && Object.keys(req.body).length > 0) {
    body = JSON.stringify(req.body)
    headers['Content-Type'] = req.headers['content-type'] || 'application/json'
  }

  const path = downstreamPath || `/mirror/${status}${urlExtra}`

  const options = {
    hostname: 'internal_server',
    port: 8089,
    path,
    method: req.method,
    headers
  }

  const request = http.request(options, (response) => {
    let responseBody = ''
    response.on('data', (chunk) => {
      responseBody += chunk
    })

    response.on('end', () => {
      const payload = JSON.parse(responseBody)
      res.status(200).json({
        status: response.statusCode,
        payload,
        headers: response.headers
      })
    })
  })

  if (body) {
    request.write(body)
  }

  request.end()
}

app.all('/external_request', (req, res) => {
  forwardExternalRequest(req, res)
})

app.all('/external_request/body_limit/:failureReason', (req, res) => {
  const { failureReason } = req.params
  if (!DOWNSTREAM_RESPONSE_BODY_LIMIT_PROFILES.has(failureReason)) {
    res.status(404).json({ error: 'unknown failure reason' })
    return
  }

  forwardExternalRequest(req, res, `/downstream_response/${failureReason}`)
})

app.get('/external_request/redirect', (req, res) => {
  const headers = {}
  for (const [key, value] of Object.entries(req.query)) {
    headers[key] = String(value)
  }

  const totalRedirects = req.query.totalRedirects || '0'

  // Recursive function to follow redirects
  const followRedirect = (path) => {
    const options = {
      hostname: 'internal_server',
      port: 8089,
      path,
      method: 'GET',
      headers
    }

    const request = http.request(options, (response) => {
      if (response.statusCode === 302 && response.headers.location) {
        // Follow the redirect
        followRedirect(response.headers.location)
      } else {
        // Final response
        response.on('end', () => {
          res.status(200).send('OK')
        })
      }
      response.resume()
    })

    request.end()
  }

  // Start the redirect chain
  followRedirect(`/redirect?totalRedirects=${totalRedirects}`)
})

require('./rasp')(app)

app.post('/ai_guard/evaluate', async (req, res) => {
  const renameAttrs = ({
    tagProbabilities: tag_probs,
    redactionReplacements: redaction_replacements,
    ...rest
  }) => ({
    ...rest,
    tag_probs,
    redaction_replacements
  })
  const block = req.headers['x-ai-guard-block'] === 'true'
  // The body is a list of messages, or an object with the messages and the MCP servers they reference.
  const messages = Array.isArray(req.body) ? req.body : req.body.messages
  const mcpServers = Array.isArray(req.body) ? undefined : req.body.mcp_servers
  const userId = req.headers['x-user-id']
  const sessionId = req.headers['x-session-id']
  if (userId && sessionId) {
    tracer.setUser({ id: userId, session_id: sessionId })
  }
  try {
    const evaluation = await tracer.aiguard.evaluate(messages, mcpServers ? { block, mcpServers } : { block })
    res.status(200).json(renameAttrs(evaluation))
  } catch (e) {
    if (e.name === 'AIGuardAbortError') {
      res.status(403).json(renameAttrs(e))
    } else {
      res.status(500).json(e)
    }
  }
})

let openFeatureClient = null
let openFeatureClientPromise = null

async function getOpenFeatureClient () {
  if (openFeatureClient) {
    return openFeatureClient
  }

  if (process.env.DD_FEATURE_FLAGS_ENABLED === 'false') {
    return null
  }

  if (!openFeatureClientPromise) {
    const { openfeature } = tracer
    openFeatureClientPromise = OpenFeature.setProviderAndWait(openfeature)
      .then(() => {
        openFeatureClient = OpenFeature.getClient()
        return openFeatureClient
      })
      .catch(error => {
        openFeatureClientPromise = null
        throw error
      })
  }

  return openFeatureClientPromise
}

// Single FFE endpoint that evaluates feature flags
app.post('/ffe', async (req, res) => {
  try {
    const { flag, variationType, defaultValue, targetingKey, targetingKeys, attributes } = req.body
    const client = await getOpenFeatureClient()

    if (!client) {
      return res.status(500).json({ error: 'FFE provider not initialized' })
    }

    let value
    const keys = Array.isArray(targetingKeys) && targetingKeys.length > 0 ? targetingKeys : [targetingKey]

    for (const key of keys) {
      const context = { targetingKey: key, ...attributes }

      switch (variationType) {
        case 'BOOLEAN':
          value = await client.getBooleanValue(flag, defaultValue, context)
          break
        case 'STRING':
          value = await client.getStringValue(flag, defaultValue, context)
          break
        case 'INTEGER':
        case 'NUMERIC':
          value = await client.getNumberValue(flag, defaultValue, context)
          break
        case 'JSON':
          value = await client.getObjectValue(flag, defaultValue, context)
          break
        default:
          return res.status(400).json({ error: `Unknown variation type: ${variationType}` })
      }
    }

    res.status(200).json({ value, count: keys.length })
  } catch (error) {
    console.error('[FFE] Error:', error)
    res.status(500).json({ error: error.message })
  }
})

// apollo-server does not support Express 5 yet https://github.com/apollographql/apollo-server/issues/7928
const initGraphQL = () => {
  return graphQLEnabled
    ? require('./graphql')(app)
    : Promise.resolve()
}

const startServer = async () => {
  // The gRPC listener must be up before the HTTP server reports ready: the health check probes
  // HTTP only, so CI could otherwise start gRPC tests with no gRPC listener bound yet.
  let grpcServer
  try {
    grpcServer = await startGrpcServer()
  } catch (err) {
    console.error('Failed to start gRPC server:', err)
    process.exit(1)
  }

  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      if (req.url.startsWith('/resource_renaming')) {
        res.writeHead(200)
        res.end('OK')
      } else {
        // Everything else goes to Express
        app(req, res)
      }
    })

    process.once('SIGTERM', () => {
      grpcServer.forceShutdown()
      server.close(error => {
        if (error) {
          console.error('Failed to close server during SIGTERM:', error)
          process.exitCode = 1
          return
        }
        console.log(JSON.stringify({
          event: 'system_tests.ffe.shutdown.server_closed',
          timestamp: new Date().toISOString()
        }))
      })
      server.closeIdleConnections?.()
    })

    server.listen(7777, '0.0.0.0', () => {
      tracer.trace('init.service', () => {})
      console.log('listening')
      resolve()
    })
  })
}

initGraphQL()
  .then(startServer)
  .catch(error => {
    console.error('Failed to start server:', error)
    process.exit(1)
  })
