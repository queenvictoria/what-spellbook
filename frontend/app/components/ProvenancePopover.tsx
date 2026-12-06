import { useState } from "react"
import { Check, Copy, Info } from "lucide-react"

const EXAMPLE = `# Context source\n\nSource repository: https://example.com/project\nPinned commit: abc123\nRetrieved: 2026-12-07\nLicence: CC-BY-4.0\n\nDescribe what the files contain and how they were obtained.`

export function ProvenancePopover() {
  const [open, setOpen] = useState(false)
  const [copied, setCopied] = useState(false)

  async function copy() {
    await navigator.clipboard.writeText(EXAMPLE)
    setCopied(true)
    window.setTimeout(() => setCopied(false), 1500)
  }
  return (
    <span className="relative inline-block" onClick={(event) => event.preventDefault()}>
      <button
        type="button"
        aria-label="Show provenance example"
        className="text-parchment/60 hover:text-parchment"
        onClick={() => setOpen((value) => !value)}
      >
        <Info className="h-4 w-4" />
      </button>
      {open && (
        <div className="absolute left-0 top-6 z-20 w-80 rounded-md border border-void-700 bg-void-950 p-3 text-left text-xs shadow-xl">
          <div className="mb-2 flex items-center justify-between gap-2">
            <p className="font-medium text-parchment/90">Example PROVENANCE.md</p>
            <button
              type="button"
              aria-label="Copy provenance example"
              title={copied ? "Copied" : "Copy to clipboard"}
              className="text-parchment/60 hover:text-parchment"
              onClick={copy}
            >
              {copied ? <Check className="h-4 w-4 text-verdant-300" /> : <Copy className="h-4 w-4" />}
            </button>
          </div>
          <pre className="max-h-56 overflow-auto whitespace-pre-wrap text-parchment/65">{EXAMPLE}</pre>
        </div>
      )}
    </span>
  )
}
