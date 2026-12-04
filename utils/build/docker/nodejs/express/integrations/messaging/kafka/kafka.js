const http = require('http')
const { Kafka } = require('kafkajs')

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

async function kafkaProduce (topic, message, headers) {
  const kafka = new Kafka({
    clientId: 'my-app-producer',
    brokers: ['kafka:9092'],
    retry: {
      initialRetryTime: 100, // Time to wait in milliseconds before the first retry
      retries: 20 // Number of retries before giving up
    }
  })
  const admin = kafka.admin()
  const producer = kafka.producer()
  const doKafkaOperations = async () => {
    await admin.connect()
    await producer.connect()
    await admin.createTopics({
      waitForLeaders: true, // While the topic already exists we use this to wait for leadership election to finish
      topics: [{ topic }]
    })
    const record = { value: message }
    if (headers && Object.keys(headers).length > 0) {
      record.headers = headers
    }
    await producer.send({
      topic,
      messages: [record]
    })
    await producer.disconnect()
    await admin.disconnect()
  }

  return await doKafkaOperations()
}

async function kafkaConsume (topic, timeout, downstreamUrl) {
  const kafka = new Kafka({
    clientId: 'my-app-consumer',
    brokers: ['kafka:9092'],
    retry: {
      initialRetryTime: 200, // Time to wait in milliseconds before the first retry
      retries: 50 // Number of retries before giving up
    }
  })
  let consumer
  const doKafkaOperations = async () => {
    consumer = kafka.consumer({ groupId: `testgroup1-${topic}` })

    await consumer.connect()
    await consumer.subscribe({ topic, fromBeginning: true })

    return new Promise((resolve, reject) => {
      let settled = false
      const timer = setTimeout(() => {
        if (!settled) {
          settled = true
          reject(new Error('Message not received'))
        }
      }, timeout) // Set a timeout of n seconds for message reception

      consumer.run({
        eachMessage: async ({ messageTopic, messagePartition, message }) => {
          if (settled) return
          const value = message.value.toString()
          console.log({ value })
          const rawHeaders = {}
          if (message.headers) {
            for (const [k, v] of Object.entries(message.headers)) {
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
            settled = true
            clearTimeout(timer)
            resolve(result)
          } catch (err) {
            settled = true
            clearTimeout(timer)
            reject(err)
          }
        }
      })
    })
  }

  return new Promise((resolve, reject) => {
    doKafkaOperations()
      .then(async (result) => {
        await consumer.stop()
        await consumer.disconnect()
        resolve(result)
      })
      .catch(async (error) => {
        console.log(error)
        if (consumer) {
          try {
            await consumer.stop()
            await consumer.disconnect()
          } catch (e) {}
        }
        reject(error)
      })
  })
}

module.exports = {
  kafkaProduce,
  kafkaConsume
}
