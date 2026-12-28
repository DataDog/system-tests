const http = require('http')

function httpGetJson (url) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, (res) => {
      let body = ''
      res.on('data', (chunk) => { body += chunk })
      res.on('end', () => {
        try {
          resolve(JSON.parse(body))
        } catch (err) {
          reject(err)
        }
      })
    })
    req.setTimeout(10000, () => req.destroy(new Error('downstream request timed out after 10000ms')))
    req.on('error', reject)
  })
}

module.exports = {
  httpGetJson
}
