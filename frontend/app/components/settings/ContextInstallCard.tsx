import { useState } from "react"
import type { DragEvent } from "react"
import { UploadCloud } from "lucide-react"
import { ErrorNotice } from "@/components/ErrorNotice"
import { ProvenancePopover } from "@/components/ProvenancePopover"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { cn } from "@/lib/utils"

export function ContextInstallCard({
  archive,
  provenance,
  provenanceText,
  contextUrl,
  previewingProvenance,
  installing,
  message,
  error,
  onArchive,
  onProvenance,
  onProvenanceText,
  onUrl,
  onPreview,
  onInstall,
}: {
  archive: File | null
  provenance: File | null
  provenanceText: string
  contextUrl: string
  previewingProvenance: boolean
  installing: boolean
  message: string | null
  error: unknown
  onArchive: (file: File | null) => void
  onProvenance: (file: File | null) => void
  onProvenanceText: (text: string) => void
  onUrl: (url: string) => void
  onPreview: () => void
  onInstall: (mode: "url" | "files") => void
}) {
  const [dragTarget, setDragTarget] = useState<"archive" | "provenance" | null>(
    null,
  )
  const [installMode, setInstallMode] = useState<"url" | "files">("url")

  function choose(target: "archive" | "provenance", file: File | undefined) {
    if (!file) return
    if (target === "archive") onArchive(file)
    else onProvenance(file)
  }

  function drop(
    target: "archive" | "provenance",
    event: DragEvent<HTMLLabelElement>,
  ) {
    event.preventDefault()
    setDragTarget(null)
    choose(target, event.dataTransfer.files[0])
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Install context</CardTitle>
        <CardDescription>
          Upload a ZIP containing context directories and a matching
          PROVENANCE.md, or install a generic HTTPS archive. The provenance
          preview is editable before installation.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div
          className="flex gap-1 border-b border-void-800"
          role="tablist"
          aria-label="Context installation method"
        >
          {(["url", "files"] as const).map((mode) => (
            <button
              key={mode}
              type="button"
              role="tab"
              aria-selected={installMode === mode}
              onClick={() => setInstallMode(mode)}
              className={cn(
                "border-b-2 px-3 py-2 text-sm capitalize transition-colors",
                installMode === mode
                  ? "border-arcane-400 text-parchment"
                  : "border-transparent text-parchment/55 hover:text-parchment",
              )}
            >
              {mode === "url" ? "URL" : "Files"}
            </button>
          ))}
        </div>
        {installMode === "url" && (
          <div className="space-y-2">
            <label className="text-sm text-parchment/80">
              HTTPS repository/archive URL
            </label>
            <input
              className="font-mono text-sm w-full rounded-md border border-void-700 bg-void-950 p-2"
              value={contextUrl}
              onChange={(event) => onUrl(event.target.value)}
              placeholder="https://github.com/owner/repo"
            />
            <Button
              variant="outline"
              onClick={onPreview}
              disabled={
                !contextUrl.trim() || previewingProvenance || installing
              }
            >
              {previewingProvenance
                ? "Generating provenance…"
                : "Generate provenance"}
            </Button>
            <textarea
              className="min-h-36 w-full rounded-md border border-void-700 bg-void-950 p-2 text-sm"
              value={provenanceText}
              onChange={(event) => onProvenanceText(event.target.value)}
              placeholder="Generated provenance preview appears here; edit it before installing."
            />
          </div>
        )}
        {installMode === "files" && (
          <div className="grid gap-4 sm:grid-cols-2">
            <DropZone
              label="Context ZIP"
              hint="Drop a .zip file here"
              file={archive}
              active={dragTarget === "archive"}
              onDragEnter={() => setDragTarget("archive")}
              onDragLeave={() => setDragTarget(null)}
              onDrop={(event) => drop("archive", event)}
              onChange={(file) => choose("archive", file)}
              accept=".zip,application/zip"
            />
            <DropZone
              label="PROVENANCE.md"
              hint="Drop the provenance file here"
              help={<ProvenancePopover />}
              file={provenance}
              active={dragTarget === "provenance"}
              onDragEnter={() => setDragTarget("provenance")}
              onDragLeave={() => setDragTarget(null)}
              onDrop={(event) => drop("provenance", event)}
              onChange={(file) => choose("provenance", file)}
              accept=".md,text/markdown,text/plain"
            />
          </div>
        )}
        {error != null && <ErrorNotice error={error} compact />}
        {message && <p className="text-sm text-verdant-400">{message}</p>}
        <Button
          onClick={() => onInstall(installMode)}
          disabled={
            installMode === "url"
              ? !contextUrl.trim() || !provenanceText.trim()
              : !archive || !provenance || installing
          }
        >
          {installing ? "Installing…" : "Install context"}
        </Button>
      </CardContent>
    </Card>
  )
}

function DropZone({
  label,
  hint,
  help,
  file,
  active,
  onDragEnter,
  onDragLeave,
  onDrop,
  onChange,
  accept,
}: {
  label: string
  hint: string
  help?: React.ReactNode
  file: File | null
  active: boolean
  onDragEnter: () => void
  onDragLeave: () => void
  onDrop: (event: DragEvent<HTMLLabelElement>) => void
  onChange: (file: File | undefined) => void
  accept: string
}) {
  return (
    <label
      className={cn(
        "group relative flex min-h-52 cursor-pointer flex-col items-center justify-center rounded-xl",
        "border-2 border-dashed px-5 py-6 text-center transition-colors",
        active
          ? "border-arcane-400 bg-arcane-500/15"
          : "border-void-700 bg-void-950/30 hover:border-arcane-500/70 hover:bg-arcane-500/5",
      )}
      onDragEnter={(event) => {
        event.preventDefault()
        onDragEnter()
      }}
      onDragOver={(event) => event.preventDefault()}
      onDragLeave={onDragLeave}
      onDrop={onDrop}
    >
      <input
        type="file"
        accept={accept}
        className="sr-only"
        onChange={(event) => onChange(event.target.files?.[0])}
      />
      <UploadCloud
        className={cn(
          "mb-4 h-14 w-14 text-arcane-400 transition-transform",
          active && "scale-110",
        )}
        strokeWidth={1.7}
      />
      <span className="text-sm font-medium text-parchment">
        {file ? file.name : label}
      </span>
      {help}
      <span className="mt-1 text-xs text-parchment/55">
        {file ? "Click to replace" : hint}
      </span>
    </label>
  )
}

