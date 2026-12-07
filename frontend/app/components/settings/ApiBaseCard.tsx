import { useState } from "react"
import { RotateCcw, Save } from "lucide-react"
import { api } from "@/api/client"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { apiBaseError, BUILD_API_BASE, hasApiBaseOverride, readApiBase, writeApiBase } from "@/lib/browserSettings"
import { cn } from "@/lib/utils"

export function ApiBaseCard() {
  const [value, setValue] = useState(() => readApiBase() ?? "")
  const [override, setOverride] = useState(() => hasApiBaseOverride())
  const [note, setNote] = useState<string | null>(null)
  const [checking, setChecking] = useState(false)
  const [result, setResult] = useState<{ ok: boolean; message: string } | null>(
    null,
  )

  const formatError = apiBaseError(value)

  function apply() {
    if (formatError) return
    const stored = writeApiBase(value)
    setOverride(hasApiBaseOverride())
    setNote(
      stored
        ? null
        : "This browser refused to store the value; it will apply for this session only.",
    )
    setResult(null)
  }

  function reset() {
    writeApiBase(null)
    setValue("")
    setOverride(false)
    setNote(null)
    setResult(null)
  }

  async function check() {
    setChecking(true)
    setResult(null)
    try {
      const health = await api.health()
      setResult({
        ok: true,
        message: `Reached the API. Model: ${health.model ?? "unknown"}.`,
      })
    } catch (e) {
      setResult({
        ok: false,
        message: e instanceof Error ? e.message : String(e),
      })
    } finally {
      setChecking(false)
    }
  }

  const dirty = value.trim() !== (readApiBase() ?? "")

  return (
    <Card>
      <CardHeader>
        <CardTitle>API address</CardTitle>
        <CardDescription>
          Stored in this browser, not on the server — it has to be known before
          a request can be made, so it cannot be fetched from the API it points
          at. Leave it empty to use the build's default.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="flex gap-2">
          <Input
            value={value}
            onChange={(event) => {
              setNote(null)
              setValue(event.target.value)
            }}
            placeholder={BUILD_API_BASE}
            spellCheck={false}
            aria-invalid={formatError !== null}
            aria-label="API base address"
          />
          <Button
            variant="outline"
            size="icon"
            aria-label="Use the default"
            onClick={reset}
          >
            <RotateCcw className="h-4 w-4" />
          </Button>
        </div>

        {formatError && <p className="text-xs text-red-300">{formatError}</p>}

        <p className="text-xs text-parchment/50">
          {override
            ? "Currently overridden."
            : "Currently using the build's default."}{" "}
          Default: <code className="text-parchment/70">{BUILD_API_BASE}</code>
        </p>

        <div className="flex flex-wrap items-center gap-3">
          <Button onClick={apply} disabled={!!formatError || !dirty}>
            <Save className="h-4 w-4" />
            Apply
          </Button>
          {/* A real request, because a syntactically valid address can still be nothing — which
              is how a typo in this field presents: every screen fails, and the message points
              at the API rather than at the box that caused it. */}
          <Button variant="outline" onClick={check} disabled={checking}>
            {checking ? "Checking…" : "Test connection"}
          </Button>
          {note && <span className="text-xs text-radiant-300">{note}</span>}
        </div>

        {result && (
          <p
            className={cn(
              "text-xs",
              result.ok ? "text-verdant-400" : "text-red-300",
            )}
          >
            {result.message}
          </p>
        )}
      </CardContent>
    </Card>
  )
}
