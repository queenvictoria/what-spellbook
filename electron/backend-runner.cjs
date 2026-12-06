const { spawn } = require('node:child_process')
const path = require('node:path')

const python = process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3')
const root = path.dirname(__dirname)
const child = spawn(python, ['-m', 'uvicorn', 'backend.api.main:get_app', '--factory', '--host', '127.0.0.1', '--port', process.env.API_PORT || '8000'], {
  cwd: root,
  env: { ...process.env, PYTHONPATH: root },
  stdio: 'inherit',
})
child.on('exit', code => process.exit(code ?? 1))
