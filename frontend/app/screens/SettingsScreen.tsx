import { useCallback, useEffect, useState } from "react"
import { useIndexStatus } from "@/lib/useIndexStatus"
import { NavLink, useLocation } from "react-router-dom"
import { LoaderCircle, RotateCcw, Save, Check } from "lucide-react"

import { api } from "@/api/client"
import type {
  ClassContextFile,
  InstalledContext,
  LicenceSource,
  Settings,
  SettingField,
} from "@/api/types"
import { ErrorNotice } from "@/components/ErrorNotice"
import { Resolved, Row } from "@/components/settings/SettingsField"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import {
  clearModelSettings,
  readModelSettings,
  writeModelSettings,
  type StoredModelSettings,
} from "@/lib/browserSettings"
import { cn } from "@/lib/utils"
import { InstalledContexts } from "./InstalledContexts"
import { ApiBaseCard } from "@/components/settings/ApiBaseCard"
import { ContextInstallCard } from "@/components/settings/ContextInstallCard"
import { SettingsField as Field } from "@/components/settings/SettingsField"
import { groupFields, modelSuggestions, seed } from "@/lib/settings"

/**
 * Where the app reads its configuration from: this browser.
 *
 * The models, their providers and the provider keys are stored in `localStorage` and pushed to
 * the API. The server keeps nothing — `PUT /api/settings` holds what it is sent **in memory for
 * the life of the process** so the model client can be built from it, and writes no file,
 * because the key is a credential and a server-side copy of it is a liability nobody asked for.
 * Two consequences this screen has to be honest about:
 *
 * * **This browser is the only durable copy.** Clearing site data loses the settings, and the
 *   next run falls back to whatever the server's environment has.
 * * **A restart does not lose them.** The page re-pushes what it has stored on load, so a
 *   server restart does not quietly revert the choice.
 */
