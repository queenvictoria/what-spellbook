const { contextBridge } = require('electron')

// Keep the renderer browser-compatible. The API is intentionally reached over HTTP;
// no Node or filesystem capability is exposed to untrusted UI code.
contextBridge.exposeInMainWorld('electron', {
  platform: process.platform,
  isPackaged: true,
})
