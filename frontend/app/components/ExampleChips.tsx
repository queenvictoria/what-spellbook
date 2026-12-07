type ExampleChipsProps = {
  examples: readonly string[]
  onSelect: (example: string) => void
}

/** Compact example actions shared by search and question inputs. */
export function ExampleChips({ examples, onSelect }: ExampleChipsProps) {
  return (
    <div className="flex flex-wrap gap-1">
      {examples.map((example) => (
        <button
          key={example}
          type="button"
          onClick={() => onSelect(example)}
          className="rounded-full border border-void-700 px-2 py-0.5 text-[0.7rem] text-parchment/60 hover:text-parchment"
        >
          {example}
        </button>
      ))}
    </div>
  )
}