export function SettingsScreen() {
  const location = useLocation()
  const section = location.pathname.split("/").at(-1) ?? "models"
  const indexStatus = useIndexStatus()
  const [settings, setSettings] = useState<Settings | null>(null)
  const [modelCatalogs, setModelCatalogs] = useState<Record<string, string[]>>(
    {},
  )
  const [modelCosts, setModelCosts] = useState<Record<string, string>>({})
  const [modelUrls, setModelUrls] = useState<Record<string, string>>({})
  const [modelSearchLoading, setModelSearchLoading] = useState<
    Record<string, boolean>
  >({})
  const [error, setError] = useState<unknown>(null)
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  const [touched, setTouched] = useState<Record<string, boolean>>({})
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<unknown>(null)
  const [saved, setSaved] = useState(false)
  const [contextArchive, setContextArchive] = useState<File | null>(null)
  const [contextUrl, setContextUrl] = useState("")
  const [provenance, setProvenance] = useState<File | null>(null)
  const [provenanceText, setProvenanceText] = useState("")
  const [previewingProvenance, setPreviewingProvenance] = useState(false)
  const [installingContext, setInstallingContext] = useState(false)
  const [contextMessage, setContextMessage] = useState<string | null>(null)
  const [contextError, setContextError] = useState<unknown>(null)
  const [installedContexts, setInstalledContexts] = useState<
    ClassContextFile[]
  >([])
  const [installedSources, setInstalledSources] = useState<InstalledContext[]>(
    [],
  )
  const [licences, setLicences] = useState<LicenceSource[]>([])

  /**
   * Read the server's definitions, apply what this browser has stored, and push it back.
   *
   * The push is what makes the browser the source of truth rather than just a form: without
   * it, stored settings would only take effect after the user pressed Save again following
   * every reload or server restart.
   *
   * **A browser with nothing stored must not push.** An empty push means "forget everything"
   * — that is what Reset sends — so opening this page from an origin with an empty
   * `localStorage` silently reverted the server to its environment defaults. That is not a
   * corner case: `localStorage` is per-origin, so a second dev server on another port (or the
   * production build served from a different one) is a *different* store, and simply opening
   * Settings there switched the model back to Ollama no matter what the first tab had saved.
   * The symptom is a setting that reverts by itself, and a local model doing the work after
   * every provider had been set to a remote one.
   *
   * So the push happens only when this browser actually has an opinion. Nothing stored means
   * nothing to say, and the page shows the server's resolved values instead.
   */
  const load = useCallback(() => {
    api
      .settings()
      .then(async (definitions) => {
        const stored = readModelSettings()
        const hasStored = Object.keys(stored).length > 0
        const applied = hasStored ? await api.saveSettings(stored) : definitions
        setSettings(applied)
        setDrafts(seed(definitions, stored))
        setTouched({})
      })
      .catch(setError)
  }, [])

  useEffect(load, [load])

  useEffect(() => {
    if (section !== "models") return
    api
      .models()
      .then((catalogs) => {
        setModelCatalogs(
          Object.fromEntries(
            catalogs.map((catalog) => [catalog.provider, catalog.models]),
          ),
        )
        setModelCosts(catalogs[0]?.costs ?? {})
        setModelUrls(catalogs[0]?.urls ?? {})
      })
      .catch(() => setModelCatalogs({}))
  }, [section])

  const searchProviderModels = useCallback(
    async (provider: string, search: string) => {
      setModelSearchLoading((current) => ({ ...current, [provider]: true }))
      try {
        const catalogs = await api.models(provider, search)
        setModelCatalogs((current) => ({
          ...current,
          [provider]: catalogs[0]?.models ?? [],
        }))
        if (provider === "openrouter") {
          setModelCosts(catalogs[0]?.costs ?? {})
          setModelUrls(catalogs[0]?.urls ?? {})
        }
      } finally {
        setModelSearchLoading((current) => ({ ...current, [provider]: false }))
      }
    },
    [],
  )

  useEffect(() => {
    if (section !== "context") return
    Promise.all([
      api.classContextFiles(),
      api.licensing(),
      api.installedContexts(),
    ])
      .then(([files, sources, installed]) => {
        setInstalledContexts(files)
        setInstalledSources(installed)
        setLicences(sources)
      })
      .catch(setContextError)
  }, [section])

  /**
   * What to push: only the boxes the user has actually changed.
   *
   * This is the fix for a second save wiping the key. A secret box is never pre-filled — the
   * server only ever sends a mask, so filling it in would write the mask back as the key — so
   * the page cannot resend a key it already holds. Sending every box regardless therefore sent
   * an empty string for the key on every save after the first, and "blank" means "remove it".
   * An absent field means "no change", so only touched boxes are sent, plus a secret that has
   * been explicitly cleared (which sends `""` and is the Clear button's whole job).
   */
  function current(): StoredModelSettings {
    if (!settings) return {}
    const values: StoredModelSettings = {}
    for (const field of settings.fields) {
      if (!touched[field.key]) continue
      values[field.key as keyof StoredModelSettings] = drafts[field.key] ?? ""
    }
    return values
  }

  function edit(field: SettingField, value: string) {
    setSaved(false)
    setTouched((current) => ({ ...current, [field.key]: true }))
    setDrafts((current) => ({ ...current, [field.key]: value }))
  }

  async function save() {
    setSaving(true)
    setSaveError(null)
    setSaved(false)
    try {
      const values = current()
      // Merged into what is already stored rather than replacing it, because `values` is a
      // diff: replacing would drop every untouched box, and the stored copy has to stay whole
      // because it is the one that survives a server restart.
      const stored: StoredModelSettings = { ...readModelSettings(), ...values }
      for (const key of Object.keys(values) as (keyof StoredModelSettings)[]) {
        if (!stored[key]) delete stored[key]
      }
      const kept = writeModelSettings(stored)
      // Pushed even when storage refused, so the session still behaves as the form says - the
      // alternative is a Save button that appears to do nothing at all.
      const applied = await api.saveSettings(values)
      setSettings(applied)
      // Re-seed from what is now stored, and forget what was touched: the boxes have to agree
      // with the picture the page just made durable, and a field left "touched" reads as dirty
      // after a successful save. Seeding from the stored copy rather than from
      // `applied.fields` is deliberate — a field's `value` in the response is the *server's*
      // environment value, which is usually null here, so seeding from it blanked every box.
      setDrafts(seed(applied, stored))
      setTouched({})
      if (!kept) setSaveError(new Error(NOT_STORED))
      setSaved(true)
    } catch (e) {
      setSaveError(e)
    } finally {
      setSaving(false)
    }
  }

  /** Forget the stored settings and fall back to the server's environment. */
  async function reset() {
    setSaving(true)
    setSaveError(null)
    setSaved(false)
    try {
      clearModelSettings()
      setSettings(await api.saveSettings({ reset: true }))
      load()
    } catch (e) {
      setSaveError(e)
    } finally {
      setSaving(false)
    }
  }

  if (!settings) {
    // The API-address card renders even here, and that is deliberate: a wrong address is the
    // commonest reason the settings request fails, and it is the one failure whose fix is *on
    // this page*. Returning only an error would make the screen that repairs a bad address
    // unreachable whenever the address is bad.
    return (
      <div className="mx-auto max-w-3xl space-y-6">
        {error != null ? (
          <ErrorNotice
            error={error}
            onRetry={() => {
              setError(null)
              load()
            }}
          />
        ) : (
          <p className="text-sm text-parchment/60">Loading…</p>
        )}
        <ApiBaseCard />
      </div>
    )
  }

  const dirty = settings.fields.some((field) => touched[field.key])
  const pinned = new Set(settings.pinned)
  const groups = groupFields(settings.fields)
  const modelGroups = groups.filter(([title]) =>
    ["Models", "API keys", "Fallback"].includes(title),
  )

  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <nav
        className="flex gap-2 border-b border-void-800 pb-2"
        aria-label="Settings sections"
      >
        {(["models", "context", "api"] as const).map((name) => (
          <NavLink
            key={name}
            to={`/settings/${name}`}
            className={({ isActive }) =>
              cn(
                "rounded-md px-3 py-1.5 text-sm capitalize",
                isActive
                  ? "bg-void-800 text-parchment"
                  : "text-parchment/60 hover:text-parchment",
              )
            }
          >
            {name}
            {indexStatus?.state === "running" && name === "context" && (
              <LoaderCircle
                className="ml-2 inline h-3 w-3 animate-spin text-violet-300"
                aria-label="Indexing"
              />
            )}
          </NavLink>
        ))}
      </nav>
      {section === "models" &&
        modelGroups.map(([title, fields], index) => (
          <Card key={title}>
            <CardHeader>
              <CardTitle>{title}</CardTitle>
              <CardDescription>{GROUP_HELP[title] ?? ""}</CardDescription>
            </CardHeader>
            <CardContent className="space-y-5">
              {index === 0 && settings.any_pinned && (
                <p className="rounded-md border border-radiant-500/40 bg-radiant-500/5 p-3 text-xs text-radiant-200">
                  This server was started with some of these already set in its
                  environment, and those win — a launched variable outranks a
                  browser, so an edit to a pinned field will be accepted and
                  have no effect. They are marked below.
                </p>
              )}

              <div
                className={cn(
                  title === "Models"
                    ? "space-y-5 grid gap-5 sm:grid-cols-[1fr_2fr]"
                    : "",
                )}
              >
                {fields.map((field) => (
                  <Field
                    key={field.key}
                    field={field}
                    value={drafts[field.key] ?? ""}
                    touched={touched[field.key] === true}
                    pinned={pinned.has(field.key)}
                    onChange={(value) => edit(field, value)}
                    onClear={() => edit(field, "")}
                    suggestions={modelSuggestions(
                      field,
                      modelCatalogs,
                      drafts[
                        field.key === "reasoning_model"
                          ? "reasoning_provider"
                          : "fast_provider"
                      ],
                    )}
                    modelSearchLoading={modelSearchLoading}
                    onSearchModels={searchProviderModels}
                    provider={
                      drafts[
                        field.key === "reasoning_model"
                          ? "reasoning_provider"
                          : "fast_provider"
                      ] ?? ""
                    }
                    modelCosts={modelCosts}
                    modelUrls={modelUrls}
                  />
                ))}
              </div>

              {index === modelGroups.length - 1 && (
                <>
                  {saveError != null && (
                    <ErrorNotice error={saveError} compact />
                  )}

                  <div className="flex flex-wrap items-center gap-3 pt-1">
                    <Button onClick={save} disabled={saving || !dirty}>
                      <Save className="h-4 w-4" />
                      {saving ? "Saving…" : "Save"}
                    </Button>
                    <Button variant="outline" onClick={reset} disabled={saving}>
                      <RotateCcw className="h-4 w-4" />
                      Use the server's defaults
                    </Button>
                    {saved && !dirty && (
                      <span className="flex items-center gap-1 text-xs text-verdant-400">
                        <Check className="h-3.5 w-3.5" />
                        Saved. The next request uses it.
                      </span>
                    )}
                    {dirty && (
                      <span className="text-xs text-parchment/50">
                        Unsaved changes
                      </span>
                    )}
                  </div>
                </>
              )}
            </CardContent>
          </Card>
        ))}

      {section === "models" && (
        <>
          {/* What the next run will actually do, resolved by the backend through the same merge the
          service uses. It cannot be derived from the boxes above: a provider chosen without a
          key falls back to Ollama, and a pinned field overrides its box whatever the box says. */}
          <Card>
            <CardHeader>
              <CardTitle>In effect on the server</CardTitle>
              <CardDescription>
                What the next recommendation will use, resolved the way the
                server resolves it.
              </CardDescription>
            </CardHeader>
            <CardContent>
              {settings.reasoning_notice && (
                <p className="mb-3 rounded-md border border-red-400/60 bg-red-500/10 p-3 text-sm text-red-200">
                  {settings.reasoning_notice}
                </p>
              )}
              <dl className="divide-y divide-void-800 text-sm">
                <Row label="Reasoning" notice={settings.reasoning_notice}>
                  <Resolved
                    model={settings.reasoning_model}
                    provider={settings.reasoning_provider}
                  />
                </Row>
                <Row label="Fast" notice={settings.fast_notice}>
                  <Resolved
                    model={settings.fast_model}
                    provider={settings.fast_provider}
                  />
                </Row>
              </dl>
            </CardContent>
          </Card>
        </>
      )}

      {section === "api" && (
        <Card>
          <CardHeader>
            <CardTitle>Application</CardTitle>
            <CardDescription>
              Runtime version reported by the backend.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <code className="text-sm text-parchment/90">
              v{settings.version}
            </code>
          </CardContent>
        </Card>
      )}

      {section === "context" && (
        <>
          <InstalledContexts
            files={installedContexts}
            licences={licences}
            installedSources={installedSources}
          />
          <ContextInstallCard
            archive={contextArchive}
            provenance={provenance}
            provenanceText={provenanceText}
            contextUrl={contextUrl}
            previewingProvenance={previewingProvenance}
            installing={installingContext}
            message={contextMessage}
            error={contextError}
            onArchive={setContextArchive}
            onProvenance={setProvenance}
            onProvenanceText={setProvenanceText}
            onUrl={setContextUrl}
            onPreview={async () => {
              setPreviewingProvenance(true)
              setContextError(null)
              try {
                setProvenanceText(
                  (await api.previewContextProvenance(contextUrl)).provenance,
                )
              } catch (e) {
                setContextError(e)
              } finally {
                setPreviewingProvenance(false)
              }
            }}
            onInstall={async (mode) => {
              const usingUrl = mode === "url"
              if (usingUrl && (!contextUrl.trim() || !provenanceText.trim()))
                return
              if (!usingUrl && (!contextArchive || !provenance)) return
              setInstallingContext(true)
              setContextError(null)
              setContextMessage(null)
              try {
                const result = usingUrl
                  ? await api.installContextUrl(
                      contextUrl.trim(),
                      provenanceText,
                    )
                  : await api.installContext(contextArchive!, provenance!)
                setContextMessage(`Installed: ${result.installed.join(", ")}`)
                setContextArchive(null)
                setProvenance(null)
                setContextUrl("")
                setProvenanceText("")
                const [files, sources, installed] = await Promise.all([
                  api.classContextFiles(),
                  api.licensing(),
                  api.installedContexts(),
                ])
                setInstalledContexts(files)
                setLicences(sources)
                setInstalledSources(installed)
              } catch (e) {
                setContextError(e)
              } finally {
                setInstallingContext(false)
              }
            }}
          />
        </>
      )}
      {section === "api" && <ApiBaseCard />}
    </div>
  )
}

const NOT_STORED =
  "This browser refused to store the settings, so they apply only until the page is reloaded."

/** What each card is for, keyed by the group the backend put its fields in. */
const GROUP_HELP: Record<string, string> = {
  Models:
    "Stored in this browser and pushed to the API on change. The provider says which service " +
    "serves the name, which the name alone cannot — an Ollama model may be a Hugging Face repo " +
    "id and so contains slashes. The CLI reads the same names from its own environment.",
  "API keys":
    "Held in this browser and sent to the server only in memory, for the life of the process. " +
    "A key is never pre-filled here and is never written to disk, so Save leaves it alone " +
    "unless you type a new one.",
  Fallback:
    "Where the server lands when a chosen provider cannot run — a remote model with no key, " +
    "or a client that failed to construct. A local model, so it needs no key.",
}


