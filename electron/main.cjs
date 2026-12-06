const { app, BrowserWindow, dialog } = require('electron')
const { fork } = require('node:child_process')
const path = require('node:path')
const http = require('node:http')

const isDev = process.argv.includes('--dev')
const apiPort = Number(process.env.API_PORT || 8000)
const apiUrl = `http://127.0.0.1:${apiPort}`
let backend

function waitForApi(timeoutMs = 30000) {
  const started = Date.now()
  return new Promise((resolve, reject) => {
    const retry = () => {
      if (Date.now() - started >= timeoutMs) return reject(new Error('The local API did not start in time.'))
      setTimeout(probe, 250)
    }
    const probe = () => {
      const request = http.get(`${apiUrl}/api/health`, response => {
        response.resume()
        if (response.statusCode && response.statusCode < 500) resolve()
        else retry()
      })
      request.on('error', retry)
      request.setTimeout(1000, () => { request.destroy(); retry() })
    }
    probe()
  })
}

function startBackend() {
  const cwd = app.getAppPath()
  const runner = path.join(cwd, 'electron', 'backend-runner.cjs')
  backend = fork(runner, [], { cwd, env: { ...process.env, API_PORT: String(apiPort) }, silent: true })
  backend.on('error', error => console.error('Backend process failed:', error))
}

async function createWindow() {
  const window = new BrowserWindow({
    width: 1280, height: 900, minWidth: 900, minHeight: 650,
    webPreferences: {
      preload: path.join(app.getAppPath(), 'electron', 'preload.cjs'),
      contextIsolation: true, nodeIntegration: false, sandbox: true,
    },
  })
  const url = isDev ? 'http://localhost:5173' : `file://${path.join(app.getAppPath(), 'frontend', 'dist', 'index.html')}`
  await window.loadURL(url)
}

app.whenReady().then(async () => {
  if (!isDev) startBackend()
  try {
    if (!isDev) await waitForApi()
    await createWindow()
  } catch (error) {
    await dialog.showMessageBox({ type: 'error', title: 'What Loadout', message: error.message })
    app.quit()
  }
})

app.on('before-quit', () => { if (backend && !backend.killed) backend.kill() })
app.on('window-all-closed', () => { if (process.platform !== 'darwin') app.quit() })
