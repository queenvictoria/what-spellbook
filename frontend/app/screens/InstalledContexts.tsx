import { useEffect, useState } from "react"
import type { ClassContextFile, LicenceSource } from "@/api/types"
import { api } from "@/api/client"
import { apiBase } from "@/lib/browserSettings"
import { ErrorNotice } from "@/components/ErrorNotice"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"

export function InstalledContexts({
  files,
  licences,
  installedSources,
}: {
  files: ClassContextFile[]
  licences: LicenceSource[]
  installedSources: { name: string; key: string; provenance_url: string | null }[]
}) {
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [message, setMessage] = useState<string | null>(null)
  const [currentFiles, setCurrentFiles] = useState(files)
  const [currentLicences, setCurrentLicences] = useState(licences)

  useEffect(() => {
    setCurrentFiles(files)
    setCurrentLicences(licences)
  }, [files, licences])

  const installed = currentLicences.filter((source) => source.present)
  const srd = currentLicences.find((source) => source.key === "srd")

  async function remove(source: string, name: string) {
    if (!window.confirm(`Delete ${name}? This may make rules unavailable until restored.`)) return
    setBusy(source)
    setError(null)
    try {
      await api.deleteContext(source)
      setCurrentLicences((sources) => sources.map((item) => (
        item.key === source ? { ...item, present: false, provenance_url: null } : item
      )))
      setCurrentFiles((contextFiles) => contextFiles.filter((file) => !file.path.startsWith(`context/${source}/`)))
      setMessage(`${name} deleted.`)
    } catch (reason) { setError(reason) } finally { setBusy(null) }
  }

  async function update() {
    setBusy("srd")
    setError(null)
    try {     await api.updateSrd()
    setCurrentLicences((sources) => sources.map((source) => source.key === "srd" ? { ...source, present: true } : source))
    setMessage("SRD updated.") }    catch (reason) { setError(reason) } finally { setBusy(null) }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Installed contexts</CardTitle>
        <CardDescription>
          Context files currently available to the backend and the third-party sources they use.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        {error != null && <ErrorNotice error={error} compact />}
        {message && <p className="text-sm text-verdant-400">{message}</p>}
        {installed.map((source) => (
          <div key={source.key} className="flex items-start justify-between gap-3 rounded-md border border-void-800 p-3">
            <div>
              <p className="font-medium text-parchment/90">{source.name}</p>
              <p className="text-xs text-parchment/60">{source.note}</p>
              <div className="mt-2 flex gap-3 text-xs">
                {source.provenance_url && <a className="text-arcane-300 underline" href={`${apiBase()}${source.provenance_url}`} target="_blank" rel="noreferrer">
                  Read provenance
                </a>}
                {source.source_url && <a className="text-arcane-300 underline" href={source.source_url} target="_blank" rel="noreferrer">Source</a>}
              </div>
            </div>
            <div className="flex shrink-0 gap-2">
              {source.key === "srd" && <Button size="sm" variant="outline" onClick={update} disabled={busy !== null}>
                {busy === "srd" ? "Updating…" : "Update"}
              </Button>}
              <Button size="sm" variant="outline" onClick={() => remove(source.key, source.name)} disabled={busy !== null}>
                Delete
              </Button>
            </div>
          </div>
        ))}
        {currentLicences.filter((source) => !source.present && source.provenance_url && source.key !== "srd").map((source) => (
          <div key={`${source.key}-provenance`} className="rounded-md border border-void-800 p-3 text-xs">
            <p className="font-medium text-parchment/80">{source.name} is not installed</p>
            <div className="mt-2 flex gap-3">
              <a className="text-arcane-300 underline" href={`${apiBase()}${source.provenance_url}`} target="_blank" rel="noreferrer">Read provenance</a>
              {source.source_url && <a className="text-arcane-300 underline" href={source.source_url} target="_blank" rel="noreferrer">Source</a>}
            </div>
          </div>
        ))}
        {srd && !srd.present && (
          <div className="flex items-center justify-between gap-3 rounded-md border border-radiant-500/40 bg-radiant-500/5 p-3">
            <div>
              <p className="font-medium text-radiant-200">2024 SRD is not installed</p>
              <p className="text-xs text-parchment/60">
                The SRD is the included rules context used by the Rules tab and recommendations.
              </p>
              <a className="text-xs text-arcane-300 underline" href={srd.source_url} target="_blank" rel="noreferrer">
                Source
              </a>
            </div>
            <Button size="sm" variant="outline" onClick={update} disabled={busy !== null}>
              {busy === "srd" ? "Installing…" : "Install SRD"}
            </Button>
          </div>
        )}
        {installedSources.filter((source) => !currentLicences.some((licence) => licence.key === source.key && licence.present)).map((source) => (
          <div key={source.key} className="flex items-start justify-between gap-3 rounded-md border border-void-800 p-3">
            <div>
              <p className="font-medium text-parchment/90">{source.name}</p>
              <div className="mt-2 flex gap-3 text-xs">
                {source.provenance_url && <a className="text-arcane-300 underline" href={`${apiBase()}${source.provenance_url}`} target="_blank" rel="noreferrer">Read provenance</a>}
              </div>
            </div>
            <Button size="sm" variant="outline" onClick={() => remove(source.key, source.name)} disabled={busy !== null}>Delete</Button>
          </div>
        ))}
        <div>
          <p className="mb-2 font-medium text-parchment/90">
            Class context files ({currentFiles.length})
          </p>
          {currentFiles.length === 0 ? (
            <p className="text-xs text-parchment/50">No class context files installed.</p>
          ) : (
            <ul className="space-y-1 text-xs text-parchment/65">
              {currentFiles.map((file) => (
                <li key={file.path}>
                  <code>{file.path}</code>
                </li>
              ))}
            </ul>
          )}
        </div>
      </CardContent>
    </Card>
  )
}
