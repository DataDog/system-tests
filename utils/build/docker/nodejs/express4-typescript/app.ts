'use strict'

import { Request, Response } from "express";
import type { Client } from '@openfeature/server-sdk'
import http from 'http';

const tracer = require('dd-trace').init();
const { tags: { MANUAL_KEEP, MANUAL_DROP } } = require('dd-trace/ext');

const { OpenFeature } = require('@openfeature/server-sdk')
const { promisify } = require('util')
const app = require('express')()
const axios = require('axios')
const { Kafka } = require("kafkajs")
const { spawnSync } = require('child_process')
const crypto = require('crypto')

const multer = require('multer')
const uploadToMemory = multer({ storage: multer.memoryStorage(), limits: { fileSize: 200000 } })

const iast = require('./iast')
const di = require('./debugger')

iast.initData().catch(() => {})

app.use(require('body-parser').json());
app.use(require('body-parser').urlencoded({ extended: true }));
app.use(require('express-xml-bodyparser')());
app.use(require('cookie-parser')());

iast.initMiddlewares(app)

require('./auth')(app, tracer)
iast.initRoutes(app)

di.initRoutes(app)

app.get('/', (req: Request, res: Response) => {
  console.log('Received a request');
  res.set('Content-Type', 'text/plain');
  res.send('Hello world!\n');
});

app.get('/healthcheck', (req: Request, res: Response) => {
  res.json({
    status: 'ok',
    library: {
      name: 'nodejs',
      version: require('dd-trace/package.json').version
    }
  });
})

app.post('/waf', uploadToMemory.single('foo'), (req: Request, res: Response) => {
  res.send('Hello\n')
})


app.all(['/waf', '/waf/*'], (req: Request, res: Response) => {
  res.send('Hello\n');
});

app.get('/sample_rate_route/:i', (req: Request, res: Response) => {
  res.send('OK');
});

app.get('/api_security/sampling/:status', (req: Request, res: Response) => {
  res.status(parseInt(req.params.status) || 200)
  res.send('Hello!')
})

app.get('/api_security_sampling/:i', (req: Request, res: Response) => {
  res.send('OK')
})

app.get('/params/:value', (req: Request, res: Response) => {
  res.send('OK');
});

app.get('/headers', (req: Request, res: Response) => {
  res.set({
    'content-type': 'text/plain',
    'content-length': '42',
    'content-language': 'en-US',
  });

  res.send('Hello, headers!');
});

app.get('/customResponseHeaders', (req: Request, res: Response) => {
  res.set({
    'content-type': 'text/plain',
    'content-language': 'en-US',
    'x-test-header-1': 'value1',
    'x-test-header-2': 'value2',
    'x-test-header-3': 'value3',
    'x-test-header-4': 'value4',
    'x-test-header-5': 'value5',
  });

  res.send('OK');
});

