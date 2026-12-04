const http = require('http')
const amqplib = require('amqplib')

function httpGetJson (url) {
  return new Promise((resolve, reject) => {
    http.get(url, (res) => {
      let body = ''
      res.on('data', (chunk) => { body += chunk })
      res.on('end', () => {
        try {
          resolve(JSON.parse(body))
        } catch (err) {
          reject(err)
        }
      })
    }).on('error', reject)
  })
}

async function rabbitmqProduce (queue, exchange, routingKey, message, headers) {
  const connection = await amqplib.connect('amqp://rabbitmq:5672')
  const channel = await connection.createChannel()

  await channel.assertExchange(exchange)
  await channel.assertQueue(queue)
  await channel.bindQueue(queue, exchange, routingKey)
  const options = headers && Object.keys(headers).length > 0 ? { headers } : undefined
  channel.publish(exchange, routingKey, Buffer.from(message), options)

  await channel.close()
  await connection.close()
}

async function rabbitmqConsume (queue, timeout, downstreamUrl) {
  const connection = await amqplib.connect('amqp://rabbitmq:5672')
  const channel = await connection.createChannel()

  await channel.assertQueue(queue)

  return new Promise((resolve, reject) => {
    let settled = false
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true
        reject(new Error('Message not received'))
      }
    }, timeout) // Set a timeout of n seconds for message reception

    try {
      const handleMessage = async (msg) => {
        if (!msg || settled) return
        const value = msg.content.toString()
        console.log({ value })
        console.log(msg.properties.headers)
        const rawHeaders = {}
        if (msg.properties && msg.properties.headers) {
          for (const [k, v] of Object.entries(msg.properties.headers)) {
            if (v !== undefined && v !== null) {
              rawHeaders[k] = Buffer.isBuffer(v) ? v.toString('utf8') : String(v)
            }
          }
        }
        const result = { message: value, headers: rawHeaders }
        try {
          if (downstreamUrl) {
            result.downstream_headers = await httpGetJson(downstreamUrl)
          }
          channel.ack(msg)
          settled = true
          clearTimeout(timer)
          resolve(result)
        } catch (err) {
          channel.ack(msg)
          settled = true
          clearTimeout(timer)
          reject(err)
        }
      }

      channel.consume(queue, handleMessage)
    } catch (e) {
      settled = true
      clearTimeout(timer)
      reject(e)
    }
  })
    .finally(async () => {
      await channel.close()
      await connection.close()
    })
}

module.exports = {
  rabbitmqProduce,
  rabbitmqConsume
}
