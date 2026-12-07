import { BookOpenIcon } from "lucide-react"

import type { SrdMatch, SrdFilter } from "@/lib/srdFilter"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { srdHref } from "@/lib/srd"

export function RulesFilterPanel({
  filtered,
  matches,
  onOpen,
}: {
  filtered: SrdFilter
  matches: SrdMatch[]
  onOpen: (document: string, slug: string | null) => void
}) {
  return (
    <Card className="lg:min-w-0 lg:flex-1">
      <CardHeader className="flex-row items-center justify-between gap-2">
        <CardTitle className="text-sm">
          <BookOpenIcon className="mr-1 inline h-3.5 w-3.5 align-[-0.15em] text-parchment/60" />
          {filterTitle(filtered)}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2 text-xs text-parchment/55">
        {filtered.unknown.length > 0 && (
          <p className="rounded-md border border-radiant-500/40 bg-radiant-500/10 px-2 py-1 text-radiant-400">
            No heading contains <span className="font-mono">{filtered.unknown.join('\", \"')}</span>, so nothing was required of it.
          </p>
        )}
        {filtered.partial && (
          <p className="rounded-md border border-radiant-500/40 bg-radiant-500/10 px-2 py-1 text-radiant-400">
            No heading names all of <span className="font-mono">{filtered.terms.join('\", \"')}</span>, so these are the closest headings rather than the answer.
          </p>
        )}
        {filtered.truncated && (
          <p className="rounded-md border border-radiant-500/40 bg-radiant-500/10 px-2 py-1 text-radiant-400">
            More than {filtered.limit} matched; the first {filtered.limit} are shown.
          </p>
        )}
        <ul className="max-h-[26rem] space-y-0.5 overflow-y-auto pr-1">
          {matches.map((match) => (
            <li key={`${match.document}:${match.slug}`}>
              <a
                href={srdHref(match.document, match.slug || null)}
                onClick={(event) => {
                  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
                  event.preventDefault()
                  onOpen(match.document, match.slug || null)
                }}
                className="block rounded px-1 py-0.5 hover:bg-void-800"
                title={match.path.join(" › ")}
              >
                <span className="block truncate font-medium text-arcane-300">{match.text}</span>
                <span className="block truncate text-[0.7rem] text-parchment/35">
                  {match.path.slice(0, -1).join(" › ")}
                </span>
              </a>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  )
}

function filterTitle(filter: SrdFilter): string {
  if (filter.matches === 0) return "No heading matches"
  if (filter.partial) return `${filter.matches} closest heading${filter.matches === 1 ? "" : "s"}`
  return `${filter.matches} heading${filter.matches === 1 ? "" : "s"} match`
}
