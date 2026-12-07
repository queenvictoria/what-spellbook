import { useState } from "react"
import { Check as CommandCheck, ChevronsUpDown, BookOpenText, AlertTriangle, Check, Eye, EyeOff, Pin, LoaderCircle, X } from "lucide-react"
import type { SettingField } from "@/api/types"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Select } from "@/components/ui/select"
import { Command, CommandEmpty, CommandInput, CommandItem, CommandList } from "@/components/ui/command"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { cn } from "@/lib/utils"

export function SettingsField({
  field,
  value,
  touched,
  pinned,
  onChange,
  onClear,
  suggestions,
  modelSearchLoading,
  onSearchModels,
  provider,
  modelCosts,
  modelUrls,
}: {
  field: SettingField
  value: string
  touched: boolean
  pinned: boolean
  onChange: (value: string) => void
  onClear: () => void
  suggestions: string[]
  modelSearchLoading: Record<string, boolean>
  onSearchModels: (provider: string, search: string) => void
  provider: string
  modelCosts: Record<string, string>
  modelUrls: Record<string, string>
}) {
  const [revealed, setRevealed] = useState(false)
  const [open, setOpen] = useState(false)
  // Whether the *server* holds a key, which is the only thing on screen that says one is set:
  // the box is never pre-filled, so an empty box means "no new key", not "no key".
  const held = field.secret ? field.value : null

  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-2">
        <label
          htmlFor={field.key}
          className="text-sm font-medium text-parchment/90"
        >
          {field.label}
        </label>
        {pinned && (
          <Badge
            tone="radiant"
            title="Set when this server started, so it outranks this page"
          >
            <Pin className="h-3 w-3" />
            set on the server
          </Badge>
        )}
        {/* A key that is present but cannot work is worse than none: the box looks satisfied
            and the failure only appears on the next run, as a 401 from the provider. The
            backend decides which is which, because only it sees the value in full. */}
        {field.problem ? (
          <Badge
            tone="radiant"
            title={field.problem}
            className="border-red-400/50 bg-red-500/10 text-red-300"
          >
            <AlertTriangle className="h-3 w-3" />
            key unusable
          </Badge>
        ) : (
          held && (
            <Badge tone="verdant" title="A key is loaded on the server">
              <Check className="h-3 w-3" />
              key set
            </Badge>
          )
        )}
      </div>

      <div className="flex gap-2">
        {field.choices ? (
          <Select
            id={field.key}
            value={value}
            onChange={(event) => onChange(event.target.value)}
            aria-label={field.label}
          >
            {/* An empty value is "no opinion", which is not the same as any provider: it lets
                the server decide from the key it has, and is what an untouched form holds. */}
            <option value="">Let the server decide</option>
            {field.choices.map((choice) => (
              <option key={choice} value={choice}>
                {choice}
              </option>
            ))}
          </Select>
        ) : suggestions.length ? (
          <Popover open={open} onOpenChange={setOpen}>
            <PopoverTrigger asChild>
              <Button
                type="button"
                variant="outline"
                className="w-full min-w-0 justify-between font-mono font-normal"
              >
                <span className="min-w-0 truncate">
                  {value || "Search provider models…"}
                </span>
                <ChevronsUpDown className="h-4 w-4 opacity-60" />
              </Button>
            </PopoverTrigger>
            <PopoverContent align="start">
              <Command>
                <CommandInput
                  placeholder="Search models…"
                  value={value}
                  onValueChange={(search) => {
                    onChange(search)
                    if (provider) onSearchModels(provider, search)
                  }}
                />
                {modelSearchLoading[provider] && (
                  <div className="flex h-8 items-center justify-center text-xs text-parchment/60">
                    <LoaderCircle className="h-4 w-4 animate-spin" />
                  </div>
                )}
                <CommandList>
                  {!modelSearchLoading[provider] && (
                    <CommandEmpty className="py-1.5 px-2 text-xs">
                      No matching models.
                    </CommandEmpty>
                  )}
                  {suggestions.map((model) => (
                    <CommandItem
                      key={model}
                      value={model}
                      onSelect={() => {
                        onChange(model)
                        setOpen(false)
                      }}
                    >
                      <span className="min-w-0 flex-1 truncate font-mono text-xs">
                        {model}
                      </span>
                      {provider === "openrouter" && modelCosts[model] && (
                        <span className="shrink-0 text-[10px] text-parchment/50">
                          {modelCosts[model]}
                        </span>
                      )}
                      {value === model && (
                        <CommandCheck className="mr-2 h-4 w-4" />
                      )}
                    </CommandItem>
                  ))}
                </CommandList>
              </Command>
            </PopoverContent>
          </Popover>
        ) : (
          <Input
            id={field.key}
            list={suggestions.length ? `${field.key}-suggestions` : undefined}
            value={value}
            onChange={(event) => onChange(event.target.value)}
            // A secret is a password box, but one that can be revealed while typing: the value
            // is never echoed anywhere else, so hiding it only makes a typo invisible.
            type={field.secret && !revealed ? "password" : "text"}
            autoComplete="off"
            spellCheck={false}
            placeholder={
              field.problem
                ? "No usable key - paste the whole one"
                : held
                  ? `Saved: ${held}. Leave empty to keep it.`
                  : "Not set"
            }
            aria-invalid={field.problem !== null}
            className={cn("font-mono", field.problem && "border-red-400/60")}
          />
        )}
        {suggestions.length > 0 && !field.secret && (
          <datalist id={`${field.key}-suggestions`}>
            {suggestions.map((suggestion) => (
              <option key={suggestion} value={suggestion} />
            ))}
          </datalist>
        )}
        {field.secret && (
          <Button
            type="button"
            variant="outline"
            size="icon"
            aria-label={revealed ? "Hide the key" : "Show the key"}
            onClick={() => setRevealed((shown) => !shown)}
          >
            {revealed ? (
              <EyeOff className="h-4 w-4" />
            ) : (
              <Eye className="h-4 w-4" />
            )}
          </Button>
        )}
        {/* A set key cannot be removed by emptying the box, because an empty box already means
            "keep it" - that is what stops a save wiping it. Removing one is an explicit act
            with its own control, which sends a blank value and nothing else. */}
        {(held || (field.secret && touched && value !== "")) && (
          <Button
            type="button"
            variant="outline"
            size="icon"
            aria-label={`Clear the ${field.label}`}
            title="Remove the saved key"
            onClick={onClear}
          >
            <X className="h-4 w-4" />
          </Button>
        )}
      </div>

      <p className="text-xs text-parchment/50">
        {field.help}
        {provider === "openrouter" && value && modelUrls[value] && (
          <a
            className="text-arcane-300 hover:underline ps-2"
            href={modelUrls[value]}
            target="_blank"
            rel="noreferrer"
          >
            <BookOpenText className="inline h-4 w-4" />
            <span className="sr-only">View model on OpenRouter.</span>
          </a>
        )}
        {field.problem ? (
          <>
            {" "}
            <span className="text-red-300">{field.problem}</span>
          </>
        ) : (
          held && (
            <>
              {" "}
              A key is in use: <code className="text-parchment/70">{held}</code>
              .
            </>
          )
        )}
      </p>
    </div>
  )
}

export function Resolved({
  model,
  provider,
}: {
  model: string | null
  provider: string | null
}) {
  if (!model) return <span className="text-parchment/50">Not resolved</span>
  return (
    <span className="flex flex-wrap items-center gap-2">
      <code className="text-parchment/90">{model}</code>
      {provider && <Badge tone="arcane">{provider}</Badge>}
    </span>
  )
}

export function Row({
  label,
  notice,
  children,
}: {
  label: string
  notice: string | null
  children: React.ReactNode
}) {
  return (
    <div className="grid grid-cols-[8rem_1fr] items-start gap-4 py-2">
      <dt className="pt-1 text-parchment/60">{label}</dt>
      <dd>
        {children}
        {notice && <p className="mt-1 text-xs text-radiant-200">{notice}</p>}
      </dd>
    </div>
  )
}

