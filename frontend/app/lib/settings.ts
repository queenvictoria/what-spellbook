import type { Settings, SettingField } from "@/api/types"
import type { StoredModelSettings } from "@/lib/browserSettings"

export function seed(definitions: Settings, stored: StoredModelSettings): Record<string, string> {
  return Object.fromEntries(definitions.fields.map((field) => {
    if (field.secret) return [field.key, ""]
    const own = stored[field.key as keyof StoredModelSettings]
    return [field.key, own ?? field.resolved ?? field.value ?? ""]
  }))
}

export function groupFields(fields: SettingField[]): [string, SettingField[]][] {
  const groups: [string, SettingField[]][] = []
  for (const field of fields) {
    const last = groups.at(-1)
    if (last && last[0] === field.group) last[1].push(field)
    else groups.push([field.group, [field]])
  }
  return groups
}

export function modelSuggestions(field: SettingField, catalogs: Record<string, string[]>, provider: string | undefined): string[] {
  if (field.key !== "reasoning_model" && field.key !== "fast_model") return []
  return (catalogs[provider ?? ""] ?? []).filter((model, index, all) => all.indexOf(model) === index)
}
