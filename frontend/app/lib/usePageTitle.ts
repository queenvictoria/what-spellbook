import { useEffect } from "react"

export function usePageTitle(indexing: boolean) {
  useEffect(() => {
    const previous = document.title
    document.title = indexing ? "Indexing… · What Loadout" : "What Loadout"
    return () => { document.title = previous }
  }, [indexing])
}
