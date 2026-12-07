import { useEffect, useState } from "react"
import { LoaderCircle } from "lucide-react"
import type { ClassContextFile, IndexStatus, LicenceSource } from "@/api/types"
import { api } from "@/api/client"
import { apiBase } from "@/lib/browserSettings"
import { ErrorNotice } from "@/components/ErrorNotice"
import { Badge } from "@/components/ui/badge"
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
  const [currentInstalledSources, setCurrentInstalledSources] = useState(installedSources)
  const [indexStatus, setIndexStatus] = useState<IndexStatus | null>(null)
  const [indexError, setIndexError] = useState<unknown>(null)

  useEffect(() => {
    setCurrentFiles(files)
    setCurrentLicences(licences)
  }, [files, licences])

  useEffect(() => {
    setCurrentInstalledSources(installedSources)
  }, [installedSources])

  useEffect(() => {
    let active = true
    const refresh = () => api.indexStatus().then((status) => active && setIndexStatus(status)).catch(setIndexError)
    refresh()
    const timer = window.setInterval(refresh, 1000)
    return () => { active = false; window.clearInterval(timer) }
  }, [])

  async function index() {
    if (indexStatus?.state === "complete" && !window.confirm("Reindexing replaces the entire shared index with the currently installed contexts. Existing indexed data will be dropped. The current index remains available until the replacement is ready. Continue?")) return
    setIndexError(null)
    try { setIndexStatus(await api.startIndex()) } catch (reason) { setIndexError(reason) }
  }

  function chunksFor(source: { key: string }) {
    if (!indexStatus) return null
    const matches = indexStatus.breakdown.filter((item) =>
      source.key === "srd"
        ? item.doc_type === "srd"
        : source.key === "ionas-politis"
          ? item.doc_type === "ionas-politis"
          : item.source.includes(source.key),
    )
    const chunks = matches.reduce((total, item) => total + item.chunks, 0)
    return chunks > 0 ? chunks : null
  }

  const installed = currentInstalledSources.map((source) => {
    const licence = currentLicences.find((item) => item.key === source.key)
    return {
      ...source,
      note: licence?.note ?? "User-installed context available to the backend.",
      source_url: licence?.source_url ?? null,
    }
  })
  const srd = currentLicences.find((source) => source.key === "srd")

  async function remove(source: string, name: string) {
    if (!window.confirm(`Delete ${name}? This may make rules unavailable until restored.`)) return
    setBusy(source)
    setError(null)
    try {
      const deleteKey = source === "DnD-Vault-Companion-main" ? "ionas-politis" : source
      await api.deleteContext(deleteKey)
      const [files, sources, installed] = await Promise.all([
        api.classContextFiles(),
        api.licensing(),
        api.installedContexts(),
      ])
      setCurrentFiles(files)
      setCurrentLicences(sources)
      setCurrentInstalledSources(installed)
      setMessage(`${name} deleted.`)
    } catch (reason) { setError(reason) } finally { setBusy(null) }
  }

  async function update() {
    setBusy("srd")
    setError(null)
    try {
      await api.updateSrd()
      const [sources, installed] = await Promise.all([api.licensing(), api.installedContexts()])
      setCurrentLicences(sources)
      setCurrentInstalledSources(installed)
      setMessage("SRD updated.")
    } catch (reason) { setError(reason) } finally { setBusy(null) }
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
        {indexError != null && <ErrorNotice error={indexError} compact />}
        {message && <p className="text-sm text-verdant-400">{message}</p>}
        {indexStatus === null && (
          <div className="rounded-md border border-void-800 p-3 text-sm text-parchment/70">
            <LoaderCircle className="mr-2 inline h-4 w-4 animate-spin text-violet-300" /> Checking search index…
          </div>
        )}
        {indexStatus && (
          <div className="rounded-md border border-void-800 p-3">
            {indexStatus.state === "complete" && <p className="mb-3 text-xs text-radiant-200">Reindexing replaces the entire shared index with the currently installed contexts. Existing indexed data will be dropped. The current index remains available until the replacement is ready.</p>}
            <div className="flex items-center justify-between gap-3">
              <div>
                <p className="font-medium text-parchment/90">Search index</p>
                <p className="text-xs text-parchment/60">
                  {indexStatus.state === "running" ? `Indexing ${indexStatus.indexed} of ${indexStatus.total} documents…` : indexStatus.indexed_at ? `Indexed ${new Date(indexStatus.indexed_at).toLocaleString()}` : "Not indexed yet"}
                  {indexStatus.size ? ` · ${(indexStatus.size / 1024 / 1024).toFixed(1)} MB` : ""}
                </p>
              </div>
              <Button size="sm" variant="outline" onClick={index} disabled={indexStatus.state === "running"}>
                {indexStatus.state === "running" ? "Indexing…" : indexStatus.state === "complete" ? "Reindex" : "Index"}
              </Button>
            </div>
            {indexStatus.state === "running" && indexStatus.total > 0 && (
              <div className="mt-3 h-2 overflow-hidden rounded-full bg-void-800" role="progressbar" aria-valuemin={0} aria-valuemax={indexStatus.total} aria-valuenow={indexStatus.indexed}>
                <div className="h-full bg-arcane-400 transition-[width]" style={{ width: `${Math.round(indexStatus.indexed / indexStatus.total * 100)}%` }} />
              </div>
            )}
            {indexStatus.state === "error" && <p className="mt-2 text-xs text-red-300">{indexStatus.error}</p>}
          </div>
        )}
        {installed.filter((source, index, all) => all.findIndex((item) => item.key === source.key) === index).map((source) => (
          <div key={source.key} className="flex items-start justify-between gap-3 rounded-md border border-void-800 p-3">
            <div>
              <div className="flex items-center gap-2">
                <p className="font-medium text-parchment/90">{source.name}</p>
                {indexStatus === null
                  ? <Badge tone="muted"><LoaderCircle className="h-3 w-3 animate-spin text-violet-300" /> Checking index…</Badge>
                  : chunksFor(source) !== null
                    ? <Badge tone="muted">{chunksFor(source)!.toLocaleString()} chunks indexed</Badge>
                    : <Badge tone="radiant">Not indexed</Badge>}
              </div>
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
        {currentInstalledSources.filter((source, index, all) => all.findIndex((item) => item.key === source.key) === index).filter((source) => !installed.some((item) => item.key === source.key)).map((source) => (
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