app.get('/authorization_related_headers', (req: Request, res: Response) => {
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

app.get('/exceedResponseHeaders', (req: Request, res: Response) => {
  res.set('content-language', 'text/plain');
  for (let i: number = 0; i < 50; i++) {
    res.set(`x-test-header-${i}`, `value${i}`);
  }
  res.set('content-language', 'en-US');

  res.send('OK');
});

app.get('/identify', (req: Request, res: Response) => {
  tracer.setUser({
    id: 'usr.id',
    email: 'usr.email',
    name: 'usr.name',
    session_id: 'usr.session_id',
    role: 'usr.role',
    scope: 'usr.scope'
  });

  res.send('OK');
});

app.get('/session/new', (req: Request, res: Response) => {
  // I'm using assign otherwise typescript complains about the unknnown property
  Object.assign(req.session, { someData: 'blabla' }) // needed for the session to be saved
  res.send(req.sessionID)
})

app.get('/status', (req: Request, res: Response) => {
  res.status(parseInt('' + req.query.code)).send('OK');
});

app.get("/trace/manual_keep_drop", (req: Request, res: Response) => {
  const decision = req.query.decision

  if (decision !== 'keep' && decision !== 'drop') {
    return res.status(400).send('decision must be keep or drop');
  }

  tracer.scope().active().setTag(decision === 'keep' ? MANUAL_KEEP : MANUAL_DROP, true);

  // Call downstream so that tests can assert on the sampling decision that gets propagated
  const url = 'http://localhost:7777/'
  const request = http.request({ hostname: 'localhost', port: 7777, path: '/', method: 'GET' }, (response: http.IncomingMessage) => {
    response.on('data', () => {})

    response.on('end', () => {
      res.json({
        url,
        status_code: response.statusCode,
        request_headers: request.getHeaders(),
        response_headers: response.headers
      })
    })
  })

  request.on('error', (error: Error) => {
    console.log(error)
    res.status(500).send(error.message)
  })

  request.end()
});

app.get("/make_distant_call", (req: Request, res: Response) => {
  const url = req.query.url
  console.log(url)

  const parsedUrl = new URL(url as string)
  const method = String(req.query.method || 'GET')

  // Passing the URL object preserves query strings and credentials. This endpoint is used by
  // semantic-convention tests that need the tracer to observe the complete outbound request.
  const request = http.request(parsedUrl, { method }, (response: http.IncomingMessage) => {
    let responseBody = ''
    response.on('data', (chunk) => {
      responseBody += chunk
    })

    response.on('end', () => {
      res.json({
        url,
        status_code: response.statusCode,
        request_headers: (response as any).req._headers,
        response_headers: response.headers,
        response_body: responseBody
      })
    })
  })

  // Handle errors
  request.on('error', (error: Error) => {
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

app.get("/security/thread_context_sharing", (req: Request, res: Response) => {
  const path = req.query.path;
  if (typeof path !== "string" || path === "") {
    res.status(400).send("missing path query parameter");
    return;
  }

  // Synchronous on purpose: async fs opens the file on a libuv worker thread, which does not carry
  // the request's thread context that the security agent reads.
  require("fs").writeFileSync(path, "thread context sharing");

  const context = tracer.scope().active().context();
  res.json({
    trace_id: BigInt(`0x${context.toTraceId(true)}`).toString(),
    span_id: context.toSpanId()
  });
});

app.get("/user_login_success_event", (req: Request, res: Response) => {
  const userId = req.query.event_user_id || "system_tests_user";

  tracer.appsec.trackUserLoginSuccessEvent({
    id: userId,
    email: "system_tests_user@system_tests_user.com",
    name: "system_tests_user"
  }, { metadata0: "value0", metadata1: "value1" });

  res.send("OK");
});

app.get("/user_login_failure_event", (req: Request, res: Response) => {
  const userId = req.query.event_user_id || "system_tests_user";
  let exists = true;
  if (req.query && req.query.hasOwnProperty("event_user_exists")) {
    exists = (req.query.event_user_exists + "").toLowerCase() === "true"
  }

  tracer.appsec.trackUserLoginFailureEvent(userId, exists, { metadata0: "value0", metadata1: "value1" });

  res.send("OK");
});

app.post('/user_login_success_event_v2', (req: Request, res: Response) => {
  const login = req.body.login;
  const userId = req.body.user_id;
  const metadata = req.body.metadata;

  tracer.appsec.eventTrackingV2?.trackUserLoginSuccess(login, userId, metadata);

  res.send('OK');
});

app.post('/user_login_failure_event_v2', (req: Request, res: Response) => {
  const login = req.body.login;
  const exists = req.body.exists?.trim() === 'true';
  const metadata = req.body.metadata;

  tracer.appsec.eventTrackingV2?.trackUserLoginFailure(login, exists, metadata);

  res.send('OK');
});

app.get("/custom_event", (req: Request, res: Response) => {
  const eventName = req.query.event_name || "system_tests_event";

  tracer.appsec.trackCustomEvent(eventName, { metadata0: "value0", metadata1: "value1" });

  res.send("OK");
});

app.get("/users", (req: Request, res: Response) => {
  let user: { id?: any } = {}
  if (req.query['user']) {
    user.id = req.query['user']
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
});

app.get("/dsm", (req: Request, res: Response) => {
  const kafka = new Kafka({
    clientId: 'my-app',
    brokers: ['kafka:9092'],
    retry: {
      initialRetryTime: 100, // Time to wait in milliseconds before the first retry
      retries: 20, // Number of retries before giving up
    },
  })
  const producer = kafka.producer()
  const doKafkaOperations = async () => {
    await producer.connect()
    await producer.send({
      topic: 'dsm-system-tests-queue',
      messages: [
        { value: 'hello world!' },
      ],
    })
    await producer.disconnect()

    const consumer = kafka.consumer({ groupId: 'testgroup1' })

    await consumer.connect()
    await consumer.subscribe({ topic: 'dsm-system-tests-queue', fromBeginning: true })

    await consumer.run({
      eachMessage: async () => {
        await consumer.stop();
        await consumer.disconnect();
      },
    })
  }
  doKafkaOperations()
    .then(() => {
      res.send('ok');
    })
    .catch((error: Error) => {
      console.error(error);
      res.status(500).send('Internal Server Error');
    });
});

app.get('/load_dependency', (req: Request, res: Response) => {
  console.log('Load dependency endpoint');
  const glob = require("glob")
  res.send("Loaded a dependency")
});

app.all('/tag_value/:tag_value/:status_code', (req: Request, res: Response) => {
  require('dd-trace/packages/dd-trace/src/plugins/util/web')
    .root(req).setTag('appsec.events.system_tests_appsec_event.value', req.params.tag_value);

  for (const [k, v] of Object.entries(req.query)) {
    res.set(k, v && v.toString());
  }

  res.status(parseInt(req.params.status_code) || 200)

  if (req.params.tag_value.startsWith?.('payload_in_response_body') && req.method === 'POST') {
    res.send({ payload: req.body });
  } else {
    res.send('Value tagged');
  }
});

app.post('/shell_execution', (req: Request, res: Response) => {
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

app.get('/createextraservice', (req: Request, res: Response) => {
  const serviceName = req.query['serviceName']

  const span = tracer.scope().active()
  span.setTag('service.name', serviceName)

  res.send('OK')
})

// try to flush as much stuff as possible from the library
app.get('/flush', (req: Request, res: Response) => {
  // doesn't have a callback :(
  // tracer._tracer?._dataStreamsProcessor?.writer?.flush?.()
  tracer.dogstatsd?.flush?.()
  tracer._pluginManager?._pluginsByName?.openai?.metrics?.flush?.()
  tracer._tracer?._processor?._stats?.onInterval()
  // force FFE exposure events out immediately instead of waiting for the writer's periodic flush
  require('diagnostics_channel').channel('ffe:writers:flush').publish()

  // does have a callback :)
  const promises = []

  const { profiler } = require('dd-trace/packages/dd-trace/src/profiling/')
  if (profiler?._collect) {
    promises.push(profiler._collect('on_shutdown'))
  }

  if (tracer._tracer?._exporter?._writer?.flush) {
    promises.push(promisify((err: any) => tracer._tracer._exporter._writer.flush(err))())
  }

  if (tracer._pluginManager?._pluginsByName?.openai?.logger?.flush) {
    promises.push(promisify((err: any) => tracer._pluginManager._pluginsByName.openai.logger.flush(err))())
  }

  try {
    const { metrics } = require('@opentelemetry/api')
    const meterProvider: any = metrics.getMeterProvider()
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

app.get('/requestdownstream', async (req: Request, res: Response) => {
  try {
    const resFetch = await axios.get('http://127.0.0.1:7777/returnheaders')
    return res.json(resFetch.data)
  } catch (e) {
    return res.status(500).send(e)
  }
})

app.get('/returnheaders', (req: Request, res: Response) => {
  res.json({ ...req.headers })
})

app.get('/vulnerablerequestdownstream', async (req: Request, res: Response) => {
  try {
    crypto.createHash('md5').update('password').digest('hex')
    const resFetch = await axios.get('http://127.0.0.1:7777/returnheaders')
    return res.json(resFetch.data)
  } catch (e) {
    return res.status(500).send(e)
  }
})

app.get('/set_cookie', (req: Request, res: Response) => {
  const name = req.query['name']
  const value = req.query['value']

  res.header('Set-Cookie', `${name}=${value}`)
  res.send('OK')
})

const DOWNSTREAM_RESPONSE_BODY_LIMIT_PROFILES = new Set([
  'invalid_content_type',
  'content_length_missing',
  'content_length_too_big'
])

function forwardExternalRequest (req: Request, res: Response, downstreamPath?: string) {
  const status = req.query.status || '200'
  const urlExtra = req.query.url_extra || ''

  const headers: any = {}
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

app.all('/external_request', (req: Request, res: Response) => {
  forwardExternalRequest(req, res)
})

app.all('/external_request/body_limit/:failureReason', (req: Request, res: Response) => {
  const { failureReason } = req.params
  if (!DOWNSTREAM_RESPONSE_BODY_LIMIT_PROFILES.has(failureReason)) {
    res.status(404).json({ error: 'unknown failure reason' })
    return
  }

  forwardExternalRequest(req, res, `/downstream_response/${failureReason}`)
})

app.get('/external_request/redirect', (req: Request, res: Response) => {
  const headers: any = {}
  for (const [key, value] of Object.entries(req.query)) {
    headers[key] = String(value)
  }

  const totalRedirects = req.query.totalRedirects || '0'

  // Recursive function to follow redirects
  const followRedirect = (path: string) => {
    const options = {
      hostname: 'internal_server',
      port: 8089,
      path,
      method: 'GET',
      headers
    }

    const request = http.request(options, (response: http.IncomingMessage) => {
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

let openFeatureClient: Client | null = null
let openFeatureClientPromise: Promise<Client> | null = null

async function getOpenFeatureClient (): Promise<Client | null> {
  if (openFeatureClient) {
    return openFeatureClient
  }

  if (process.env.DD_FEATURE_FLAGS_ENABLED === 'false') {
    return null
  }

  if (!openFeatureClientPromise) {
    openFeatureClientPromise = OpenFeature.setProviderAndWait(tracer.openfeature)
      .then(() => {
        openFeatureClient = OpenFeature.getClient()
        return openFeatureClient
      })
      .catch((error: unknown) => {
        openFeatureClientPromise = null
        throw error
      })
  }

  return openFeatureClientPromise
}

app.post('/ffe', async (req: Request, res: Response) => {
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

    return res.status(200).json({ value, count: keys.length })
  } catch (error: any) {
    console.error('[FFE] Error:', error)
    return res.status(500).json({ error: error.message })
  }
})

const startServer = () => {
  return new Promise((resolve) => {
    const server = http.createServer((req: http.IncomingMessage, res: http.ServerResponse) => {
      if (req.url?.startsWith('/resource_renaming')) {
        res.writeHead(200)
        res.end('OK')
      } else {
        // Everything else goes to Express
        app(req, res)
      }
    })

    process.once('SIGTERM', () => {
      server.close((error) => {
        if (error) {
          console.error('Failed to close server during SIGTERM:', error)
          process.exitCode = 1
        }
      });
      (server as http.Server & { closeIdleConnections?: () => void }).closeIdleConnections?.()
    })

    server.listen(7777, '0.0.0.0', () => {
      tracer.trace('init.service', () => {})
      console.log('listening')
      resolve(true)
    })
  })
}

require('./graphql')(app)
  .then(startServer)
  .catch((error: Error) => {
    console.error('Failed to start server:', error)
    process.exit(1)
  })
